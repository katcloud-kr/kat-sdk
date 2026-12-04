// voice.js: codecs, the media stream server and the model bridges. Loopback only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { computeSignature } from '../index.js';
import {
  MediaStreamServer,
  WebSocketClosed,
  alawToPcm16,
  connectWebSocket,
  createWebSocketServer,
  deepgramAgent,
  elevenlabsAgent,
  geminiLive,
  openaiRealtime,
  pcm16ToAlaw,
  pcm16ToUlaw,
  resamplePcm16,
  ulawToPcm16,
} from '../voice.js';

const SECRET = 'whsec_test';
const START = {
  event: 'start',
  sequenceNumber: '1',
  streamSid: 'MZ1',
  start: {
    streamId: 'MZ1',
    callId: 'call-1',
    accountId: 'KAT7',
    mediaFormat: { encoding: 'audio/x-mulaw', sampleRate: 8000, channels: 1 },
    customParameters: { customerId: 'c-1' },
    direction: 'inbound',
    from: '01012345678',
    to: '07012345678',
  },
};
const b64 = (buf) => Buffer.from(buf).toString('base64');
const fill = (byte, n = 160) => Buffer.alloc(n, byte);
const media = (buf) => JSON.stringify({ event: 'media', streamSid: 'MZ1', media: { track: 'inbound', payload: b64(buf) } });
const pcm = (...values) => {
  const out = Buffer.alloc(values.length * 2);
  values.forEach((v, i) => out.writeInt16LE(v, i * 2));
  return out;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const recvJson = async (ws, ms = 3000) =>
  JSON.parse(await Promise.race([ws.recv(), sleep(ms).then(() => Promise.reject(new Error('timeout')))]));

async function dial(server, headers, path = '/') {
  const ws = await connectWebSocket(`ws://127.0.0.1:${server.port}${path}`, { headers });
  ws.send(JSON.stringify({ event: 'connected', protocol: 'Call', version: '1.0.0' }));
  return ws;
}

async function closeCode(ws) {
  try {
    while (true) await ws.recv();
  } catch (e) {
    assert.ok(e instanceof WebSocketClosed);
    return e.code;
  }
}

/** Fake model server + media stream server; `drive(ws)` plays the phone side. */
async function withFakeModel(modelFn, makeHandler, drive, start = START) {
  const state = { messages: [], closed: false };
  const fake = createWebSocketServer({}, (ws, req) => {
    state.url = req.url;
    state.headers = req.headers;
    modelFn(ws, state)
      .catch(() => {})
      .finally(() => (state.closed = true));
  });
  await new Promise((r) => fake.listen(0, '127.0.0.1', r));
  const server = await new MediaStreamServer(makeHandler(`ws://127.0.0.1:${fake.address().port}/model`), {
    host: '127.0.0.1',
    port: 0,
    onError: (e) => (state.error = e),
  }).start();
  const ws = await dial(server);
  ws.send(JSON.stringify(start));
  const out = await drive(ws);
  ws.send(JSON.stringify({ event: 'stop', streamSid: 'MZ1', stop: {} }));
  await closeCode(ws);
  for (let i = 0; i < 50 && !state.closed; i++) await sleep(20);
  await server.close();
  await new Promise((r) => fake.close(r));
  assert.equal(state.error, undefined);
  return { state, out };
}

async function sendUntil(ws, frame, count) {
  const out = [];
  let pending = null; // keep one recv() across rounds so no message is lost to an abandoned wait
  for (let i = 0; i < 40 && out.length < count; i++) {
    ws.send(media(frame));
    pending ??= ws.recv();
    const got = await Promise.race([pending, sleep(100).then(() => null)]);
    if (got !== null) {
      out.push(JSON.parse(got));
      pending = null;
    }
  }
  pending?.catch(() => {});
  return out;
}

test('G.711 known values and round trip', () => {
  assert.deepEqual(ulawToPcm16(Buffer.from([0xff, 0x00, 0x80])), pcm(0, -32124, 32124));
  assert.deepEqual(pcm16ToUlaw(pcm(0)), Buffer.from([0xff]));
  assert.deepEqual(alawToPcm16(Buffer.from([0xd5, 0x55, 0xaa])), pcm(8, -8, 32256));
  const every = Buffer.from(Array.from({ length: 256 }, (_, i) => i));
  assert.deepEqual(pcm16ToAlaw(alawToPcm16(every)), every);
  const back = pcm16ToUlaw(ulawToPcm16(every));
  for (let i = 0; i < 256; i++) if (i !== 0x7f) assert.equal(back[i], i);
});

test('resample', () => {
  assert.deepEqual(resamplePcm16(pcm(0, 100, 200, 300), 8000, 16000).subarray(0, 8), pcm(0, 50, 100, 150));
  assert.deepEqual(resamplePcm16(pcm(300, 300, 300, -600, -600, -600), 24000, 8000), pcm(300, -600));
  assert.deepEqual(resamplePcm16(pcm(1, 2), 8000, 8000), pcm(1, 2));
});

test('server: echo, controls, stop', async () => {
  const seen = {};
  const server = await new MediaStreamServer(
    async (call) => {
      seen.call = call;
      for await (const event of call) {
        if (event.type === 'media') {
          call.sendAudio(event.audio);
          call.mark('m1');
        } else if (event.type === 'dtmf') {
          seen.digit = event.digit;
          call.clear();
          call.sendDtmf('9#');
          call.transfer(['01011112222', { number: '0212345678', timeoutSec: 20 }], { onFail: 'resume' });
        } else if (event.type === 'stop') seen.stopped = true;
      }
    },
    { host: '127.0.0.1', port: 0 },
  ).start();
  const ws = await dial(server);
  ws.send(JSON.stringify(START));
  ws.send(media(fill(0x7f)));
  const out = [await recvJson(ws), await recvJson(ws)];
  ws.send(JSON.stringify({ event: 'dtmf', streamSid: 'MZ1', dtmf: { digit: '1' } }));
  for (let i = 0; i < 4; i++) out.push(await recvJson(ws));
  ws.send(JSON.stringify({ event: 'stop', streamSid: 'MZ1', stop: {} }));
  assert.equal(await closeCode(ws), 1000);
  await server.close();
  const { call } = seen;
  assert.deepEqual([call.callId, call.streamId, call.codec, call.direction], ['call-1', 'MZ1', 'PCMU', 'inbound']);
  assert.deepEqual([call.from, call.to, call.isTest], ['01012345678', '07012345678', false]);
  assert.deepEqual(call.customParameters, { customerId: 'c-1' });
  assert.deepEqual(out[0], { event: 'media', media: { payload: b64(fill(0x7f)) }, streamSid: 'MZ1' });
  assert.deepEqual(out[1], { event: 'mark', mark: { name: 'm1' }, streamSid: 'MZ1' });
  assert.equal(seen.digit, '1');
  assert.equal(out[2].event, 'clear');
  assert.deepEqual([out[3].dtmf.digit, out[4].dtmf.digit], ['9', '#']);
  assert.deepEqual(out[5].transfer, {
    targets: [{ number: '01011112222' }, { number: '0212345678', timeoutSec: 20 }],
    onFail: 'resume',
  });
  assert.equal(seen.stopped, true);
});

test('server: handler return hangs up, errors are reported, large frames', async () => {
  const errors = [];
  let sizes = [];
  let mode = 'pcm';
  const server = await new MediaStreamServer(
    async (call) => {
      if (mode === 'pcm') return void call.sendPcm16(pcm(0, 0));
      if (mode === 'boom') throw new Error('boom');
      for await (const event of call) {
        if (event.type === 'media') sizes.push(event.audio.length);
        if (sizes.length === 2) return;
      }
    },
    { host: '127.0.0.1', port: 0, onError: (e) => errors.push(e.message) },
  ).start();

  let ws = await dial(server);
  const start = structuredClone(START);
  start.start.mediaFormat.encoding = 'audio/x-alaw';
  ws.send(JSON.stringify(start));
  const first = await recvJson(ws);
  assert.deepEqual(Buffer.from(first.media.payload, 'base64'), Buffer.from([0xd5, 0xd5])); // A-law silence
  assert.equal(await closeCode(ws), 1000);

  mode = 'boom';
  ws = await dial(server);
  ws.send(JSON.stringify(START));
  await closeCode(ws);
  assert.deepEqual(errors, ['boom']);

  mode = 'sizes';
  ws = await dial(server);
  ws.send(JSON.stringify(START));
  ws.send(media(fill(1, 70000))); // 64-bit length frame
  ws.send(media(fill(2, 300)));
  await closeCode(ws);
  assert.deepEqual(sizes, [70000, 300]);
  await server.close();
});

test('server: signature and path', async () => {
  const calls = [];
  const server = await new MediaStreamServer(async (call) => void calls.push(call.callId), {
    host: '127.0.0.1',
    port: 0,
    secret: SECRET,
    path: '/stream',
  }).start();
  const signed = (ts, secret = SECRET) => ({
    'X-Kat-Call-Id': 'call-1',
    'X-Kat-Stream-Id': 'MZ1',
    'X-Webhook-Timestamp': String(ts),
    'X-Webhook-Signature': computeSignature(secret, ts, 'call-1.MZ1'),
  });
  const now = Math.floor(Date.now() / 1000);
  const results = [];
  for (const [headers, path] of [
    [undefined, '/stream'],
    [signed(now, 'whsec_other'), '/stream'],
    [signed(now - 3600), '/stream'],
    [signed(now), '/other'],
  ]) {
    await dial(server, headers, path).then(
      () => results.push('accepted'),
      (e) => results.push(e.message.slice(-3)),
    );
  }
  assert.deepEqual(results, ['401', '401', '401', '404']);
  const ws = await dial(server, signed(now), '/stream?x=1');
  ws.send(JSON.stringify(START));
  await closeCode(ws);
  assert.deepEqual(calls, ['call-1']);
  await server.close();
});

test('openaiRealtime', async () => {
  const events = [];
  const { state, out } = await withFakeModel(
    async (ws, s) => {
      while (true) {
        const msg = JSON.parse(await ws.recv());
        s.messages.push(msg);
        if (msg.type === 'input_audio_buffer.append') {
          ws.send(JSON.stringify({ type: 'input_audio_buffer.speech_started' }));
          ws.send(JSON.stringify({ type: 'response.output_audio.delta', delta: b64(fill(0x11)) }));
        }
      }
    },
    (url) =>
      openaiRealtime({
        apiKey: 'sk-test',
        instructions: 'Be brief.',
        voice: 'marin',
        greeting: '안녕하세요',
        session: { audio: { input: { turn_detection: { type: 'semantic_vad' } } } },
        url,
        hangup: false,
        onEvent: (call, event) => events.push(event.type),
      }),
    async (ws) => {
      ws.send(media(fill(0x22)));
      return [await recvJson(ws), await recvJson(ws)];
    },
  );
  assert.equal(state.url, '/model?model=gpt-realtime-2.1');
  assert.equal(state.headers.authorization, 'Bearer sk-test');
  assert.deepEqual(state.messages[0], {
    type: 'session.update',
    session: {
      type: 'realtime',
      instructions: 'Be brief.',
      audio: {
        input: { format: { type: 'audio/pcmu' }, turn_detection: { type: 'semantic_vad' } },
        output: { format: { type: 'audio/pcmu' }, voice: 'marin' },
      },
    },
  });
  assert.equal(state.messages[1].type, 'response.create');
  assert.ok(state.messages[1].response.instructions.includes('안녕하세요'));
  assert.deepEqual(state.messages[2], { type: 'input_audio_buffer.append', audio: b64(fill(0x22)) });
  assert.equal(out[0].event, 'clear');
  assert.equal(out[1].media.payload, b64(fill(0x11)));
  assert.deepEqual(events.slice(0, 2), ['input_audio_buffer.speech_started', 'response.output_audio.delta']);
  assert.equal(state.closed, true);
});

test('geminiLive', async () => {
  const { state, out } = await withFakeModel(
    async (ws, s) => {
      s.messages.push(JSON.parse(await ws.recv()));
      ws.send(Buffer.from(JSON.stringify({ setupComplete: {} }))); // binary JSON frame
      while (true) {
        const msg = JSON.parse(await ws.recv());
        s.messages.push(msg);
        if (msg.realtimeInput) {
          ws.send(JSON.stringify({ serverContent: { interrupted: true } }));
          ws.send(
            JSON.stringify({
              serverContent: { modelTurn: { parts: [{ inlineData: { data: b64(pcm(300, 300, 300, -600, -600, -600)) } }] } },
            }),
          );
        }
      }
    },
    (url) =>
      geminiLive({ apiKey: 'g-key', instructions: 'Be brief.', voice: 'Kore', greeting: '안녕하세요', setup: { inputAudioTranscription: {} }, url, hangup: false }),
    async (ws) => {
      ws.send(media(fill(0xff)));
      return [await recvJson(ws), await recvJson(ws)];
    },
  );
  assert.equal(state.url, '/model?key=g-key');
  assert.deepEqual(state.messages[0], {
    setup: {
      model: 'models/gemini-4-live',
      generationConfig: {
        responseModalities: ['AUDIO'],
        speechConfig: { voiceConfig: { prebuiltVoiceConfig: { voiceName: 'Kore' } } },
      },
      systemInstruction: { parts: [{ text: 'Be brief.' }] },
      inputAudioTranscription: {},
    },
  });
  assert.equal(state.messages[1].clientContent.turnComplete, true);
  const sent = state.messages[2].realtimeInput.audio;
  assert.equal(sent.mimeType, 'audio/pcm;rate=8000');
  assert.deepEqual(Buffer.from(sent.data, 'base64'), Buffer.alloc(320));
  assert.equal(out[0].event, 'clear');
  assert.deepEqual(Buffer.from(out[1].media.payload, 'base64'), pcm16ToUlaw(pcm(300, -600)));
});

for (const [fmt, agentAudio, check] of [
  ['ulaw_8000', fill(0x33), (chunk, payload) => {
    assert.deepEqual(chunk, fill(0xff));
    assert.equal(payload, b64(fill(0x33)));
  }],
  ['pcm_16000', pcm(500, 500, -500, -500), (chunk, payload) => {
    assert.equal(chunk.length, 640);
    assert.deepEqual(Buffer.from(payload, 'base64'), pcm16ToUlaw(pcm(500, -500)));
  }],
]) {
  test(`elevenlabsAgent ${fmt}`, async () => {
    const { state, out } = await withFakeModel(
      async (ws, s) => {
        s.messages.push(JSON.parse(await ws.recv()));
        ws.send(
          JSON.stringify({
            type: 'conversation_initiation_metadata',
            conversation_initiation_metadata_event: { conversation_id: 'c1', agent_output_audio_format: fmt, user_input_audio_format: fmt },
          }),
        );
        ws.send(JSON.stringify({ type: 'ping', ping_event: { event_id: 7 } }));
        while (true) {
          const msg = JSON.parse(await ws.recv());
          s.messages.push(msg);
          if (msg.user_audio_chunk && !s.answered) {
            s.answered = true;
            ws.send(JSON.stringify({ type: 'interruption', interruption_event: { event_id: 1 } }));
            ws.send(JSON.stringify({ type: 'audio', audio_event: { audio_base_64: b64(agentAudio), event_id: 2 } }));
          }
        }
      },
      (url) =>
        elevenlabsAgent({ agentId: 'agent_1', instructions: 'Be brief.', greeting: '안녕하세요', init: { dynamic_variables: { name: 'kim' } }, url }),
      (ws) => sendUntil(ws, fill(0xff), 2),
    );
    assert.equal(state.url, '/model?agent_id=agent_1');
    assert.deepEqual(state.messages[0], {
      type: 'conversation_initiation_client_data',
      conversation_config_override: { agent: { prompt: { prompt: 'Be brief.' }, first_message: '안녕하세요' } },
      dynamic_variables: { name: 'kim' },
    });
    assert.ok(state.messages.some((m) => m.type === 'pong' && m.event_id === 7));
    const chunk = Buffer.from(state.messages.find((m) => m.user_audio_chunk).user_audio_chunk, 'base64');
    assert.equal(out[0].event, 'clear');
    check(chunk, out[1].media.payload);
  });
}

test('deepgramAgent', async () => {
  const start = structuredClone(START);
  start.start.mediaFormat.encoding = 'audio/x-alaw';
  const { state, out } = await withFakeModel(
    async (ws, s) => {
      ws.send(JSON.stringify({ type: 'Welcome', request_id: 'r1' }));
      s.messages.push(JSON.parse(await ws.recv()));
      ws.send(JSON.stringify({ type: 'SettingsApplied' }));
      while (true) {
        const msg = await ws.recv();
        s.messages.push(msg);
        if (typeof msg !== 'string' && !s.answered) {
          s.answered = true;
          ws.send(JSON.stringify({ type: 'UserStartedSpeaking' }));
          ws.send(fill(0x44));
        }
      }
    },
    (url) =>
      deepgramAgent({
        apiKey: 'dg-key',
        instructions: 'Be brief.',
        greeting: '안녕하세요',
        think: { type: 'open_ai', model: 'gpt-4o' },
        settings: { agent: { listen: { provider: { language: 'ko' } } } },
        url,
        keepAliveMs: 50,
        hangup: false,
      }),
    async (ws) => {
      const got = await sendUntil(ws, fill(0x55), 2);
      await sleep(120);
      return got;
    },
    start,
  );
  assert.equal(state.headers.authorization, 'Token dg-key');
  assert.deepEqual(state.messages[0], {
    type: 'Settings',
    audio: {
      input: { encoding: 'alaw', sample_rate: 8000 },
      output: { encoding: 'alaw', sample_rate: 8000, container: 'none' },
    },
    agent: {
      listen: { provider: { type: 'deepgram', model: 'nova-3', language: 'ko' } },
      think: { provider: { type: 'open_ai', model: 'gpt-4o' }, prompt: 'Be brief.' },
      speak: { provider: { type: 'deepgram', model: 'aura-2-thalia-en' } },
      greeting: '안녕하세요',
    },
  });
  assert.ok(state.messages.some((m) => Buffer.isBuffer(m) && m.equals(fill(0x55))));
  assert.ok(state.messages.includes(JSON.stringify({ type: 'KeepAlive' })));
  assert.equal(out[0].event, 'clear');
  assert.equal(out[1].media.payload, b64(fill(0x44)));
});

async function toolRun(tool, direction, options, drive) {
  const start = structuredClone(START);
  start.start.direction = direction;
  return withFakeModel(
    async (ws, s) => {
      while (true) {
        const msg = JSON.parse(await ws.recv());
        s.messages.push(msg);
        if (msg.type === 'input_audio_buffer.append' && !s.called) {
          s.called = true;
          ws.send(JSON.stringify({ type: 'response.output_audio.delta', delta: b64(fill(0x11)) }));
          ws.send(JSON.stringify({ type: 'response.output_item.done', item: { type: 'function_call', name: tool, call_id: 'fc_1', arguments: '{}' } }));
          ws.send(JSON.stringify({ type: 'response.done' }));
        }
      }
    },
    (url) => openaiRealtime({ apiKey: 'k', instructions: 'x', url, ...options }),
    async (ws) => {
      ws.send(media(fill(0x22)));
      const out = [await recvJson(ws), await recvJson(ws)];
      // KAT reports the mark once the model's words have played
      ws.send(JSON.stringify({ event: 'mark', streamSid: 'MZ1', mark: { name: out[1].mark.name } }));
      return { out, extra: await drive(ws) };
    },
    start,
  );
}

test('openaiRealtime hang_up tool', async () => {
  const { state, out } = await toolRun('hang_up', 'outbound', { transferTo: ['01011112222'] }, (ws) => closeCode(ws));
  assert.deepEqual(state.messages[0].session.tools.map((t) => t.name), ['hang_up']); // no transfer on outbound
  assert.equal(out.out[0].event, 'media');
  assert.deepEqual(out.out[1], { event: 'mark', mark: { name: 'katcloud:hang_up' }, streamSid: 'MZ1' });
  assert.ok(state.messages.some((m) => m.item?.type === 'function_call_output' && m.item.call_id === 'fc_1'));
  assert.equal(out.extra, 1000); // the server hung up
});

test('openaiRealtime transfer_call tool', async () => {
  const { state, out } = await toolRun(
    'transfer_call',
    'inbound',
    { transferTo: ['01011112222'], session: { tools: [{ type: 'function', name: 'mine' }] } },
    async (ws) => {
      const transfer = await recvJson(ws);
      ws.send(JSON.stringify({ event: 'transfer.failed', streamSid: 'MZ1', transfer: { reason: 'NO_TARGET_ANSWERED', resumed: true } }));
      await sleep(200);
      return transfer;
    },
  );
  assert.deepEqual(state.messages[0].session.tools.map((t) => t.name), ['mine', 'hang_up', 'transfer_call']);
  assert.equal(out.out[1].mark.name, 'katcloud:transfer_call');
  assert.deepEqual(out.extra.transfer, { targets: [{ number: '01011112222' }], onFail: 'resume' });
  assert.equal(state.messages.at(-1).type, 'response.create'); // the model is told the transfer failed
  assert.ok(state.messages.at(-2).item.content[0].text.includes('transfer failed'));
});
