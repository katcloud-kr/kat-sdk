// A voice agent assembled from three parts: speech-to-text, a text model, text-to-speech.
// Import these from '@katcloud/sdk/voice'.
//
// Unlike the speech-to-speech handlers, the words that are spoken are exactly the text the model wrote,
// so a greeting or a legal notice is read as written, and any text model with an OpenAI-compatible chat
// endpoint can be used.
import {
  WebSocketClosed,
  connectWebSocket,
  pcm16ToAlaw,
  pcm16ToUlaw,
  resamplePcm16,
  _Toolbox as Toolbox,
  _checkBridgeTimeout as checkBridgeTimeout,
  _keyPressed as keyPressed,
  _lastWords as lastWords,
  _transferFailedNote as transferFailedNote,
} from './voice.js';

/** A speech or model service answered with an error. */
export class VoiceServiceError extends Error {
  constructor(status, body) {
    super(`HTTP ${status}: ${String(body).slice(0, 300)}`);
    this.name = 'VoiceServiceError';
    this.status = status;
    this.body = body;
  }
}

const withQuery = (url, query) => `${url}${url.includes('?') ? '&' : '?'}${query}`;
const trimSlash = (url) => url.replace(/\/+$/, '');

function merge(base, extra) {
  for (const [k, v] of Object.entries(extra)) {
    if (v && typeof v === 'object' && !Array.isArray(v) && base[k] && typeof base[k] === 'object') merge(base[k], v);
    else base[k] = v;
  }
  return base;
}

/** POST JSON and yield the response body as it arrives. */
async function* postStream(url, headers, body, signal) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) throw new VoiceServiceError(res.status, await res.text());
  for await (const chunk of res.body) yield Buffer.from(chunk);
}

/** The `data:` payloads of a server-sent event stream. */
async function* sse(chunks) {
  let buffer = '';
  const decoder = new TextDecoder();
  for await (const chunk of chunks) {
    buffer += decoder.decode(chunk, { stream: true });
    let at;
    while ((at = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, at).trim();
      buffer = buffer.slice(at + 1);
      if (line.startsWith('data:')) yield line.slice(5).trim();
    }
  }
}

// ---------------------------------------------------------------- speech-to-text
// connect(call) -> { send(audio), events(): async iterable of ['speech_started'] | ['transcript', text], close() }

/**
 * Speech-to-text with OpenAI's streaming transcription. Phone audio is sent as it is (G.711).
 * @param {{ apiKey: string, model?: string, language?: string | null, silenceMs?: number, session?: object, url?: string }} opts
 */
export function openaiStt(opts) {
  const { apiKey, model = 'gpt-4o-mini-transcribe', silenceMs = 500, session } = opts;
  const language = opts.language === undefined ? 'ko' : opts.language;
  const url = opts.url ?? 'wss://api.openai.com/v1/realtime';
  return {
    async connect(call) {
      const ws = await connectWebSocket(withQuery(url, 'intent=transcription'), { headers: { Authorization: `Bearer ${apiKey}` } });
      const transcription = { model };
      if (language) transcription.language = language;
      const config = {
        type: 'transcription',
        audio: {
          input: {
            format: { type: call.codec === 'PCMA' ? 'audio/pcma' : 'audio/pcmu' },
            transcription,
            turn_detection: { type: 'server_vad', silence_duration_ms: silenceMs },
          },
        },
      };
      if (session) merge(config, session);
      ws.send(JSON.stringify({ type: 'session.update', session: config }));
      return {
        send: (audio) => ws.send(JSON.stringify({ type: 'input_audio_buffer.append', audio: audio.toString('base64') })),
        async *events() {
          while (true) {
            let event;
            try {
              event = JSON.parse(await ws.recv());
            } catch (e) {
              if (e instanceof SyntaxError) continue;
              throw e;
            }
            if (event.type === 'input_audio_buffer.speech_started') yield ['speech_started'];
            else if (event.type === 'conversation.item.input_audio_transcription.completed') {
              yield ['transcript', (event.transcript || '').trim()];
            } else if (event.type === 'error') throw new VoiceServiceError(0, JSON.stringify(event.error));
          }
        },
        close: () => ws.close(1000),
      };
    },
  };
}

/**
 * Speech-to-text with Deepgram's streaming API. Phone audio is sent as it is (G.711).
 * @param {{ apiKey: string, model?: string, language?: string | null, silenceMs?: number, params?: object, url?: string }} opts
 */
export function deepgramStt(opts) {
  const { apiKey, model = 'nova-3', silenceMs = 500, params } = opts;
  const language = opts.language === undefined ? 'ko' : opts.language;
  const url = opts.url ?? 'wss://api.deepgram.com/v1/listen';
  return {
    async connect(call) {
      const query = {
        model,
        encoding: call.codec === 'PCMA' ? 'alaw' : 'mulaw',
        sample_rate: 8000,
        channels: 1,
        interim_results: 'true',
        vad_events: 'true',
        endpointing: silenceMs,
        utterance_end_ms: Math.max(1000, silenceMs),
        smart_format: 'true',
      };
      if (language) query.language = language;
      Object.assign(query, params);
      const ws = await connectWebSocket(withQuery(url, new URLSearchParams(query).toString()), {
        headers: { Authorization: `Token ${apiKey}` },
      });
      let parts = [];
      return {
        send: (audio) => ws.send(audio),
        async *events() {
          while (true) {
            const raw = await ws.recv();
            if (typeof raw !== 'string') continue;
            let event;
            try {
              event = JSON.parse(raw);
            } catch {
              continue;
            }
            if (event.type === 'SpeechStarted') yield ['speech_started'];
            else if (event.type === 'Results') {
              const text = (event.channel?.alternatives?.[0]?.transcript || '').trim();
              if (text && event.is_final) parts.push(text);
              if (event.speech_final && parts.length) {
                const whole = parts.join(' ');
                parts = [];
                yield ['transcript', whole];
              }
            } else if (event.type === 'UtteranceEnd' && parts.length) {
              const whole = parts.join(' ');
              parts = [];
              yield ['transcript', whole];
            }
          }
        },
        close() {
          ws.send(JSON.stringify({ type: 'CloseStream' }));
          ws.close(1000);
        },
      };
    },
  };
}

// ---------------------------------------------------------------- text model
// stream(messages, tools, signal): async iterable of ['text', string] | ['tool_calls', [{ id, name, arguments }]]

/**
 * A text model behind an OpenAI-compatible `/chat/completions` endpoint. `baseUrl` selects the service:
 * OpenAI by default, or any provider with a compatible endpoint (Groq, DeepSeek, Together, Fireworks,
 * Mistral, xAI, Ollama, ...). `options` is merged into the request (temperature, ...).
 * @param {{ apiKey: string, model?: string, baseUrl?: string, options?: object, headers?: object }} opts
 */
export function openaiChat(opts) {
  const { apiKey, model = 'gpt-4o-mini', options, headers } = opts;
  const baseUrl = trimSlash(opts.baseUrl ?? 'https://api.openai.com/v1');
  return {
    async *stream(messages, tools, signal) {
      const body = { model, messages, stream: true };
      if (tools.length) body.tools = tools.map((t) => ({ type: 'function', function: t }));
      Object.assign(body, options);
      const calls = new Map();
      const chunks = postStream(`${baseUrl}/chat/completions`, { Authorization: `Bearer ${apiKey}`, ...headers }, body, signal);
      for await (const data of sse(chunks)) {
        if (data === '[DONE]') break;
        let delta;
        try {
          delta = JSON.parse(data).choices?.[0]?.delta ?? {};
        } catch {
          continue;
        }
        if (delta.content) yield ['text', delta.content];
        for (const tc of delta.tool_calls ?? []) {
          const index = tc.index ?? 0;
          if (!calls.has(index)) calls.set(index, { id: '', name: '', arguments: '' });
          const slot = calls.get(index);
          slot.id = tc.id || slot.id;
          slot.name += tc.function?.name ?? '';
          slot.arguments += tc.function?.arguments ?? '';
          if (tc.extra_content) slot.extra_content = tc.extra_content; // Gemini's thought signature: send it back as it came
        }
      }
      if (calls.size) yield ['tool_calls', [...calls.keys()].sort((a, b) => a - b).map((i) => calls.get(i))];
    },
  };
}

// ---------------------------------------------------------------- text-to-speech
// stream(text, call, signal): async iterable of G.711 buffers in the call's codec

/**
 * Text-to-speech with OpenAI. The 24 kHz speech is converted to the call's codec.
 * @param {{ apiKey: string, model?: string, voice?: string, instructions?: string, baseUrl?: string }} opts
 */
export function openaiTts(opts) {
  const { apiKey, model = 'gpt-4o-mini-tts', voice = 'alloy', instructions } = opts;
  const baseUrl = trimSlash(opts.baseUrl ?? 'https://api.openai.com/v1');
  return {
    async *stream(text, call, signal) {
      const body = { model, voice, input: text, response_format: 'pcm' };
      if (instructions) body.instructions = instructions;
      const encode = call.codec === 'PCMA' ? pcm16ToAlaw : pcm16ToUlaw;
      let rest = Buffer.alloc(0);
      for await (const chunk of postStream(`${baseUrl}/audio/speech`, { Authorization: `Bearer ${apiKey}` }, body, signal)) {
        rest = Buffer.concat([rest, chunk]);
        const usable = rest.length - (rest.length % 6); // whole groups of three 16-bit samples: 24 kHz -> 8 kHz
        if (usable) {
          yield encode(resamplePcm16(rest.subarray(0, usable), 24000, 8000));
          rest = rest.subarray(usable);
        }
      }
    },
  };
}

/**
 * Text-to-speech with ElevenLabs. Speech arrives as G.711 at 8 kHz, with no conversion.
 * @param {{ apiKey: string, voiceId: string, model?: string, options?: object, baseUrl?: string }} opts
 */
export function elevenlabsTts(opts) {
  const { apiKey, voiceId, model = 'eleven_flash_v2_5', options } = opts;
  const baseUrl = trimSlash(opts.baseUrl ?? 'https://api.elevenlabs.io/v1/text-to-speech');
  return {
    async *stream(text, call, signal) {
      const fmt = call.codec === 'PCMA' ? 'alaw_8000' : 'ulaw_8000';
      const url = `${baseUrl}/${encodeURIComponent(voiceId)}/stream?output_format=${fmt}`;
      yield* postStream(url, { 'xi-api-key': apiKey }, { text, model_id: model, ...options }, signal);
    },
  };
}


/** The samples of a WAV file, or the bytes as they are when there is no WAV header. */
export function _stripWav(data) {
  if (data.toString('latin1', 0, 4) !== 'RIFF' || data.toString('latin1', 8, 12) !== 'WAVE') return data;
  let at = 12;
  while (at + 8 <= data.length) {
    const size = data.readUInt32LE(at + 4);
    if (data.toString('latin1', at, at + 4) === 'data') return data.subarray(at + 8, at + 8 + size);
    at += 8 + size + (size & 1);
  }
  return Buffer.alloc(0);
}

/**
 * Text-to-speech with Deepgram Aura. Speech arrives as G.711 at 8 kHz, with no conversion.
 * `model` picks the voice and its language; `options` adds query parameters.
 * @param {{ apiKey: string, model?: string, options?: Record<string, any>, baseUrl?: string }} opts
 */
export function deepgramTts(opts) {
  const { apiKey, model = 'aura-2-thalia-en', options } = opts;
  const baseUrl = opts.baseUrl ?? 'https://api.deepgram.com/v1/speak';
  return {
    async *stream(text, call, signal) {
      const query = new URLSearchParams({
        model,
        encoding: call.codec === 'PCMA' ? 'alaw' : 'mulaw',
        sample_rate: '8000',
        container: 'none',
        ...Object.fromEntries(Object.entries(options ?? {}).map(([k, v]) => [k, String(v)])),
      });
      yield* postStream(`${baseUrl}?${query}`, { Authorization: `Token ${apiKey}` }, { text }, signal);
    },
  };
}

const GOOGLE_TOKEN_REUSE_MS = 5 * 60 * 1000; // a token from accessToken() is reused this long

/**
 * Text-to-speech with Google Cloud Text-to-Speech, in the call's G.711 codec at 8 kHz.
 * Give either `apiKey` (a Google Cloud API key allowed to use the Text-to-Speech API) or `accessToken`: an
 * OAuth token, or a function (may be async) returning a fresh one, e.g. from google-auth-library with a
 * service account. `project` bills that project (x-goog-user-project), which user credentials need.
 * `voice` is a voice name such
 * as 'ko-KR-Chirp3-HD-Aoede' (the language's default voice when left out). `options` is merged into the
 * request ({ audioConfig: { speakingRate: 1.1 } }). Each sentence comes back whole.
 * A token from the function is reused for five minutes, then fetched again; after a 401 it is fetched
 * again at once and the sentence retried once.
 * @param {{ apiKey?: string, accessToken?: string | (() => string | Promise<string>), project?: string,
 *   language?: string, voice?: string, options?: object, url?: string }} opts
 */
export function googleTts(opts) {
  const { apiKey, language = 'ko-KR', voice, options } = opts;
  const url = opts.url ?? 'https://texttospeech.googleapis.com/v1/text:synthesize';
  if (!apiKey && opts.accessToken == null) throw new TypeError('googleTts needs apiKey or accessToken');
  const fromFunction = typeof opts.accessToken === 'function';
  const cached = { token: null, at: 0 };
  const tokenFor = async (fresh) => {
    if (!fromFunction) return String(opts.accessToken);
    if (!fresh && cached.token != null && Date.now() - cached.at < GOOGLE_TOKEN_REUSE_MS) return cached.token;
    const token = String(await opts.accessToken());
    cached.token = token;
    cached.at = Date.now();
    return token;
  };
  const auth = async (fresh) => {
    const headers = opts.project ? { 'x-goog-user-project': opts.project } : {};
    if (opts.accessToken == null) return { ...headers, 'X-Goog-Api-Key': apiKey };
    return { ...headers, Authorization: `Bearer ${await tokenFor(fresh)}` };
  };
  return {
    async *stream(text, call, signal) {
      const body = {
        input: { text },
        voice: { languageCode: language, ...(voice ? { name: voice } : {}) },
        audioConfig: { audioEncoding: call.codec === 'PCMA' ? 'ALAW' : 'MULAW', sampleRateHertz: 8000 },
      };
      merge(body, options ?? {});
      let chunks = [];
      for (let fresh = false; ; fresh = true) {
        try {
          for await (const chunk of postStream(url, await auth(fresh), body, signal)) chunks.push(chunk);
          break;
        } catch (err) {
          // an expired token: fetch a new one and try once more
          if (!(err instanceof VoiceServiceError) || err.status !== 401 || fresh || !fromFunction) throw err;
          chunks = [];
        }
      }
      let content;
      try {
        content = JSON.parse(Buffer.concat(chunks).toString('utf8')).audioContent ?? '';
      } catch {
        throw new VoiceServiceError(200, Buffer.concat(chunks).toString('utf8'));
      }
      const audio = _stripWav(Buffer.from(content, 'base64'));
      if (audio.length) yield audio;
    },
  };
}

const TYPECAST_STREAM_RATE = 32000; // the streaming endpoint's WAV is 16-bit mono at 32 kHz
const RIFF = Buffer.from('RIFF', 'latin1');

/**
 * [sampleRate, offset of the samples] of a WAV stream's start, or null while more bytes are needed.
 * Bytes without a WAV header are taken as 16-bit mono PCM at `defaultRate`. The data chunk's size is
 * ignored: a stream announces an unknown length.
 */
export function _wavHead(data, defaultRate) {
  if (data.length < 12) return RIFF.subarray(0, Math.min(4, data.length)).equals(data.subarray(0, 4)) ? null : [defaultRate, 0];
  if (data.toString('latin1', 0, 4) !== 'RIFF' || data.toString('latin1', 8, 12) !== 'WAVE') return [defaultRate, 0];
  let rate = defaultRate;
  let at = 12;
  while (at + 8 <= data.length) {
    const kind = data.toString('latin1', at, at + 4);
    const size = data.readUInt32LE(at + 4);
    if (kind === 'data') return [rate, at + 8];
    if (at + 8 + size > data.length) return null;
    if (kind === 'fmt ' && size >= 16) {
      const tag = data.readUInt16LE(at + 8);
      const channels = data.readUInt16LE(at + 10);
      const bits = data.readUInt16LE(at + 22);
      if ((tag !== 1 && tag !== 0xfffe) || channels !== 1 || bits !== 16) {
        throw new VoiceServiceError(200, `unsupported WAV: format ${tag}, ${channels} channels, ${bits} bits`);
      }
      rate = data.readUInt32LE(at + 12);
    }
    at += 8 + size + (size & 1);
  }
  return null;
}

const gcd = (a, b) => (b ? gcd(b, a % b) : a);

/**
 * Text-to-speech with Typecast, streamed and converted to the call's codec.
 * `voiceId` is a Typecast voice ('tc_...', or 'uc_...' for a custom voice; list them with Typecast's
 * GET /v3/voices). `language` is an ISO 639-3 code such as 'kor' (detected when left out). `prompt` sets the
 * emotion ({ emotion_type: 'preset', emotion_preset: 'happy' } or { emotion_type: 'smart' }); `output` sets
 * audio_pitch, audio_tempo or target_lufs. `options` is merged into the request. The 32 kHz WAV stream is
 * resampled to 8 kHz G.711 as it arrives.
 * @param {{ apiKey: string, voiceId: string, model?: string, language?: string, prompt?: object,
 *   output?: object, options?: object, url?: string }} opts
 */
export function typecastTts(opts) {
  const { apiKey, voiceId, model = 'ssfm-v30', language, prompt, output, options } = opts;
  const url = opts.url ?? 'https://api.typecast.ai/v1/text-to-speech/stream';
  return {
    async *stream(text, call, signal) {
      const body = { voice_id: voiceId, text, model };
      if (language) body.language = language;
      if (prompt) body.prompt = { ...prompt };
      body.output = { ...output };
      merge(body, options ?? {});
      body.output.audio_format = 'wav'; // MP3 cannot be decoded without a dependency
      const encode = call.codec === 'PCMA' ? pcm16ToAlaw : pcm16ToUlaw;
      let rest = Buffer.alloc(0);
      let rate = 0;
      let group = 2;
      for await (const chunk of postStream(url, { 'X-API-KEY': apiKey }, body, signal)) {
        rest = Buffer.concat([rest, chunk]);
        if (!rate) {
          const head = _wavHead(rest, TYPECAST_STREAM_RATE);
          if (!head) continue;
          [rate] = head;
          rest = rest.subarray(head[1]);
          group = 2 * (rate / gcd(rate, 8000)); // whole groups of samples that make whole 8 kHz samples
        }
        const usable = rest.length - (rest.length % group);
        if (usable) {
          yield encode(resamplePcm16(rest.subarray(0, usable), rate, 8000));
          rest = rest.subarray(usable);
        }
      }
      if (!rate && rest.length) {
        // a reply shorter than a WAV header
        const head = _wavHead(rest, TYPECAST_STREAM_RATE);
        if (head) {
          [rate] = head;
          rest = rest.subarray(head[1]);
        }
      }
      if (rate && rest.length >= 2) yield encode(resamplePcm16(rest.subarray(0, rest.length & ~1), rate, 8000));
    },
  };
}

// ---------------------------------------------------------------- the pipeline

const SENTENCE_END = /[.!?]+["')\]]*\s+|[。！？]+|\n+/g;

/** Cut the first complete sentence off `text` (null while there is none yet). */
export function _splitSentence(text, minimum = 12) {
  SENTENCE_END.lastIndex = 0;
  let match;
  while ((match = SENTENCE_END.exec(text))) {
    const end = match.index + match[0].length;
    if (end >= minimum) return [text.slice(0, end).trim(), text.slice(end)];
  }
  return [null, text];
}

/** After an interruption: a reply whose tool calls did not all get results must not stay in the history. */
export function _dropUnansweredToolCalls(history) {
  for (let i = history.length - 1; i >= 0; i--) {
    const message = history[i];
    if (message.role === 'tool') continue;
    const wanted = (message.tool_calls ?? []).map((tc) => tc.id);
    const got = new Set(history.slice(i + 1).map((m) => m.tool_call_id));
    if (wanted.length && !wanted.every((id) => got.has(id))) history.length = i;
    return;
  }
}

/**
 * Call handler assembled from speech-to-text, a text model and text-to-speech.
 *
 * `greeting` is spoken word for word. The caller can interrupt: speech stops and the model answers what was
 * said. `tools`, `hangup` and `transferTo` work as in `openaiRealtime`. `dtmf: true` adds a `send_dtmf`
 * tool that presses keypad keys. Keys the caller presses stop the current answer and reach the model as a
 * user message (`(The caller pressed 1 on the keypad.)`).
 *
 * `warmTransfer: true` makes `transfer_call` a warm transfer: the model also writes a short `summary` for the
 * staff member; when they answer, the summary is spoken to them alone (the caller hears hold music) and the
 * caller is connected once it has played. If the staff member hangs up first, the caller comes back to the
 * model. `bridgeTimeoutSec` (1-120, KAT's default 30) connects them anyway when the briefing takes longer.
 * Once connected, `onEvent` gets `{ type: 'transfer.bridged', reason: 'request' | 'timeout' }` and
 * `call.transferResult` says the same.
 * `onEvent(call, event)` receives `{ type: 'transcript' | 'dtmf' | 'speech' | 'briefing' | 'transfer.bridged' |
 * 'tool_call' | 'error', ... }`.
 * @param {{ stt: object, llm: object, tts: object, instructions: string, greeting?: string, tools?: object[],
 *   hangup?: boolean, transferTo?: Array<string | { number: string, timeoutSec?: number }>,
 *   onEvent?: (call: any, event: any) => any, maxToolRounds?: number, dtmf?: boolean,
 *   warmTransfer?: boolean, bridgeTimeoutSec?: number }} opts
 */
export function pipeline(opts) {
  const { stt, llm, tts, instructions, greeting, onEvent, maxToolRounds = 5 } = opts;
  const warm = Boolean(opts.warmTransfer);
  if (warm && opts.bridgeTimeoutSec !== undefined && opts.bridgeTimeoutSec !== null) checkBridgeTimeout(opts.bridgeTimeoutSec);
  return async (call) => {
    const toolbox = new Toolbox(call, { ...opts, _warm: warm });
    const specs = toolbox.spokenSpecs;
    const history = [{ role: 'system', content: instructions }];
    const session = await stt.connect(call);
    let current = null; // { abort: AbortController, done: Promise }
    const notify = async (event) => {
      await onEvent?.(call, event);
    };

    const trace = toolbox.trace;
    const timing = { since: null, span: null };

    const speak = async (text, signal, kind = 'speech') => {
      if (!text.trim() || signal.aborted) return;
      await notify({ type: kind, text });
      trace.debug(`saying ${JSON.stringify(text)}`);
      for await (const audio of tts.stream(text, call, signal)) {
        if (signal.aborted) return;
        if (timing.since !== null) {
          const ms = Date.now() - timing.since;
          timing.since = null;
          trace.event('first audio', { ms });
          timing.span?.set('first_audio_ms', ms);
        }
        toolbox.heardAudio();
        call.sendAudio(audio);
      }
    };

    const respond = (signal) =>
      trace.inSpan('katcloud.turn', {}, async (span) => {
        timing.span = span;
        try {
          await answer(signal, span);
        } finally {
          timing.span = null;
        }
      });

    const answer = async (signal, span) => {
      let said = '';
      try {
        for (let round = 0; round <= maxToolRounds; round++) {
          span.set('model_requests', round + 1);
          let buffer = '';
          let toolCalls = [];
          said = '';
          for await (const [kind, value] of llm.stream(history, specs, signal)) {
            if (signal.aborted) break;
            if (kind === 'text') {
              buffer += value;
              while (true) {
                const [sentence, rest] = _splitSentence(buffer);
                if (sentence === null) break;
                buffer = rest;
                await speak(sentence, signal);
                said += sentence + ' ';
              }
            } else if (kind === 'tool_calls') toolCalls = value;
          }
          if (signal.aborted) break;
          if (buffer.trim()) {
            await speak(buffer.trim(), signal);
            said += buffer.trim();
          }
          if (signal.aborted) break;
          const message = { role: 'assistant', content: said.trim() || null };
          if (toolCalls.length) {
            message.tool_calls = toolCalls.map((tc) => ({
              id: tc.id,
              type: 'function',
              function: { name: tc.name, arguments: tc.arguments || '{}' },
              ...(tc.extra_content ? { extra_content: tc.extra_content } : {}),
            }));
          }
          history.push(message);
          const spoke = Boolean(said.trim());
          said = '';
          if (!toolCalls.length) break;
          let quiet = true;
          for (const tc of toolCalls) {
            await notify({ type: 'tool_call', name: tc.name, arguments: tc.arguments });
            if (toolbox.isAction(tc.name) && !spoke) await speak(lastWords(tc.arguments), signal);
            const output = await toolbox.run(tc.name, tc.arguments);
            history.push({ role: 'tool', tool_call_id: tc.id, content: output });
            quiet = quiet && !toolbox.wantsReply(tc.name, output);
            if (signal.aborted) break;
          }
          if (signal.aborted || toolbox.pending) break; // hanging up or transferring: nothing more to say
          if (quiet) break; // keys pressed: the phone menu speaks next
        }
        if (!signal.aborted) toolbox.turnDone();
      } catch (error) {
        if (!signal.aborted) {
          span.error(error);
          trace.event('turn failed', { error: error?.message ?? String(error) }, 'warn');
          await notify({ type: 'error', error });
        }
      }
      if (signal.aborted) {
        span.set('interrupted', true);
        trace.debug('interrupted');
        _dropUnansweredToolCalls(history);
        if (said.trim()) history.push({ role: 'assistant', content: said.trim() }); // what the caller actually heard
      }
    };

    const greet = async (signal) => {
      try {
        await speak(greeting, signal);
      } catch (error) {
        if (!signal.aborted) await notify({ type: 'error', error });
      }
      history.push({ role: 'assistant', content: greeting });
    };

    // Warm transfer answered: only the staff member hears this. Bridge once it has played.
    const brief = async (signal) => {
      try {
        await speak(toolbox.summary, signal, 'briefing');
      } catch (error) {
        if (!signal.aborted) await notify({ type: 'error', error });
      }
      if (!signal.aborted) toolbox.briefed();
    };

    const interrupt = async () => {
      const running = current;
      current = null;
      if (running) {
        running.abort.abort();
        await running.done;
      }
    };
    const start = (fn) => {
      const abort = new AbortController();
      const entry = { abort, finished: false };
      entry.done = fn(abort.signal)
        .catch(() => {})
        .finally(() => (entry.finished = true));
      current = entry;
    };

    const phoneToStt = async () => {
      for await (const event of call) {
        if (event.type === 'media') {
          if (event.payload && event.track !== 'agent') session.send(event.audio); // the staff member's words are not for the model
          continue;
        }
        if (event.type === 'transfer.bridged') await notify({ type: 'transfer.bridged', reason: event.data?.transfer?.reason ?? null });
        const result = toolbox.phoneEvent(event);
        if (result === 'end') return;
        if (result === 'briefing') {
          await interrupt();
          start(brief);
        } else if (result === 'transfer_failed') {
          await interrupt();
          history.push({ role: 'user', content: transferFailedNote(event) });
          start(respond);
        } else if (result === 'dtmf' && toolbox.pending === null && !call.briefing) {
          await notify({ type: 'dtmf', digit: event.digit });
          if (current && !current.finished) {
            await interrupt(); // a key press cuts the answer off, like speech does
            call.clear();
          }
          history.push({ role: 'user', content: keyPressed(event.digit) });
          start(respond);
        }
      }
    };
    const sttToModel = async () => {
      for await (const [kind, value] of session.events()) {
        if (call.briefing) continue; // the caller is on hold
        if (kind === 'speech_started') {
          if (toolbox.pending === null) {
            await interrupt(); // the caller talks over us: stop speaking
            call.clear();
          }
        } else if (kind === 'transcript' && value) {
          trace.debug(`heard ${JSON.stringify(value)}`);
          timing.since = Date.now();
          await notify({ type: 'transcript', text: value });
          await interrupt();
          history.push({ role: 'user', content: value });
          start(respond);
        }
      }
    };

    if (greeting) start(greet);
    const swallow = (e) => {
      if (!(e instanceof WebSocketClosed)) throw e;
    };
    try {
      await Promise.race([phoneToStt().catch(swallow), sttToModel().catch(swallow)]);
    } finally {
      await interrupt();
      toolbox.close();
      session.close();
    }
  };
}
