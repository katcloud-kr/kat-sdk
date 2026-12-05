// Claude as the text model of pipeline(). Import it from '@katcloud/sdk/voice'.
// This is the one part that needs another package: npm install @anthropic-ai/sdk

const KEPT_TURNS = 200;
const CALL_STARTED = '(The call has just connected.)';

/** Turn the pipeline's history (OpenAI chat shape) into `system` and `messages` for Claude. */
export function _toAnthropic(messages, kept) {
  const system = [];
  const out = [];
  const add = (role, blocks) => {
    const last = out[out.length - 1];
    if (last?.role === role) last.content.push(...blocks); // Claude wants the roles to alternate
    else out.push({ role, content: [...blocks] });
  };
  for (const message of messages) {
    const { role, content } = message;
    if (role === 'system') {
      if (content) system.push(String(content));
    } else if (role === 'tool') {
      add('user', [{ type: 'tool_result', tool_use_id: message.tool_call_id, content: String(content || 'ok') }]);
    } else if (role === 'assistant') {
      const calls = message.tool_calls ?? [];
      const original = calls.length ? kept.get(calls[0].id) : undefined;
      if (original) {
        add('assistant', original); // as Claude wrote it, reasoning blocks included
        continue;
      }
      const blocks = content ? [{ type: 'text', text: content }] : [];
      for (const tc of calls) {
        let input = {};
        try {
          input = JSON.parse(tc.function.arguments || '{}');
        } catch {}
        blocks.push({ type: 'tool_use', id: tc.id, name: tc.function.name, input });
      }
      if (blocks.length) add('assistant', blocks);
    } else if (content) {
      add('user', [{ type: 'text', text: String(content) }]);
    }
  }
  if (out[0]?.role !== 'user') out.unshift({ role: 'user', content: [{ type: 'text', text: CALL_STARTED }] }); // a greeting came first
  return { system: system.join('\n\n'), messages: out };
}

/**
 * Claude as the text model, through the official `@anthropic-ai/sdk` package (install it next to this one).
 * The default model is claude-haiku-5-5: on calls it answers in about 4-6 s where Opus 5.5 took about 11 s;
 * pass `model: 'claude-opus-5-5'` for Opus.
 * Without `apiKey` the package reads ANTHROPIC_API_KEY. `effort` ('low' by default, which answers soonest)
 * sets how much the model thinks before it speaks; pass null for a model that has no such setting.
 * `options` is merged into the request, and `client` lets you pass your own Anthropic client.
 * @param {{ apiKey?: string, model?: string, maxTokens?: number, effort?: string | null, options?: object, client?: any }} [opts]
 */
export function anthropicChat(opts = {}) {
  const { apiKey, model = 'claude-haiku-5-5', maxTokens = 4096, effort = 'low', options } = opts;
  const kept = new Map(); // tool-call id -> that turn exactly as Claude wrote it
  let client = opts.client;
  const connect = async () => {
    if (!client) {
      let Anthropic;
      try {
        ({ default: Anthropic } = await import('@anthropic-ai/sdk'));
      } catch {
        throw new Error('anthropicChat needs the @anthropic-ai/sdk package: npm install @anthropic-ai/sdk');
      }
      client = apiKey ? new Anthropic({ apiKey }) : new Anthropic();
    }
    return client;
  };
  return {
    async *stream(messages, tools, signal) {
      const body = { model, max_tokens: maxTokens, ..._toAnthropic(messages, kept) };
      if (!body.system) delete body.system;
      if (effort) body.output_config = { effort };
      if (tools.length) {
        // Tool inputs in a phone call are a few words, so they are left for the API to check
        // before it sends them (no eager input streaming).
        body.tools = tools.map((t) => ({
          name: t.name,
          description: t.description ?? '',
          input_schema: t.parameters ?? { type: 'object', properties: {} },
        }));
      }
      Object.assign(body, options);
      const events = (await connect()).messages.stream(body, signal ? { signal } : undefined);
      for await (const event of events) {
        if (event.type === 'content_block_delta' && event.delta.type === 'text_delta' && event.delta.text) {
          yield ['text', event.delta.text];
        }
      }
      const final = await events.finalMessage();
      if (final.stop_reason === 'refusal') throw new Error('anthropicChat: the model declined to answer');
      if (final.stop_reason === 'max_tokens') return; // a tool call may be cut off: never run it
      const calls = final.content.filter((block) => block.type === 'tool_use');
      if (!calls.length) return;
      for (const block of calls) kept.set(block.id, [...final.content]);
      while (kept.size > KEPT_TURNS) kept.delete(kept.keys().next().value);
      yield ['tool_calls', calls.map((b) => ({ id: b.id, name: b.name, arguments: JSON.stringify(b.input ?? {}) }))];
    },
  };
}
