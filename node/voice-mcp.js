// Tools from an MCP server (HTTP), for the `tools` option of the voice handlers.
// Import these from '@katcloud/sdk/voice'.

const PROTOCOL_VERSION = '2025-03-26';

/** The MCP server refused a request or returned an error. */
export class McpError extends Error {
  constructor(message) {
    super(message);
    this.name = 'McpError';
  }
}

function client(url, headers, timeoutMs) {
  let sessionId = null;
  let nextId = 0;
  return async function post(method, params, notification = false) {
    const message = { jsonrpc: '2.0', method };
    if (params !== undefined) message.params = params;
    if (!notification) message.id = ++nextId;
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json, text/event-stream',
        'User-Agent': 'katcloud-sdk',
        ...headers,
        ...(sessionId ? { 'Mcp-Session-Id': sessionId } : {}),
      },
      body: JSON.stringify(message),
      signal: AbortSignal.timeout(timeoutMs),
    });
    const text = await res.text();
    if (!res.ok) throw new McpError(`HTTP ${res.status}: ${text.slice(0, 300)}`);
    sessionId = res.headers.get('mcp-session-id') || sessionId;
    if (notification) return {};
    let reply = null;
    if (text.trimStart().startsWith('{')) reply = JSON.parse(text);
    else {
      // a server-sent event stream: the answer is the message with our id
      for (const line of text.split('\n')) {
        if (!line.startsWith('data:')) continue;
        try {
          const candidate = JSON.parse(line.slice(5).trim());
          if (candidate?.id === message.id) reply = candidate;
        } catch {}
      }
    }
    if (!reply) throw new McpError(`no answer to ${method}`);
    if (reply.error) throw new McpError(String(reply.error.message ?? JSON.stringify(reply.error)));
    return reply.result ?? {};
  };
}

/**
 * Fetch the tools of an MCP server (streamable HTTP) for use as `tools`. Call it once when your program
 * starts. `only` keeps just the named tools: a voice model works best with a handful of tools.
 * @param {string} url
 * @param {{ headers?: Record<string, string>, only?: string[], timeoutMs?: number }} [opts]
 * @returns {Promise<Array<{ name: string, description: string, parameters: object, handler: (args: object) => Promise<string> }>>}
 */
export async function mcpTools(url, opts = {}) {
  const post = client(url, opts.headers, opts.timeoutMs ?? 30000);
  await post('initialize', {
    protocolVersion: PROTOCOL_VERSION,
    capabilities: {},
    clientInfo: { name: 'katcloud-sdk', version: '1' },
  });
  await post('notifications/initialized', undefined, true).catch(() => {}); // servers without sessions may refuse it
  const wanted = opts.only ? new Set(opts.only) : null;
  const tools = [];
  let cursor;
  do {
    const result = await post('tools/list', cursor ? { cursor } : {});
    for (const item of result.tools ?? []) {
      if (wanted && !wanted.has(item.name)) continue;
      const { $schema, ...parameters } = item.inputSchema ?? { type: 'object', properties: {} };
      tools.push({
        name: item.name,
        description: item.description ?? '',
        parameters,
        handler: async (args) => {
          const out = await post('tools/call', { name: item.name, arguments: args ?? {} });
          let text = (out.content ?? [])
            .filter((c) => c.type === 'text' && c.text)
            .map((c) => c.text)
            .join('\n');
          if (!text && out.structuredContent !== undefined) text = JSON.stringify(out.structuredContent);
          if (out.isError) throw new McpError(text || 'tool failed');
          return text || 'ok';
        },
      });
    }
    cursor = result.nextCursor;
  } while (cursor);
  return tools;
}
