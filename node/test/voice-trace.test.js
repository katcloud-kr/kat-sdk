// Logs (and OpenTelemetry spans, when installed) of a pipeline call, with fake parts. Loopback only.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { MediaStreamServer, WebSocketClosed, connectWebSocket, pipeline } from '../voice.js';

let otel = null;
let exporter = null;
try {
  otel = await import('@opentelemetry/api');
  const base = await import('@opentelemetry/sdk-trace-base');
  const { AsyncLocalStorageContextManager } = await import('@opentelemetry/context-async-hooks');
  exporter = new base.InMemorySpanExporter();
  const provider = new base.BasicTracerProvider({ spanProcessors: [new base.SimpleSpanProcessor(exporter)] });
  otel.trace.setGlobalTracerProvider(provider);
  otel.context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable());
} catch {
  otel = null; // the logs are still checked
}

const START = {
  event: 'start',
  streamSid: 'MZ1',
  start: { streamId: 'MZ1', callId: 'call-1', mediaFormat: { encoding: 'audio/x-mulaw' }, direction: 'inbound', from: '010', to: '070' },
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const recvJson = async (ws) => JSON.parse(await Promise.race([ws.recv(), sleep(3000).then(() => Promise.reject(new Error('timeout')))]));

/** Speech-to-text whose transcripts the test pushes. */
function fakeStt() {
  const queue = [];
  let wake = null;
  return {
    heard(text) {
      queue.push(['transcript', text]);
      wake?.();
    },
    async connect() {
      return {
        send() {},
        close() {
          queue.push(null);
          wake?.();
        },
        async *events() {
          while (true) {
            while (!queue.length) await new Promise((r) => (wake = r));
            const item = queue.shift();
            if (!item) return;
            yield item;
          }
        },
      };
    },
  };
}

const call = (name, args, id) => ['tool_calls', [{ id, name, arguments: JSON.stringify(args) }]];
const REPLIES = [
  [call('check_order', { order_id: 'A1' }, 'tc1')],
  [call('failing_tool', { code: 'X' }, 'tc3')],
  [['text', '주문하신 상품은 배송 완료입니다.']],
  [call('hang_up', { message: '감사합니다. 안녕히 계세요.' }, 'tc2')],
];

test('logs and spans of a call', async () => {
  exporter?.reset();
  const lines = [];
  const logger = { debug: (m) => lines.push(`debug ${m}`), info: (m) => lines.push(`info ${m}`), warn: (m) => lines.push(`warn ${m}`) };
  const stt = fakeStt();
  const handler = pipeline({
    stt,
    llm: { async *stream() { yield* REPLIES.shift(); } },
    tts: { async *stream() { yield Buffer.alloc(160, 0xff); } },
    instructions: 'Be brief.',
    greeting: '안녕하세요.',
    tools: [
      { name: 'check_order', handler: () => '배송 완료' },
      { name: 'failing_tool', handler: () => { throw new Error('no such code'); } },
    ],
  });
  const server = await new MediaStreamServer(handler, { host: '127.0.0.1', port: 0, logger }).start();
  const ws = await connectWebSocket(`ws://127.0.0.1:${server.port}/`);
  ws.send(JSON.stringify(START));
  await recvJson(ws); // greeting
  stt.heard('주문 A1 어디쯤이에요?');
  await recvJson(ws);
  stt.heard('끊어 주세요');
  await recvJson(ws);
  const mark = await recvJson(ws);
  ws.send(JSON.stringify({ event: 'mark', streamSid: 'MZ1', mark: mark.mark }));
  await assert.rejects(ws.recv(), WebSocketClosed);
  await server.close();
  for (let i = 0; i < 50 && !lines.some((l) => l.includes('ended after')); i++) await sleep(20);

  const text = lines.join('\n');
  for (const expected of [
    'info call call-1: started (inbound, PCMU)',
    'info call call-1: tool tool=check_order',
    'warn call call-1: tool failed tool=failing_tool',
    'info call call-1: first audio ms=',
    'info call call-1: hang_up requested',
    'info call call-1: hanging up',
    'info call call-1: ended after',
    'debug call call-1: heard "주문 A1 어디쯤이에요?"',
  ]) {
    assert.ok(text.includes(expected), `missing: ${expected}\n${text}`);
  }
  if (!otel) return;

  const spans = exporter.getFinishedSpans();
  const named = (n) => spans.filter((s) => s.name === n);
  const [callSpan] = named('katcloud.call');
  assert.equal(callSpan.attributes['katcloud.direction'], 'inbound');
  assert.ok(!Object.keys(callSpan.attributes).some((k) => k.includes('from') || k.includes('to_')));
  const tools = Object.fromEntries(named('katcloud.tool').map((s) => [s.attributes['katcloud.tool'], s]));
  assert.deepEqual(Object.keys(tools).sort(), ['check_order', 'failing_tool']);
  assert.equal(tools.failing_tool.status.code, otel.SpanStatusCode.ERROR);
  const turns = named('katcloud.turn');
  assert.equal(turns.length, 2);
  assert.equal(turns[0].attributes['katcloud.model_requests'], 3);
  assert.ok('katcloud.first_audio_ms' in turns[0].attributes);
  const parentOf = (s) => s.parentSpanContext?.spanId ?? s.parentSpanId;
  const turnIds = turns.map((t) => t.spanContext().spanId);
  for (const s of Object.values(tools)) assert.ok(turnIds.includes(parentOf(s)));
  for (const t of turns) assert.equal(parentOf(t), callSpan.spanContext().spanId);
  assert.deepEqual(callSpan.events.map((e) => e.name).slice(-2), ['hang_up requested', 'hanging up']);
});
