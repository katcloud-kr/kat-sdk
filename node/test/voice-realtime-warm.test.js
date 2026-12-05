// Warm transfer on the speech-to-speech connectors (OpenAI Realtime, Gemini Live, ElevenLabs, Deepgram).
// Loopback only: a fake model server on one side, FakePhone on the other.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  FakePhone,
  MediaStreamServer,
  _WARM_AGENT_HANGUP,
  createWebSocketServer,
  deepgramAgent,
  elevenlabsAgent,
  geminiLive,
  openaiRealtime,
} from '../voice.js';

const STAFF = '01012345678';
const SUMMARY = '김민수 고객님이 주문 A1 환불을 요청하십니다.';
const WARM_ARGS = { message: '담당자에게 연결해 드릴게요.', summary: SUMMARY };
const DIRECT_ARGS = { message: '담당자에게 연결해 드릴게요.' };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const b64 = (buf) => Buffer.from(buf).toString('base64');
const json = (value) => JSON.stringify(value);

/** Wait until a message from the SDK to the model matches. */
async function until(state, match, ms = 5000) {
  for (let waited = 0; waited < ms; waited += 20) {
    const found = state.messages.find(match);
    if (found) return found;
    await sleep(20);
  }
  throw new Error('no matching message; got ' + JSON.stringify(state.messages));
}

const openai = {
  name: 'openaiRealtime',
  make: (url, opts = {}) => openaiRealtime({ apiKey: 'k', instructions: 'x', url, hangup: false, transferTo: [STAFF], ...opts }),
  ready: (ws, state) => until(state, (m) => m.type === 'session.update'),
  transferSpec: (state) => state.messages[0].session.tools.find((t) => t.name === 'transfer_call'),
  async transfer(ws, state, args) {
    ws.send(json({ type: 'response.created' }));
    const item = { type: 'function_call', name: 'transfer_call', call_id: 'fc1', arguments: json(args) };
    ws.send(json({ type: 'response.output_item.done', item }));
    await until(state, (m) => m.item?.type === 'function_call_output');
    ws.send(json({ type: 'response.done' }));
  },
  askedToBrief: (m) => m.type === 'response.create' && String(m.response?.instructions ?? '').includes(SUMMARY),
  speak(ws) {
    ws.send(json({ type: 'response.created' }));
    ws.send(json({ type: 'response.output_audio.delta', delta: b64(Buffer.alloc(160, 0x11)) }));
    ws.send(json({ type: 'response.done' }));
  },
  callerAudio: (m) => m.type === 'input_audio_buffer.append',
  told: (m, text) => m.type === 'conversation.item.create' && m.item?.content?.[0]?.text === text,
};

const gemini = {
  name: 'geminiLive',
  make: (url, opts = {}) => geminiLive({ apiKey: 'k', instructions: 'x', url, hangup: false, transferTo: [STAFF], ...opts }),
  async ready(ws, state) {
    await until(state, (m) => 'setup' in m);
    ws.send(json({ setupComplete: {} }));
  },
  transferSpec: (state) => state.messages[0].setup.tools[0].functionDeclarations.find((d) => d.name === 'transfer_call'),
  async transfer(ws, state, args) {
    ws.send(json({ toolCall: { functionCalls: [{ id: 'c1', name: 'transfer_call', args }] } }));
    await until(state, (m) => 'toolResponse' in m);
    ws.send(json({ serverContent: { turnComplete: true } }));
  },
  askedToBrief: (m) => JSON.stringify(m.clientContent?.turns ?? []).includes(SUMMARY),
  speak(ws) {
    const part = { inlineData: { mimeType: 'audio/pcm;rate=24000', data: b64(Buffer.alloc(960, 1)) } };
    ws.send(json({ serverContent: { modelTurn: { parts: [part] } } }));
    ws.send(json({ serverContent: { turnComplete: true } }));
  },
  callerAudio: (m) => 'realtimeInput' in m,
  told: (m, text) => m.clientContent?.turns?.[0]?.parts?.[0]?.text === text,
};

const elevenlabs = {
  name: 'elevenlabsAgent',
  make: (url, opts = {}) => elevenlabsAgent({ agentId: 'a', url, hangup: false, transferTo: [STAFF], ...opts }),
  async ready(ws, state) {
    await until(state, (m) => m.type === 'conversation_initiation_client_data');
    const meta = { user_input_audio_format: 'ulaw_8000', agent_output_audio_format: 'ulaw_8000' };
    ws.send(json({ type: 'conversation_initiation_metadata', conversation_initiation_metadata_event: meta }));
  },
  transferSpec: null, // the client tools are defined on the agent in ElevenLabs
  async transfer(ws, state, args) {
    const tc = { tool_name: 'transfer_call', tool_call_id: 't1', parameters: args };
    ws.send(json({ type: 'client_tool_call', client_tool_call: tc }));
    await until(state, (m) => m.tool_call_id === 't1');
    // no end-of-turn event: the transfer starts once the agent has been quiet for a moment
  },
  askedToBrief: (m) => m.type === 'user_message' && String(m.text ?? '').includes(SUMMARY),
  speak(ws) {
    ws.send(json({ type: 'audio', audio_event: { audio_base_64: b64(Buffer.alloc(160, 0x11)) } }));
  },
  callerAudio: (m) => 'user_audio_chunk' in m,
  told: (m, text) => m.type === 'user_message' && m.text === text,
};

const deepgram = {
  name: 'deepgramAgent',
  make: (url, opts = {}) => deepgramAgent({ apiKey: 'k', instructions: 'x', url, hangup: false, transferTo: [STAFF], ...opts }),
  async ready(ws, state) {
    await until(state, (m) => m.type === 'Settings');
    ws.send(json({ type: 'SettingsApplied' }));
  },
  transferSpec: (state) => state.messages[0].agent.think.functions.find((f) => f.name === 'transfer_call'),
  async transfer(ws, state, args) {
    ws.send(json({ type: 'ConversationText', role: 'assistant', content: args.message }));
    const fn = { id: 'f1', name: 'transfer_call', arguments: json(args), client_side: true };
    ws.send(json({ type: 'FunctionCallRequest', functions: [fn] }));
    await until(state, (m) => m.type === 'FunctionCallResponse');
    ws.send(json({ type: 'AgentAudioDone' }));
  },
  askedToBrief: (m) => m.type === 'InjectAgentMessage' && m.message === SUMMARY,
  speak(ws) {
    ws.send(json({ type: 'ConversationText', role: 'assistant', content: SUMMARY }));
    ws.send(Buffer.alloc(160, 0x11));
    ws.send(json({ type: 'AgentAudioDone' }));
  },
  callerAudio: (m) => 'binary' in m,
  told: (m, text) => m.type === 'InjectUserMessage' && m.content === text,
};

const CONNECTORS = [openai, gemini, elevenlabs, deepgram];

/** A fake model server, a MediaStreamServer with the connector, and a FakePhone; `drive` plays both sides. */
async function callWith(connector, drive, opts = {}) {
  const state = { messages: [] };
  let connected;
  const modelWs = new Promise((resolve) => (connected = resolve));
  const fake = createWebSocketServer({}, (ws) => {
    connected(ws);
    (async () => {
      try {
        while (true) {
          const raw = await ws.recv();
          state.messages.push(typeof raw === 'string' ? JSON.parse(raw) : { binary: raw.length });
        }
      } catch {}
    })();
  });
  await new Promise((r) => fake.listen(0, '127.0.0.1', r));
  const errors = [];
  const handler = connector.make(`ws://127.0.0.1:${fake.address().port}/model`, opts);
  const server = await new MediaStreamServer(handler, { host: '127.0.0.1', port: 0, onError: (e) => errors.push(e) }).start();
  const phone = await new FakePhone(server).connect();
  let out;
  try {
    const ws = await modelWs;
    await connector.ready(ws, state);
    await phone.sendAudio(Buffer.alloc(160, 0xff), { realtime: false }); // the caller talks to the model
    await until(state, connector.callerAudio);
    out = await drive(phone, ws, state);
  } finally {
    await phone.hangup();
    await server.close();
    fake.closeAllConnections?.();
    await new Promise((r) => fake.close(r));
  }
  assert.deepEqual(errors, []);
  return { state, out };
}

const heard = (connector, state) => state.messages.filter(connector.callerAudio).length;

for (const connector of CONNECTORS) {
  test(`${connector.name}: brief the staff member, then bridge`, async () => {
    const { state, out } = await callWith(
      connector,
      async (phone, ws, state) => {
        await connector.transfer(ws, state, WARM_ARGS);
        const transfer = await phone.waitFor('transfer');
        const before = heard(connector, state);
        phone.answerTransfer({ number: STAFF, warm: true, bridgeTimeoutSec: 40 });
        await phone.sendAudio(Buffer.alloc(320, 2), { realtime: false, track: 'agent' }); // "네, 말씀하세요"
        await phone.sendAudio(Buffer.alloc(160, 3), { realtime: false }); // the caller is on hold
        await until(state, connector.askedToBrief);
        connector.speak(ws);
        const bridge = await phone.waitFor('transfer.bridge');
        await sleep(100);
        const staffFrames = heard(connector, state) - before;
        const messages = [...phone.messages];
        await phone.bridged();
        return { transfer, bridge, staffFrames, messages };
      },
      { warmTransfer: true, bridgeTimeoutSec: 40 },
    );
    assert.deepEqual(out.transfer.transfer, { targets: [{ number: STAFF }], onFail: 'resume', mode: 'warm', bridgeTimeoutSec: 40 });
    assert.deepEqual(Object.keys(out.bridge).sort(), ['event', 'streamSid']);
    const marks = out.messages.filter((m) => m.event === 'mark').map((m) => m.mark.name);
    assert.deepEqual(marks, ['katcloud:transfer_call', 'katcloud:bridge']);
    const after = out.messages.slice(out.messages.indexOf(out.transfer) + 1).map((m) => m.event);
    assert.ok(after.includes('media')); // the briefing, heard by the staff member
    assert.ok(after.indexOf('media') < after.indexOf('mark'));
    assert.equal(out.staffFrames, 0); // neither the staff member nor the caller on hold reach the model
    if (connector.transferSpec) assert.ok(connector.transferSpec(state).parameters.required.includes('summary'));
  });

  test(`${connector.name}: no summary is a direct transfer`, async () => {
    const { state, out } = await callWith(
      connector,
      async (phone, ws, state) => {
        await connector.transfer(ws, state, DIRECT_ARGS);
        const transfer = await phone.waitFor('transfer');
        phone.answerTransfer({ number: STAFF }); // a direct transfer: the stream ends
        await sleep(100);
        return transfer;
      },
      { warmTransfer: true },
    );
    assert.deepEqual(out.transfer, { targets: [{ number: STAFF }], onFail: 'resume' });
    assert.ok(!state.messages.some(connector.askedToBrief));
  });

  test(`${connector.name}: the staff member hangs up before the bridge`, async () => {
    const { out } = await callWith(
      connector,
      async (phone, ws, state) => {
        await connector.transfer(ws, state, WARM_ARGS);
        await phone.waitFor('transfer');
        phone.answerTransfer({ number: STAFF, warm: true });
        await until(state, connector.askedToBrief);
        phone.sendEvent('transfer.failed', { reason: 'AGENT_HANGUP', mode: 'warm', resumed: true });
        await until(state, (m) => connector.told(m, _WARM_AGENT_HANGUP));
        connector.speak(ws); // the model tells the caller
        await sleep(200);
        const before = heard(connector, state);
        await phone.sendAudio(Buffer.alloc(160, 4), { realtime: false }); // the caller talks to the model again
        await until(state, () => heard(connector, state) > before);
        return [...phone.events];
      },
      { warmTransfer: true },
    );
    assert.ok(!out.includes('transfer.bridge'));
    assert.ok(out.includes('clear')); // what was left of the briefing is not played to the caller
  });

  test(`${connector.name}: bridgeTimeoutSec range`, () => {
    for (const bad of [0, 121, 2.5]) {
      assert.throws(() => connector.make('ws://127.0.0.1:1/model', { warmTransfer: true, bridgeTimeoutSec: bad }), RangeError);
    }
    connector.make('ws://127.0.0.1:1/model', { warmTransfer: true, bridgeTimeoutSec: 120 });
  });
}

for (const connector of [openai, gemini]) {
  test(`${connector.name}: warm transfer is off by default`, async () => {
    const { state } = await callWith(connector, async () => null);
    assert.deepEqual(connector.transferSpec(state).parameters?.properties ?? {}, {});
  });
}
