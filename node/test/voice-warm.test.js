// Warm transfer: brief the staff member before the caller is connected. Loopback only, driven by FakePhone.
import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import { CallTrace } from '../voice-trace.js';
import {
  Call,
  FakePhone,
  MediaStreamServer,
  StreamEvent,
  _WARM_AGENT_HANGUP,
  _WARM_TRANSFER_FAILED,
  _TRANSFER_FAILED,
  _checkBridgeTimeout,
  _transferFailedNote,
  createWebSocketServer,
  openaiChat,
  openaiStt,
  openaiTts,
  pipeline,
} from '../voice.js';

const STAFF = '01012345678';
const SUMMARY = '김민수 고객님이 주문 A1 환불을 요청하십니다.';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const toolCall = (name, args, id = 'tc1') => ({ tool_calls: [{ index: 0, id, function: { name, arguments: args } }] });

async function withPhone(handler, drive, phoneOpts = {}) {
  const errors = [];
  const server = await new MediaStreamServer(handler, { host: '127.0.0.1', port: 0, onError: (e) => errors.push(e) }).start();
  const phone = await new FakePhone(server, phoneOpts).connect();
  try {
    return await drive(phone);
  } finally {
    await phone.hangup();
    await server.close();
    assert.deepEqual(errors, []);
  }
}

test('call: warm transfer messages, tracks and briefing', async () => {
  const seen = {};
  const handler = async (call) => {
    call.transfer(STAFF, { onFail: 'resume' }); // a direct transfer stays as it was
    call.transfer([STAFF, { number: '0212345678', timeoutSec: 15 }], { onFail: 'resume', warm: true, bridgeTimeoutSec: 20 });
    call.transfer(STAFF, { warm: true });
    for await (const event of call) {
      if (event.type === 'transfer.answered') {
        seen.briefing = call.briefing;
        call.sendAudio(Buffer.alloc(160, 1)); // reaches only the staff member
      } else if (event.type === 'media') {
        (seen.tracks ??= []).push(event.track);
        if (event.track === 'agent') call.cancelTransfer();
      } else if (event.type === 'transfer.failed') {
        seen.afterFailed = [call.briefing, call.transferResult];
        call.bridgeTransfer();
        return;
      }
    }
  };
  const messages = await withPhone(handler, async (phone) => {
    await phone.waitFor('transfer');
    await phone.waitFor('transfer');
    await phone.waitFor('transfer');
    phone.answerTransfer({ number: STAFF, warm: true, bridgeTimeoutSec: 20 });
    await phone.waitFor('media');
    await phone.sendAudio(Buffer.alloc(160, 2), { track: 'agent' });
    await phone.waitFor('transfer.cancel');
    phone.sendEvent('transfer.failed', { reason: 'CANCELLED', mode: 'warm', resumed: true });
    await phone.waitFor('transfer.bridge');
    await phone.waitClosed();
    return phone.messages;
  });
  const transfers = messages.filter((m) => m.event === 'transfer').map((m) => m.transfer);
  assert.deepEqual(transfers[0], { targets: [{ number: STAFF }], onFail: 'resume' });
  assert.deepEqual(transfers[1], {
    targets: [{ number: STAFF }, { number: '0212345678', timeoutSec: 15 }],
    onFail: 'resume',
    mode: 'warm',
    bridgeTimeoutSec: 20,
  });
  assert.deepEqual(transfers[2], { targets: [{ number: STAFF }], onFail: 'hangup', mode: 'warm' });
  const controls = messages.filter((m) => m.event.startsWith('transfer.'));
  assert.deepEqual(controls.map((m) => m.event), ['transfer.cancel', 'transfer.bridge']);
  for (const m of controls) assert.deepEqual(Object.keys(m).sort(), ['event', 'streamSid']);
  assert.deepEqual(seen, { briefing: true, tracks: ['agent'], afterFailed: [false, 'failed:CANCELLED'] });
});

test('call: transfer.bridged ends the briefing and sets transferResult', async () => {
  const seen = [];
  const handler = async (call) => {
    seen.push(call.transferResult);
    call.transfer(STAFF, { warm: true });
    for await (const event of call) {
      if (event.type.startsWith('transfer.') || event.type === 'stop') seen.push([event.type, call.briefing, call.transferResult]);
    }
  };
  await withPhone(handler, async (phone) => {
    await phone.waitFor('transfer');
    phone.answerTransfer({ number: STAFF, warm: true });
    await sleep(50);
    await phone.bridged('timeout');
  });
  assert.deepEqual(seen, [
    null,
    ['transfer.answered', true, 'briefing'],
    ['transfer.bridged', false, 'bridged:timeout'],
    ['stop', false, 'bridged:timeout'],
  ]);
});

test('trace: the transfer result goes on the call span', () => {
  const span = { attributes: {}, events: [], setAttribute(k, v) { this.attributes[k] = v; }, addEvent(n, a) { this.events.push([n, a]); }, end() {} };
  const call = { callId: 'c1', streamId: 's1', transferResult: null };
  call._trace = new CallTrace(call, null);
  call._trace.span = span;
  Call.prototype._transferEvent.call(call, new StreamEvent('transfer.bridged', { transfer: { mode: 'warm', reason: 'request' } }));
  call._trace.finish();
  assert.deepEqual(span.attributes, { 'katcloud.transfer_result': 'bridged:request' });
  assert.deepEqual(span.events, [['transfer bridged', { 'katcloud.reason': 'request' }]]);
});

test('call: audio() leaves out the staff member', async () => {
  const heard = [];
  const handler = async (call) => {
    for await (const chunk of call.audio()) heard.push(chunk[0]);
  };
  await withPhone(handler, async (phone) => {
    await phone.sendAudio(Buffer.alloc(160, 3), { realtime: false });
    await phone.sendAudio(Buffer.alloc(160, 4), { realtime: false, track: 'agent' });
    await phone.sendAudio(Buffer.alloc(160, 5), { realtime: false });
    await sleep(200);
  });
  assert.deepEqual(heard, [3, 5]);
});

test('event track, bridge timeout range and failure notes', () => {
  assert.equal(new StreamEvent('media', { media: { payload: '' } }).track, 'inbound');
  assert.equal(new StreamEvent('media', { media: { track: 'agent' } }).track, 'agent');
  assert.equal(new StreamEvent('dtmf', { dtmf: { digit: '1' } }).track, null);
  assert.equal(_checkBridgeTimeout(1), 1);
  assert.equal(_checkBridgeTimeout(120), 120);
  for (const bad of [0, 121, 2.5, true, '30', null]) assert.throws(() => _checkBridgeTimeout(bad), RangeError);
  assert.throws(
    () => pipeline({ stt: null, llm: null, tts: null, instructions: 'x', transferTo: [STAFF], warmTransfer: true, bridgeTimeoutSec: 0 }),
    RangeError,
  );
  const note = (transfer) => _transferFailedNote(new StreamEvent('transfer.failed', { transfer }));
  assert.equal(note({ reason: 'NO_TARGET_ANSWERED' }), _TRANSFER_FAILED);
  assert.equal(note({ reason: 'AGENT_HANGUP', mode: 'warm' }), _WARM_AGENT_HANGUP);
  assert.equal(note({ reason: 'WARM_FAILED', mode: 'warm' }), _WARM_TRANSFER_FAILED);
});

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
        res.writeHead(200, { 'Content-Type': 'text/event-stream' });
        for (const delta of replies.shift()) res.write(`data: ${JSON.stringify({ choices: [{ delta }] })}\n\n`);
        res.end('data: [DONE]\n\n');
      } else {
        s.speech.push(body);
        res.writeHead(200).end(Buffer.alloc(960));
      }
    });
  });
  s.stt = createWebSocketServer({}, (ws) => {
    s.sttWs = ws;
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
  s.appended = () => s.sttMessages.filter((m) => m?.type === 'input_audio_buffer.append').length;
  s.close = async () => {
    for (const server of [s.http, s.stt]) {
      server.closeAllConnections?.();
      await new Promise((r) => server.close(r));
    }
  };
  return s;
}

async function pipelineCall(replies, drive, { autoMark = true, ...options } = {}) {
  const s = await services(replies);
  const events = [];
  const handler = pipeline({
    stt: openaiStt({ apiKey: 'k', url: s.sttTarget }),
    llm: openaiChat({ apiKey: 'k', baseUrl: s.httpUrl }),
    tts: openaiTts({ apiKey: 'k', baseUrl: s.httpUrl }),
    instructions: 'x',
    hangup: false,
    transferTo: [STAFF],
    onEvent: (call, event) => events.push(event),
    ...options,
  });
  try {
    const out = await withPhone(
      handler,
      async (phone) => {
        await phone.silence(0.04, { realtime: false });
        for (let i = 0; i < 100 && !s.sttWs; i++) await sleep(20);
        s.heard('상담원 연결해 주세요');
        return drive(phone, s);
      },
      { autoMark },
    );
    return { s, events, out };
  } finally {
    await s.close();
  }
}

test('pipeline: brief the staff member, then bridge', async () => {
  const args = JSON.stringify({ message: '담당자에게 연결해 드릴게요.', summary: SUMMARY });
  const { s, events, out } = await pipelineCall(
    [[toolCall('transfer_call', args)]],
    async (phone, s) => {
      const transfer = await phone.waitFor('transfer');
      const before = s.appended();
      phone.answerTransfer({ number: STAFF, warm: true, bridgeTimeoutSec: 40 });
      await phone.sendAudio(Buffer.alloc(320, 2), { realtime: false, track: 'agent' }); // "네, 말씀하세요"
      const bridge = await phone.waitFor('transfer.bridge');
      await sleep(100);
      const staffFrames = s.appended() - before;
      await phone.bridged(); // KAT reports the bridge, then ends the stream
      return { transfer, bridge, staffFrames, messages: [...phone.messages] };
    },
    { warmTransfer: true, bridgeTimeoutSec: 40 },
  );
  const spec = s.chat[0].tools[0].function;
  assert.equal(spec.name, 'transfer_call');
  assert.deepEqual(spec.parameters.required, ['message', 'summary']);
  assert.deepEqual(out.transfer.transfer, { targets: [{ number: STAFF }], onFail: 'resume', mode: 'warm', bridgeTimeoutSec: 40 });
  assert.deepEqual(Object.keys(out.bridge).sort(), ['event', 'streamSid']);
  // the caller hears the last words, the staff member the summary, then the bridge mark
  assert.deepEqual(s.speech.map((b) => b.input), ['담당자에게 연결해 드릴게요.', SUMMARY]);
  const marks = out.messages.filter((m) => m.event === 'mark').map((m) => m.mark.name);
  assert.deepEqual(marks, ['katcloud:transfer_call', 'katcloud:bridge']);
  const after = out.messages.slice(out.messages.indexOf(out.transfer) + 1).map((m) => m.event);
  assert.ok(after.includes('media'));
  assert.equal(out.staffFrames, 0); // the staff member's voice does not reach the model
  assert.ok(events.some((e) => e.type === 'briefing' && e.text === SUMMARY));
  assert.deepEqual(events.at(-1), { type: 'transfer.bridged', reason: 'request' });
  assert.equal(s.chat.length, 1);
});

test('pipeline: the staff member hangs up before the bridge', async () => {
  const args = JSON.stringify({ message: '연결해 드릴게요.', summary: '환불 문의입니다.' });
  const { s, out } = await pipelineCall(
    [[toolCall('transfer_call', args)], [{ content: '담당자가 받지 못했어요. 제가 도와드릴게요.' }]],
    async (phone, s) => {
      const mark = await phone.waitFor('mark');
      phone.ackMark(mark.mark.name);
      await phone.waitFor('transfer');
      phone.answerTransfer({ number: STAFF, warm: true });
      const bridgeMark = await phone.waitFor((m) => m.event === 'mark' && m.mark.name === 'katcloud:bridge');
      phone.sendEvent('transfer.failed', { reason: 'AGENT_HANGUP', mode: 'warm', resumed: true });
      for (let i = 0; i < 100 && s.chat.length < 2; i++) await sleep(20);
      phone.ackMark(bridgeMark.mark.name); // played after all: too late to bridge
      await sleep(200);
      return phone.events;
    },
    { autoMark: false, warmTransfer: true },
  );
  assert.deepEqual(s.chat[1].messages.at(-1), { role: 'user', content: _WARM_AGENT_HANGUP });
  assert.ok(!out.includes('transfer.bridge'));
});

test('pipeline: no summary is a direct transfer', async () => {
  const { out } = await pipelineCall(
    [[toolCall('transfer_call', JSON.stringify({ message: '연결해 드릴게요.' }))]],
    (phone) => phone.waitFor('transfer'),
    { warmTransfer: true },
  );
  assert.deepEqual(out.transfer, { targets: [{ number: STAFF }], onFail: 'resume' });
});

test('pipeline: warm transfer is off by default', async () => {
  const { s, out } = await pipelineCall(
    [[toolCall('transfer_call', JSON.stringify({ message: '연결해 드릴게요.', summary: '요약' }))]],
    async (phone) => {
      const transfer = await phone.waitFor('transfer');
      phone.answerTransfer({ number: STAFF, warm: true }); // even if KAT said warm, nothing is briefed
      await sleep(200);
      return { transfer, sent: phone.events };
    },
  );
  assert.deepEqual(s.chat[0].tools[0].function.parameters.required, ['message']);
  assert.deepEqual(out.transfer.transfer, { targets: [{ number: STAFF }], onFail: 'resume' });
  assert.ok(!out.sent.includes('transfer.bridge'));
  assert.equal(s.speech.length, 1);
});
