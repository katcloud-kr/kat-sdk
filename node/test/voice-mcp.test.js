// mcpTools(): tools from an MCP server, against a fake server. Loopback only.
import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import { McpError, mcpTools } from '../voice.js';

async function fakeServer() {
  const seen = [];
  const server = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', () => {
      const msg = JSON.parse(raw);
      seen.push({ msg, headers: req.headers });
      const reply = (result, sse = false) => {
        const body = JSON.stringify({ jsonrpc: '2.0', id: msg.id, result });
        if (sse) res.writeHead(200, { 'Content-Type': 'text/event-stream' }).end(`event: message\ndata: ${body}\n\n`);
        else res.writeHead(200, { 'Content-Type': 'application/json', 'Mcp-Session-Id': 'sess-1' }).end(body);
      };
      if (msg.method === 'initialize') reply({ protocolVersion: '2025-03-26', capabilities: {} });
      else if (msg.method === 'notifications/initialized') res.writeHead(202).end();
      else if (msg.method === 'tools/list' && !msg.params.cursor) {
        const inputSchema = { $schema: 'x', type: 'object', properties: { id: { type: 'string' } }, required: ['id'] };
        reply({ tools: [{ name: 'find', description: 'Find it.', inputSchema }, { name: 'skip' }], nextCursor: 'p2' }, true);
      } else if (msg.method === 'tools/list') reply({ tools: [{ name: 'fail' }, { name: 'data' }] });
      else if (msg.params.name === 'find') reply({ content: [{ type: 'text', text: 'found ' + msg.params.arguments.id }] }, true);
      else if (msg.params.name === 'data') reply({ content: [], structuredContent: { n: 1 } });
      else if (msg.params.name === 'fail') reply({ content: [{ type: 'text', text: 'no such thing' }], isError: true });
      else res.writeHead(200).end(JSON.stringify({ jsonrpc: '2.0', id: msg.id, error: { message: 'bad' } }));
    });
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  return { server, seen, url: `http://127.0.0.1:${server.address().port}/mcp` };
}

test('mcpTools', async () => {
  const { server, seen, url } = await fakeServer();
  try {
    const tools = await mcpTools(url, { headers: { Authorization: 'Bearer t' }, only: ['find', 'fail', 'data'] });
    assert.deepEqual(tools.map((t) => t.name), ['find', 'fail', 'data']);
    assert.equal(tools[0].description, 'Find it.');
    assert.deepEqual(tools[0].parameters, { type: 'object', properties: { id: { type: 'string' } }, required: ['id'] });
    assert.deepEqual(tools[1].parameters, { type: 'object', properties: {} });
    assert.equal(await tools[0].handler({ id: 'A1' }), 'found A1');
    assert.equal(await tools[2].handler(), '{"n":1}');
    await assert.rejects(tools[1].handler({}), (e) => e instanceof McpError && e.message === 'no such thing');
    assert.deepEqual(seen.map((s) => s.msg.method), ['initialize', 'notifications/initialized', 'tools/list', 'tools/list', 'tools/call', 'tools/call', 'tools/call']);
    assert.equal(seen[0].headers.authorization, 'Bearer t');
    assert.equal(seen[0].headers['mcp-session-id'], undefined);
    assert.equal(seen[2].headers['mcp-session-id'], 'sess-1');
    assert.deepEqual(seen[3].msg.params, { cursor: 'p2' });
    assert.deepEqual(seen[4].msg.params, { name: 'find', arguments: { id: 'A1' } });
  } finally {
    await new Promise((r) => server.close(r));
  }
});
