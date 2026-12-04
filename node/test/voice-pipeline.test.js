// pipeline(): speech-to-text + text model + text-to-speech against fake services. Loopback only.
import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import {
  MediaStreamServer,
  VoiceServiceError,
  WebSocketClosed,
  connectWebSocket,
  createWebSocketServer,
  deepgramStt,
  elevenlabsTts,
  openaiChat,
  openaiStt,
  openaiTts,
  pipeline,
  ulawToPcm16,
} from '../voice.js';
import { _dropUnansweredToolCalls, _splitSentence } from '../voice-pipeline.js';

const START = {
  event: 'start',
  streamSid: 'MZ1',
  start: {
    streamId: 'MZ1',
    callId: 'call-1',
    mediaFormat: { encoding: 'audio/x-mulaw', sampleRate: 8000, channels: 1 },
    direction: 'inbound',
    from: '01012345678',
    to: '07012345678',
  },
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const recvJson = async (ws, ms = 3000) =>
  JSON.parse(await Promise.race([ws.recv(), sleep(ms).then(() => Promise.reject(new Error('timeout')))]));
const media = (byte) =>
  JSON.stringify({ event: 'media', streamSid: 'MZ1', media: { payload: Buffer.alloc(160, byte).toString('base64') } });
const PCM24 = Buffer.alloc(960); // 160 samples at 8 kHz after conversion
const toolCall = (name, args, id = 'tc1') => ({ tool_calls: [{ index: 0, id, function: { name, arguments: args } }] });

/** A fake HTTP server (chat completions + speech) and a fake speech-to-text WebSocket server. */
async function services(replies) {
  const s = { chat: [], speech: [], sttMessages: [], sttWs: null };
  s.http = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', () => {
      const body = JSON.parse(raw);
      if (req.url.endsWith('/chat/completions')) {
        s.chat.push(body);
        const deltas = replies.shift();
        if (deltas === 'error') return res.writeHead(429).end('slow down');
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        for (const delta of deltas) res.write(`data: ${JSON.stringify({ choices: [{ delta }] })}\n\n`);
        res.end('data: [DONE]\n\n');
      } else {
        s.speech.push({ url: req.url, headers: req.headers, body });
        res.writeHead(200).end(req.url.includes('audio/speech') ? PCM24 : Buffer.alloc(160, 0x55));
      }
    });
  });
  s.stt = createWebSocketServer({}, (ws, req) => {
    s.sttWs = ws;
    s.sttUrl = req.url;
    s.sttHeaders = req.headers;
    (async () => {
      try {
        while (true) {
          const raw = await ws.recv();
          s.sttMessages.push(typeof raw === 'string' ? JSON.parse(raw) : raw);
        }
      } catch {}
    })();
  });
  await new Promise((r) => s.http.listen(0, '127.0.0.1', r));
  await new Promise((r) => s.stt.listen(0, '127.0.0.1', r));
  s.httpUrl = `http://127.0.0.1:${s.http.address().port}`;
  s.sttTarget = `ws://127.0.0.1:${s.stt.address().port}/listen`;
  s.heard = (text) => s.sttWs.send(JSON.stringify({ type: 'conversation.item.input_audio_transcription.completed', transcript: text }));
  s.close = async () => {
    for (const server of [s.http, s.stt]) {
      server.closeAllConnections?.();
      await new Promise((r) => server.close(r));
    }
  };
  return s;
}

async function scenario(s, handler, drive) {
  const errors = [];
  const server = await new MediaStreamServer(handler, { host: '127.0.0.1', port: 0, onError: (e) => errors.push(e) }).start();
  const ws = await connectWebSocket(`ws://127.0.0.1:${server.port}/`);
  ws.send(JSON.stringify({ event: 'connected' }));
  ws.send(JSON.stringify(START));
  for (let i = 0; i < 100 && !s.sttWs; i++) await sleep(20);
  try {
    return await drive(ws);
  } finally {
    ws.close(1000);
    await server.close();
    await s.close();
    assert.deepEqual(errors, []);
  }
}

async function untilClosed(ws) {
  try {
    while (true) await Promise.race([ws.recv(), sleep(3000).then(() => Promise.reject(new Error('still open')))]);
  } catch (e) {
    assert.ok(e instanceof WebSocketClosed, String(e));
    return e.code;
  }
}

const openaiTrio = (s, extra) => ({
  stt: openaiStt({ apiKey: 'k', url: s.sttTarget }),
  llm: openaiChat({ apiKey: 'k', baseUrl: s.httpUrl }),
  tts: openaiTts({ apiKey: 'k', baseUrl: s.httpUrl }),
  instructions: 'Be brief.',
  ...extra,
});

test('helpers', () => {
  assert.deepEqual(_splitSentence('아주 길고 긴 문장입니다. 다음'), ['아주 길고 긴 문장입니다.', '다음']);
  assert.deepEqual(_splitSentence('값은 3.5 입니다'), [null, '값은 3.5 입니다']);
  assert.equal(_splitSentence('네. 잘 알겠습니다. 다음')[0], '네. 잘 알겠습니다.');
  const history = [
    { role: 'user', content: 'q' },
    { role: 'assistant', content: null, tool_calls: [{ id: 'a' }, { id: 'b' }] },
    { role: 'tool', tool_call_id: 'a', content: 'x' },
  ];
  _dropUnansweredToolCalls(history);
  assert.deepEqual(history, [{ role: 'user', content: 'q' }]);
});

test('pipeline: conversation, tools and hang_up', async () => {
  const s = await services([
    [
      { tool_calls: [{ ...toolCall('check_order', '{"order_').tool_calls[0], extra_content: { google: { thought_signature: 'sig' } } }] },
      { tool_calls: [{ index: 0, function: { arguments: 'id":"A1"}' } }] },
    ],
    [{ content: '주문하신 상품은 ' }, { content: '배송 완료입니다. 더 ' }, { content: '궁금한 점 있으세요?' }],
    [toolCall('hang_up', '{"message":"감사합니다. 안녕히 계세요."}', 'tc2')],
  ]);
  const events = [];
  const tools = [{ name: 'check_order', description: 'Look up an order.', handler: () => '배송 완료' }];
  const handler = pipeline(openaiTrio(s, { greeting: '안녕하세요, 가게입니다.', tools, onEvent: (c, e) => events.push(e) }));
  const out = await scenario(s, handler, async (ws) => {
    const first = await recvJson(ws); // the greeting, word for word
    ws.send(media(0x11));
    s.heard('주문 A1 어디쯤이에요?');
    const audio = [await recvJson(ws), await recvJson(ws)];
    s.heard('됐어요, 끊어 주세요');
    const goodbye = await recvJson(ws);
    const mark = await recvJson(ws);
    ws.send(JSON.stringify({ event: 'mark', streamSid: 'MZ1', mark: mark.mark }));
    return { first, audio, goodbye, mark, code: await untilClosed(ws) };
  });
  assert.equal(ulawToPcm16(Buffer.from(out.first.media.payload, 'base64')).length, 320);
  assert.deepEqual([...out.audio, out.goodbye].map((m) => m.event), ['media', 'media', 'media']);
  assert.deepEqual([out.mark.mark.name, out.code], ['katcloud:hang_up', 1000]);
  assert.deepEqual(
    s.speech.map((x) => x.body.input),
    ['안녕하세요, 가게입니다.', '주문하신 상품은 배송 완료입니다.', '더 궁금한 점 있으세요?', '감사합니다. 안녕히 계세요.'],
  );
  assert.equal(s.sttUrl, '/listen?intent=transcription');
  assert.deepEqual(s.sttMessages[0].session.audio.input.format, { type: 'audio/pcmu' });
  assert.equal(s.sttMessages[1].type, 'input_audio_buffer.append');
  assert.deepEqual(s.chat[0].tools.map((t) => t.function.name), ['check_order', 'hang_up']);
  assert.deepEqual(s.chat[0].tools[1].function.parameters.required, ['message']);
  assert.deepEqual(s.chat[0].messages.map((m) => m.role), ['system', 'assistant', 'user']);
  assert.equal(s.chat[1].messages.at(-2).tool_calls[0].function.arguments, '{"order_id":"A1"}');
  assert.deepEqual(s.chat[1].messages.at(-2).tool_calls[0].extra_content, { google: { thought_signature: 'sig' } });
  assert.deepEqual(s.chat[1].messages.at(-1), { role: 'tool', tool_call_id: 'tc1', content: '배송 완료' });
  assert.equal(events.filter((e) => e.type === 'tool_call').length, 2);
});

test('pipeline: the caller interrupts, a model error does not end the call', async () => {
  const s = await services([[{ content: '첫 번째 대답은 아주 길게 이어집니다. ' }], 'error', [{ content: '다시 말씀드리겠습니다.' }]]);
  const events = [];
  const handler = pipeline(openaiTrio(s, { hangup: false, onEvent: (c, e) => events.push(e) }));
  const out = await scenario(s, handler, async (ws) => {
    s.heard('질문');
    await recvJson(ws);
    s.sttWs.send(JSON.stringify({ type: 'input_audio_buffer.speech_started' }));
    const clear = await recvJson(ws);
    s.heard('잠깐만요'); // the model request fails; the call goes on
    await sleep(200);
    s.heard('다시요');
    const again = await recvJson(ws);
    ws.send(JSON.stringify({ event: 'stop', streamSid: 'MZ1', stop: {} }));
    return { clear, again, code: await untilClosed(ws) };
  });
  assert.equal(out.clear.event, 'clear');
  assert.equal(out.again.event, 'media');
  assert.ok(!('tools' in s.chat[0]));
  const errors = events.filter((e) => e.type === 'error').map((e) => e.error);
  assert.equal(errors.length, 1);
  assert.ok(errors[0] instanceof VoiceServiceError);
  assert.deepEqual([errors[0].status, errors[0].body], [429, 'slow down']);
  assert.deepEqual(
    s.chat[2].messages.slice(1).map((m) => m.content),
    ['질문', '첫 번째 대답은 아주 길게 이어집니다.', '잠깐만요', '다시요'],
  );
});

test('pipeline: Deepgram speech-to-text and ElevenLabs text-to-speech', async () => {
  const s = await services([[{ content: '네, 알겠습니다 고객님.' }]]);
  const handler = pipeline({
    stt: deepgramStt({ apiKey: 'dg', url: s.sttTarget }),
    llm: openaiChat({ apiKey: 'k', baseUrl: s.httpUrl, model: 'm', options: { temperature: 0 } }),
    tts: elevenlabsTts({ apiKey: 'el', voiceId: 'v 1', baseUrl: s.httpUrl + '/tts' }),
    instructions: 'x',
    hangup: false,
  });
  const out = await scenario(s, handler, async (ws) => {
    ws.send(media(0x11));
    for (let i = 0; i < 100 && !s.sttMessages.length; i++) await sleep(20);
    const result = (transcript, extra) =>
      s.sttWs.send(JSON.stringify({ type: 'Results', is_final: true, channel: { alternatives: [{ transcript }] }, ...extra }));
    result('주문');
    result('확인요', { speech_final: true });
    return recvJson(ws);
  });
  assert.ok(s.sttUrl.startsWith('/listen?model=nova-3&encoding=mulaw&sample_rate=8000'));
  assert.ok(s.sttUrl.includes('language=ko'));
  assert.equal(s.sttHeaders.authorization, 'Token dg');
  assert.deepEqual(s.sttMessages[0], Buffer.alloc(160, 0x11)); // raw phone audio
  assert.deepEqual(s.chat[0].messages.at(-1), { role: 'user', content: '주문 확인요' });
  assert.deepEqual([s.chat[0].model, s.chat[0].temperature], ['m', 0]);
  assert.equal(s.speech[0].url, '/tts/v%201/stream?output_format=ulaw_8000');
  assert.equal(s.speech[0].headers['xi-api-key'], 'el');
  assert.deepEqual(s.speech[0].body, { text: '네, 알겠습니다 고객님.', model_id: 'eleven_flash_v2_5' });
  assert.equal(out.media.payload, Buffer.alloc(160, 0x55).toString('base64'));
});
