// Tools (your own handlers, hang-up, transfer) on every voice model connector. Loopback only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  MediaStreamServer,
  WebSocketClosed,
  connectWebSocket,
  createWebSocketServer,
  deepgramAgent,
  elevenlabsAgent,
  geminiLive,
  openaiRealtime,
} from '../voice.js';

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
const b64 = (buf) => Buffer.from(buf).toString('base64');
const media = (byte) =>
  JSON.stringify({ event: 'media', streamSid: 'MZ1', media: { track: 'inbound', payload: b64(Buffer.alloc(160, byte)) } });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const recvJson = async (ws, ms = 3000) =>
  JSON.parse(await Promise.race([ws.recv(), sleep(ms).then(() => Promise.reject(new Error('timeout')))]));

const checkOrder = {
  name: 'check_order',
  description: 'Look up an order.',
  parameters: { type: 'object', properties: { order_id: { type: 'string' } }, required: ['order_id'] },
  handler: async ({ order_id }, call) => {
    await sleep(50);
    return { order: order_id, status: '배송 완료', caller: call.from };
  },
};
const broken = {
  name: 'broken',
  handler: () => {
    throw new Error('db down');
  },
};

/** Fake model server + media stream server; `drive(ws, state)` plays the phone side. */
async function bridge(modelFn, makeHandler, drive) {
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
  const ws = await connectWebSocket(`ws://127.0.0.1:${server.port}/`);
  ws.send(JSON.stringify({ event: 'connected' }));
  ws.send(JSON.stringify(START));
  let out;
  try {
    out = await drive(ws, state);
  } finally {
    ws.close(1000);
    await server.close();
    fake.closeAllConnections?.();
    await new Promise((r) => fake.close(r));
  }
  assert.equal(state.error, undefined);
  assert.equal(state.modelError, undefined);
  return { state, out };
}

/** Wait until a message from the SDK to the model matches. */
async function until(state, match, ms = 3000) {
  for (let waited = 0; waited < ms; waited += 20) {
    const found = state.messages.find(match);
    if (found) return found;
    await sleep(20);
  }
  throw new Error('no matching message; got ' + JSON.stringify(state.messages));
}

/** The SDK sends the hang-up mark; once the phone reports it as played, the SDK closes the call. */
async function hungUpAfterMark(ws) {
  let msg;
  do msg = await recvJson(ws);
  while (msg.event !== 'mark');
  ws.send(media(0xff)); // the caller's audio keeps coming meanwhile
  await sleep(100);
  ws.send(JSON.stringify({ event: 'mark', streamSid: 'MZ1', mark: msg.mark }));
  try {
    while (true) await Promise.race([ws.recv(), sleep(3000).then(() => Promise.reject(new Error('not hung up')))]);
  } catch (e) {
    assert.ok(e instanceof WebSocketClosed, String(e));
    return [msg.mark.name, e.code];
  }
}

test('openaiRealtime: own tools', async () => {
  const { state } = await bridge(
    async (ws, s) => {
      await until(s, (m) => m.type === 'input_audio_buffer.append');
      ws.send(JSON.stringify({ type: 'response.created' }));
      const calls = [
        ['check_order', '{"order_id":"A1"}'],
        ['broken', ''],
      ];
      calls.forEach(([name, args], i) => {
        const item = { type: 'function_call', name, call_id: `fc_${i}`, arguments: args };
        ws.send(JSON.stringify({ type: 'response.output_item.done', item }));
      });
      await sleep(200); // the slow tool finishes while the response is still running
      assert.equal(s.messages.filter((m) => m.type === 'response.create').length, 0);
      ws.send(JSON.stringify({ type: 'response.done' }));
    },
    (url) => openaiRealtime({ apiKey: 'k', instructions: 'x', url, tools: [checkOrder, broken] }),
    async (ws, s) => {
      ws.send(media(0x22));
      await until(s, (m) => m.type === 'response.create');
      await sleep(100);
    },
  );
  const tools = state.messages[0].session.tools;
  assert.deepEqual(tools.map((t) => t.name), ['check_order', 'broken', 'hang_up']);
  assert.equal(tools[0].type, 'function');
  assert.deepEqual(tools[0].parameters, checkOrder.parameters);
  const outputs = Object.fromEntries(
    state.messages.filter((m) => m.type === 'conversation.item.create').map((m) => [m.item.call_id, m.item.output]),
  );
  assert.deepEqual(JSON.parse(outputs.fc_0), { order: 'A1', status: '배송 완료', caller: '01012345678' });
  assert.equal(outputs.fc_1, 'error: db down');
  assert.equal(state.messages.filter((m) => m.type === 'response.create').length, 2);
});

test('geminiLive: tools and hang_up', async () => {
  const { state, out } = await bridge(
    async (ws, s) => {
      await until(s, (m) => 'setup' in m);
      ws.send(JSON.stringify({ setupComplete: {} }));
      await until(s, (m) => 'realtimeInput' in m);
      ws.send(JSON.stringify({ toolCall: { functionCalls: [{ id: 'c1', name: 'check_order', args: { order_id: 'A1' } }] } }));
      await until(s, (m) => 'toolResponse' in m);
      ws.send(JSON.stringify({ toolCall: { functionCalls: [{ id: 'c2', name: 'hang_up', args: {} }] } }));
      await until(s, (m) => m.toolResponse?.functionResponses[0].id === 'c2');
      ws.send(JSON.stringify({ serverContent: { turnComplete: true } }));
    },
    (url) => geminiLive({ apiKey: 'k', instructions: 'x', url, tools: [checkOrder] }),
    async (ws) => {
      ws.send(media(0xff));
      return hungUpAfterMark(ws);
    },
  );
  const declared = state.messages[0].setup.tools[0].functionDeclarations;
  assert.deepEqual(declared.map((d) => d.name), ['check_order', 'hang_up']);
  assert.ok(!('parameters' in declared[1])); // no empty schema for tools without arguments
  const responses = state.messages.filter((m) => 'toolResponse' in m).map((m) => m.toolResponse.functionResponses[0]);
  assert.equal(JSON.parse(responses[0].response.result).order, 'A1');
  assert.deepEqual(responses[1], { id: 'c2', name: 'hang_up', response: { result: 'ok' } });
  assert.deepEqual(out, ['katcloud:hang_up', 1000]);
});

test('deepgramAgent: tools and transfer', async () => {
  const { state, out } = await bridge(
    async (ws, s) => {
      await until(s, (m) => m.type === 'Settings');
      ws.send(JSON.stringify({ type: 'SettingsApplied' }));
      const functions = [
        { id: 'f1', name: 'check_order', arguments: '{"order_id":"A1"}', client_side: true },
        { id: 'f2', name: 'server_thing', arguments: '{}', client_side: false },
        { id: 'f3', name: 'transfer_call', arguments: '{}', client_side: true },
      ];
      ws.send(JSON.stringify({ type: 'FunctionCallRequest', functions }));
      await until(s, (m) => m.id === 'f3');
      ws.send(JSON.stringify({ type: 'AgentAudioDone' }));
    },
    (url) => deepgramAgent({ apiKey: 'k', instructions: 'x', url, tools: [checkOrder], transferTo: ['01011112222'] }),
    async (ws, s) => {
      const mark = await recvJson(ws);
      ws.send(JSON.stringify({ event: 'mark', streamSid: 'MZ1', mark: mark.mark }));
      const transfer = await recvJson(ws);
      ws.send(JSON.stringify({ event: 'transfer.failed', streamSid: 'MZ1', transfer: { reason: 'NO_TARGET_ANSWERED' } }));
      await until(s, (m) => m.type === 'InjectUserMessage');
      await until(s, (m) => m.id === 'f1');
      return { mark, transfer };
    },
  );
  assert.deepEqual(state.messages[0].agent.think.functions.map((f) => f.name), ['check_order', 'hang_up', 'transfer_call']);
  const replies = state.messages.filter((m) => m.type === 'FunctionCallResponse');
  assert.deepEqual(replies.map((m) => m.id).sort(), ['f1', 'f3']); // the server-side function is left alone
  assert.equal(JSON.parse(replies.find((m) => m.id === 'f1').content).status, '배송 완료');
  assert.equal(out.mark.mark.name, 'katcloud:transfer_call');
  assert.deepEqual(out.transfer.transfer, { targets: [{ number: '01011112222' }], onFail: 'resume' });
  // the think model is a text model: the built-in actions carry the last words
  assert.deepEqual(state.messages[0].agent.think.functions[1].parameters.required, ['message']);
  assert.deepEqual(state.messages[0].agent.think.functions[0].parameters.required, ['order_id']);
});

/** The model calls hang_up after the caller's words; `spokeFirst`: the agent already answered. */
async function deepgramHangUp(spokeFirst) {
  const flags = {};
  const { state, out } = await bridge(
    async (ws, s) => {
      await until(s, (m) => m.type === 'Settings');
      const send = (m) => ws.send(JSON.stringify(m));
      send({ type: 'SettingsApplied' });
      send({ type: 'ConversationText', role: 'assistant', content: 'Hello.' });
      send({ type: 'ConversationText', role: 'user', content: 'Please hang up now.' });
      if (spokeFirst) send({ type: 'ConversationText', role: 'assistant', content: 'Bye now.' });
      const fn = { id: 'h1', name: 'hang_up', arguments: '{"message":"Goodbye!"}', client_side: true };
      send({ type: 'FunctionCallRequest', functions: [fn] });
      await until(s, (m) => m.id === 'h1');
      send({ type: 'AgentAudioDone' }); // the end of an earlier answer
      await sleep(200);
      flags.markEarly = Boolean(flags.markSeen);
      if (!spokeFirst) {
        send({ type: 'AgentStartedSpeaking' });
        send({ type: 'ConversationText', role: 'assistant', content: 'Goodbye!' });
        ws.send(Buffer.alloc(160, 0xff));
        send({ type: 'AgentAudioDone' });
      }
    },
    (url) => deepgramAgent({ apiKey: 'k', instructions: 'x', url }),
    async (ws) => {
      let msg;
      do msg = await recvJson(ws);
      while (msg.event !== 'mark');
      flags.markSeen = true;
      ws.send(JSON.stringify({ event: 'mark', streamSid: 'MZ1', mark: msg.mark }));
      try {
        while (true) await Promise.race([ws.recv(), sleep(3000).then(() => Promise.reject(new Error('not hung up')))]);
      } catch (e) {
        assert.ok(e instanceof WebSocketClosed, String(e));
        return [msg.mark.name, e.code];
      }
    },
  );
  return { state, out, flags };
}

test('deepgramAgent: hang_up without words has the agent say them first', async () => {
  const { state, out, flags } = await deepgramHangUp(false);
  const kinds = state.messages.map((m) => m.type);
  assert.deepEqual(state.messages[kinds.indexOf('InjectAgentMessage')], { type: 'InjectAgentMessage', message: 'Goodbye!' });
  assert.ok(kinds.indexOf('InjectAgentMessage') < kinds.indexOf('FunctionCallResponse'));
  assert.equal(flags.markEarly, false); // not after the AgentAudioDone of an earlier answer
  assert.deepEqual(out, ['katcloud:hang_up', 1000]);
});

test('deepgramAgent: hang_up after the agent spoke says nothing more', async () => {
  const { state, out } = await deepgramHangUp(true);
  assert.ok(!state.messages.some((m) => m.type === 'InjectAgentMessage'));
  assert.deepEqual(out, ['katcloud:hang_up', 1000]);
});

test('deepgramAgent: refused last words still hang up', async () => {
  const { out } = await bridge(
    async (ws, s) => {
      await until(s, (m) => m.type === 'Settings');
      ws.send(JSON.stringify({ type: 'SettingsApplied' }));
      const fn = { id: 'h1', name: 'hang_up', arguments: '{"message":"Goodbye!"}', client_side: true };
      ws.send(JSON.stringify({ type: 'FunctionCallRequest', functions: [fn] }));
      await until(s, (m) => m.type === 'InjectAgentMessage');
      ws.send(JSON.stringify({ type: 'InjectionRefused' }));
      ws.send(JSON.stringify({ type: 'AgentAudioDone' }));
    },
    (url) => deepgramAgent({ apiKey: 'k', instructions: 'x', url }),
    hungUpAfterMark,
  );
  assert.deepEqual(out, ['katcloud:hang_up', 1000]);
});

test('elevenlabsAgent: client tools, and the agent ending the call', async () => {
  const { state, out } = await bridge(
    async (ws, s) => {
      await until(s, (m) => m.type === 'conversation_initiation_client_data');
      const meta = { user_input_audio_format: 'ulaw_8000', agent_output_audio_format: 'ulaw_8000' };
      ws.send(JSON.stringify({ type: 'conversation_initiation_metadata', conversation_initiation_metadata_event: meta }));
      const call = (tool_name, tool_call_id, parameters) =>
        ws.send(JSON.stringify({ type: 'client_tool_call', client_tool_call: { tool_name, tool_call_id, parameters } }));
      call('check_order', 't1', { order_id: 'A1' });
      call('broken', 't2', {});
      await until(s, (m) => m.tool_call_id === 't1');
      ws.send(JSON.stringify({ type: 'audio', audio_event: { audio_base_64: b64(Buffer.alloc(160, 0x33)) } }));
      ws.close(1000); // the agent's own "end call"
    },
    (url) => elevenlabsAgent({ agentId: 'a', url, tools: [checkOrder, broken] }),
    (ws) => hungUpAfterMark(ws),
  );
  const results = Object.fromEntries(state.messages.filter((m) => m.type === 'client_tool_result').map((m) => [m.tool_call_id, m]));
  assert.equal(JSON.parse(results.t1.result).order, 'A1');
  assert.equal(results.t1.is_error, false);
  assert.deepEqual([results.t2.result, results.t2.is_error], ['error: db down', true]);
  assert.deepEqual(out, ['katcloud:hang_up', 1000]);
});
