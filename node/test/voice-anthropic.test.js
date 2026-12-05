// anthropicChat(): Claude as the pipeline's text model, against a fake client. No network.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { anthropicChat } from '../voice.js';

function fakeClient(replies) {
  const seen = [];
  return {
    seen,
    messages: {
      stream(body, options) {
        seen.push({ body: JSON.parse(JSON.stringify(body)), options });
        const final = replies.shift();
        return {
          async *[Symbol.asyncIterator]() {
            for (const block of final.content) {
              if (block.type === 'text') yield { type: 'content_block_delta', delta: { type: 'text_delta', text: block.text } };
              else yield { type: 'content_block_delta', delta: { type: 'thinking_delta', thinking: '...' } };
            }
          },
          finalMessage: async () => final,
        };
      },
    },
  };
}

async function collect(stream) {
  const out = [];
  for await (const item of stream) out.push(item);
  return out;
}

const TOOLS = [{ name: 'check_order', description: 'Look up an order.', parameters: { type: 'object', properties: { id: { type: 'string' } } } }];

test('text, tool calls and the history Claude gets back', async () => {
  const thinking = { type: 'thinking', thinking: '', signature: 'sig' };
  const use = { type: 'tool_use', id: 'tu_1', name: 'check_order', input: { id: 'A1' } };
  const client = fakeClient([
    { stop_reason: 'tool_use', content: [thinking, { type: 'text', text: '확인해 보겠습니다.' }, use] },
    { stop_reason: 'end_turn', content: [{ type: 'text', text: '배송 완료입니다.' }] },
  ]);
  const llm = anthropicChat({ client });
  const history = [
    { role: 'system', content: '가게 상담원입니다.' },
    { role: 'assistant', content: '안녕하세요.' },
    { role: 'user', content: '주문 A1 어디쯤이에요?' },
  ];
  const controller = new AbortController();
  const first = await collect(llm.stream(history, TOOLS, controller.signal));
  assert.deepEqual(first, [
    ['text', '확인해 보겠습니다.'],
    ['tool_calls', [{ id: 'tu_1', name: 'check_order', arguments: '{"id":"A1"}' }]],
  ]);
  const sent = client.seen[0].body;
  assert.equal(sent.model, 'claude-haiku-5-5');
  assert.equal(sent.system, '가게 상담원입니다.');
  assert.deepEqual(sent.output_config, { effort: 'low' });
  assert.deepEqual(sent.tools, [{ name: 'check_order', description: 'Look up an order.', input_schema: TOOLS[0].parameters }]);
  assert.deepEqual(sent.messages.map((m) => m.role), ['user', 'assistant', 'user']);
  assert.equal(client.seen[0].options.signal, controller.signal);

  history.push({
    role: 'assistant',
    content: '확인해 보겠습니다.',
    tool_calls: [{ id: 'tu_1', type: 'function', function: { name: 'check_order', arguments: '{"id":"A1"}' } }],
  });
  history.push({ role: 'tool', tool_call_id: 'tu_1', content: '배송 완료' });
  assert.deepEqual(await collect(llm.stream(history, TOOLS)), [['text', '배송 완료입니다.']]);
  const turns = client.seen[1].body.messages;
  assert.deepEqual(turns[3], { role: 'assistant', content: [thinking, { type: 'text', text: '확인해 보겠습니다.' }, use] });
  assert.deepEqual(turns[4], { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'tu_1', content: '배송 완료' }] });
});

test('a turn rebuilt without the original, refusals and cut-off answers', async () => {
  const client = fakeClient([
    { stop_reason: 'end_turn', content: [{ type: 'text', text: '네.' }] },
    { stop_reason: 'refusal', content: [] },
    { stop_reason: 'max_tokens', content: [{ type: 'tool_use', id: 'tu_9', name: 'check_order', input: {} }] },
  ]);
  const llm = anthropicChat({ client, model: 'claude-haiku-5-5', effort: null, maxTokens: 500, options: { temperature: 0 } });
  const history = [
    { role: 'user', content: '주문 확인' },
    { role: 'assistant', content: null, tool_calls: [{ id: 'old', type: 'function', function: { name: 'check_order', arguments: 'not json' } }] },
    { role: 'tool', tool_call_id: 'old', content: '' },
    { role: 'user', content: '여보세요?' },
  ];
  assert.deepEqual(await collect(llm.stream(history, [])), [['text', '네.']]);
  const sent = client.seen[0].body;
  assert.deepEqual([sent.model, sent.max_tokens, sent.temperature], ['claude-haiku-5-5', 500, 0]);
  assert.ok(!('output_config' in sent) && !('tools' in sent) && !('system' in sent));
  assert.deepEqual(sent.messages, [
    { role: 'user', content: [{ type: 'text', text: '주문 확인' }] },
    { role: 'assistant', content: [{ type: 'tool_use', id: 'old', name: 'check_order', input: {} }] },
    { role: 'user', content: [{ type: 'tool_result', tool_use_id: 'old', content: 'ok' }, { type: 'text', text: '여보세요?' }] },
  ]);
  await assert.rejects(collect(llm.stream(history, [])), /declined/);
  assert.deepEqual(await collect(llm.stream(history, TOOLS)), []);
});
