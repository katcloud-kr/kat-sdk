// Keypad keys: the send_dtmf tool and caller key presses, on every connector. Loopback only, driven by FakePhone.
import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import {
  FakePhone,
  MediaStreamServer,
  _checkDigits,
  createWebSocketServer,
  deepgramAgent,
  elevenlabsAgent,
  geminiLive,
  openaiChat,
  openaiRealtime,
  openaiStt,
  openaiTts,
  pipeline,
} from '../voice.js';

const PRESSED = '(The caller pressed 3 on the keypad.)';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Fake model server + media stream server; `drive(phone, state)` plays the phone side with FakePhone. */
async function phoneBridge(modelFn, makeHandler, drive) {
  const state = { messages: [] };
  const fake = createWebSocketServer({}, (ws) => {
    (async () => {
      try {
        while (true) {
          const raw = await ws.recv();
          if (typeof raw === 'string') state.messages.push(JSON.parse(raw));
        }
      } catch {}
    })();
    modelFn(ws, state).catch((e) => (state.modelError = e));
  });
  await new Promise((r) => fake.listen(0, '127.0.0.1', r));
  const server = await new MediaStreamServer(makeHandler(`ws://127.0.0.1:${fake.address().port}/model`), {
    host: '127.0.0.1',
    port: 0,
    onError: (e) => (state.error = e),
  }).start();
  const phone = await new FakePhone(server, { direction: 'outbound' }).connect();
  let out;
  try {
    out = await drive(phone, state);
  } finally {
    await phone.hangup();
    await server.close();
    fake.closeAllConnections?.();
    await new Promise((r) => fake.close(r));
  }
  assert.equal(state.error, undefined);
  assert.equal(state.modelError, undefined);
  return { state, out };
}

async function until(state, match, ms = 3000) {
  for (let waited = 0; waited < ms; waited += 20) {
    const found = state.messages.find(match);
    if (found) return found;
    await sleep(20);
  }
  throw new Error('no matching message; got ' + JSON.stringify(state.messages));
}

const fnCall = (name, args, callId) => ({ type: 'function_call', name, call_id: callId, arguments: args });

test('checkDigits', () => {
  assert.equal(_checkDigits(' 12 34# '), '1234#');
  assert.equal(_checkDigits('1,,2*'), '1,,2*');
  assert.equal(_checkDigits(5), '5');
  for (const bad of ['', ',', '12a', '1'.repeat(21), null]) assert.throws(() => _checkDigits(bad));
});

test('openaiRealtime: send_dtmf and caller keys', async () => {
  const { state } = await phoneBridge(
    async (ws, state) => {
      await until(state, (m) => m.type === 'session.update');
      ws.send(JSON.stringify({ type: 'response.created' }));
      ws.send(JSON.stringify({ type: 'response.output_item.done', item: fnCall('send_dtmf', '{"digits":"1,2#"}', 'd1') }));
      ws.send(JSON.stringify({ type: 'response.output_item.done', item: fnCall('send_dtmf', '{"digits":"9x"}', 'd2') }));
      await until(state, (m) => m.item?.call_id === 'd1');
      ws.send(JSON.stringify({ type: 'response.done' }));
      await until(state, (m) => m.item?.role === 'user');
      ws.send(JSON.stringify({ type: 'response.created' }));
      await sleep(300);
      ws.send(JSON.stringify({ type: 'response.done' }));
    },
    (url) => openaiRealtime({ apiKey: 'k', instructions: 'x', url, dtmf: true, hangup: false }),
    async (phone, state) => {
      await phone.waitFor((m) => m.event === 'dtmf' && m.dtmf.digit === '#');
      await until(state, (m) => m.item?.call_id === 'd2');
      await phone.press('3');
      await until(state, (m) => m.item?.role === 'user');
      await sleep(500);
    },
  );
  const tools = state.messages[0].session.tools;
  assert.deepEqual(
    tools.map((t) => t.name),
    ['send_dtmf'],
  );
  assert.deepEqual(tools[0].parameters.required, ['digits']);
  const outputs = Object.fromEntries(
    state.messages.filter((m) => m.item?.type === 'function_call_output').map((m) => [m.item.call_id, m.item.output]),
  );
  assert.equal(outputs.d1, 'pressed 1,2#');
  assert.match(outputs.d2, /^error: only 0-9/);
  // a bad request gets one follow-up (to correct it), good key presses none; the caller's key gets one
  assert.equal(state.messages.filter((m) => m.type === 'response.create').length, 2);
  const texts = state.messages.filter((m) => m.item?.role === 'user').map((m) => m.item.content[0].text);
  assert.deepEqual(texts, [PRESSED]);
});

test('openaiRealtime: send_dtmf is off by default', async () => {
  const { state, out } = await phoneBridge(
    async (ws, state) => {
      await until(state, (m) => m.type === 'session.update');
      ws.send(JSON.stringify({ type: 'response.output_item.done', item: fnCall('send_dtmf', '{"digits":"1"}', 'd1') }));
    },
    (url) => openaiRealtime({ apiKey: 'k', instructions: 'x', url, hangup: false }),
    async (phone) => {
      await sleep(300);
      return phone.dtmf;
    },
  );
  assert.equal(state.messages[0].session.tools, undefined);
  assert.equal(out, '');
  assert.equal(state.messages.filter((m) => m.type === 'conversation.item.create').length, 0);
});

test('geminiLive: send_dtmf and caller keys', async () => {
  const { state, out } = await phoneBridge(
    async (ws, state) => {
      await until(state, (m) => 'setup' in m);
      ws.send(JSON.stringify({ setupComplete: {} }));
      ws.send(JSON.stringify({ toolCall: { functionCalls: [{ id: 'c1', name: 'send_dtmf', args: { digits: '0' } }] } }));
    },
    (url) => geminiLive({ apiKey: 'k', instructions: 'x', url, dtmf: true }),
    async (phone, state) => {
      await phone.waitFor('dtmf');
      await phone.press('3');
      await until(state, (m) => 'clientContent' in m);
      await until(state, (m) => 'toolResponse' in m);
      return phone.dtmf;
    },
  );
  const declared = state.messages[0].setup.tools[0].functionDeclarations;
  assert.deepEqual(
    declared.map((d) => d.name),
    ['hang_up', 'send_dtmf'],
  );
  assert.equal(out, '0');
  const response = state.messages.find((m) => 'toolResponse' in m).toolResponse.functionResponses[0];
  assert.deepEqual(response.response, { result: 'pressed 0' });
  assert.deepEqual(state.messages.find((m) => 'clientContent' in m).clientContent, {
    turns: [{ role: 'user', parts: [{ text: PRESSED }] }],
    turnComplete: true,
  });
});

test('deepgramAgent: send_dtmf and caller keys', async () => {
  const { state, out } = await phoneBridge(
    async (ws, state) => {
      await until(state, (m) => m.type === 'Settings');
      ws.send(JSON.stringify({ type: 'SettingsApplied' }));
      const fn = { id: 'f1', name: 'send_dtmf', arguments: '{"digits":"*7"}', client_side: true };
      ws.send(JSON.stringify({ type: 'FunctionCallRequest', functions: [fn] }));
    },
    (url) => deepgramAgent({ apiKey: 'k', instructions: 'x', url, dtmf: true, hangup: false }),
    async (phone, state) => {
      await phone.waitFor((m) => m.event === 'dtmf' && m.dtmf.digit === '7');
      await phone.press('3');
      await until(state, (m) => m.type === 'InjectUserMessage');
      return phone.dtmf;
    },
  );
  assert.deepEqual(
    state.messages[0].agent.think.functions.map((f) => f.name),
    ['send_dtmf'],
  );
  assert.equal(out, '*7');
  assert.equal(state.messages.find((m) => m.type === 'FunctionCallResponse').content, 'pressed *7');
  assert.equal(state.messages.find((m) => m.type === 'InjectUserMessage').content, PRESSED);
});

test('elevenlabsAgent: send_dtmf client tool and caller keys', async () => {
  const { state, out } = await phoneBridge(
    async (ws, state) => {
      await until(state, (m) => m.type === 'conversation_initiation_client_data');
      const meta = { user_input_audio_format: 'ulaw_8000', agent_output_audio_format: 'ulaw_8000' };
      ws.send(JSON.stringify({ type: 'conversation_initiation_metadata', conversation_initiation_metadata_event: meta }));
      const tc = { tool_name: 'send_dtmf', tool_call_id: 't1', parameters: { digits: '5' } };
      ws.send(JSON.stringify({ type: 'client_tool_call', client_tool_call: tc }));
    },
    (url) => elevenlabsAgent({ agentId: 'a', url, dtmf: true }),
    async (phone, state) => {
      await phone.waitFor('dtmf');
      await phone.press('3');
      await until(state, (m) => m.type === 'user_message');
      await until(state, (m) => m.type === 'client_tool_result');
      return phone.dtmf;
    },
  );
  assert.equal(out, '5');
  const result = state.messages.find((m) => m.type === 'client_tool_result');
  assert.deepEqual([result.result, result.is_error], ['pressed 5', false]);
  assert.equal(state.messages.find((m) => m.type === 'user_message').text, PRESSED);
});

test('pipeline: send_dtmf and caller keys', async () => {
  const replies = [
    [{ tool_calls: [{ index: 0, id: 'tc1', function: { name: 'send_dtmf', arguments: '{"digits":"2"}' } }] }],
    [{ content: '3번을 누르셨네요, 확인했습니다.' }],
  ];
  const chat = [];
  const web = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', () => {
      if (req.url.endsWith('/chat/completions')) {
        chat.push(JSON.parse(raw));
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        for (const delta of replies.shift()) res.write(`data: ${JSON.stringify({ choices: [{ delta }] })}\n\n`);
        res.end('data: [DONE]\n\n');
      } else res.writeHead(200).end(Buffer.alloc(960));
    });
  });
  let sttWs = null;
  const stt = createWebSocketServer({}, (ws) => {
    sttWs = ws;
    (async () => {
      try {
        while (true) await ws.recv();
      } catch {}
    })();
  });
  await new Promise((r) => web.listen(0, '127.0.0.1', r));
  await new Promise((r) => stt.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${web.address().port}`;
  const events = [];
  const server = await new MediaStreamServer(
    pipeline({
      stt: openaiStt({ apiKey: 'k', url: `ws://127.0.0.1:${stt.address().port}/listen` }),
      llm: openaiChat({ apiKey: 'k', baseUrl: base }),
      tts: openaiTts({ apiKey: 'k', baseUrl: base }),
      instructions: 'x',
      hangup: false,
      dtmf: true,
      onEvent: (call, event) => events.push(event),
    }),
    { host: '127.0.0.1', port: 0 },
  ).start();
  const phone = await new FakePhone(server, { direction: 'outbound' }).connect();
  try {
    for (let i = 0; i < 100 && !sttWs; i++) await sleep(20);
    const transcript = '원하시는 메뉴를 누르세요. 상담원은 2번.';
    sttWs.send(JSON.stringify({ type: 'conversation.item.input_audio_transcription.completed', transcript }));
    await phone.waitFor('dtmf');
    await sleep(200);
    await phone.press('3');
    await phone.waitForAudio(0.02);
    assert.equal(phone.dtmf, '2');
  } finally {
    await phone.hangup();
    await server.close();
    for (const s of [web, stt]) {
      s.closeAllConnections?.();
      await new Promise((r) => s.close(r));
    }
  }
  assert.equal(chat.length, 2);
  assert.equal(chat[0].tools[0].function.name, 'send_dtmf');
  const history = chat[1].messages;
  assert.deepEqual(history.at(-2), { role: 'tool', tool_call_id: 'tc1', content: 'pressed 2' });
  assert.deepEqual(history.at(-1), { role: 'user', content: PRESSED });
  assert.ok(events.some((e) => e.type === 'dtmf' && e.digit === '3'));
});
