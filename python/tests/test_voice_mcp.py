"""mcp_tools(): tools from an MCP server, against a fake server. Loopback only."""
import asyncio
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud.voice import McpError, mcp_tools  # noqa: E402

SEEN = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, msg, result, sse=False):
        body = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        self.send_response(200)
        if sse:
            body = "event: message\ndata: %s\n\n" % body
            self.send_header("Content-Type", "text/event-stream")
        else:
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "sess-1")
        data = body.encode("utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((msg, dict(self.headers)))
        method, params = msg["method"], msg.get("params") or {}
        if method == "initialize":
            self.reply(msg, {"protocolVersion": "2025-03-26", "capabilities": {}})
        elif method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif method == "tools/list" and not params.get("cursor"):
            schema = {"$schema": "x", "type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
            tools = [{"name": "find", "description": "Find it.", "inputSchema": schema}, {"name": "skip"}]
            self.reply(msg, {"tools": tools, "nextCursor": "p2"}, sse=True)
        elif method == "tools/list":
            self.reply(msg, {"tools": [{"name": "fail"}, {"name": "data"}]})
        elif params["name"] == "find":
            self.reply(msg, {"content": [{"type": "text", "text": "found " + params["arguments"]["id"]}]}, sse=True)
        elif params["name"] == "data":
            self.reply(msg, {"content": [], "structuredContent": {"n": 1}})
        else:
            self.reply(msg, {"content": [{"type": "text", "text": "no such thing"}], "isError": True})


class McpTests(unittest.TestCase):
    def test_mcp_tools(self):
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/mcp" % server.server_address[1]

        async def go():
            tools = await mcp_tools(url, headers={"Authorization": "Bearer t"}, only=["find", "fail", "data"])
            found = await tools[0]["handler"](id="A1")
            data = await tools[2]["handler"]()
            with self.assertRaises(McpError) as failed:
                await tools[1]["handler"]()
            return tools, found, data, str(failed.exception)

        try:
            tools, found, data, failure = asyncio.run(go())
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual([t["name"] for t in tools], ["find", "fail", "data"])
        self.assertEqual(tools[0]["description"], "Find it.")
        self.assertEqual(tools[0]["parameters"], {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]})
        self.assertEqual(tools[1]["parameters"], {"type": "object", "properties": {}})
        self.assertEqual((found, data, failure), ("found A1", '{"n": 1}', "no such thing"))
        methods = [m["method"] for m, _ in SEEN]
        self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/list", "tools/list"] + ["tools/call"] * 3)
        self.assertEqual(SEEN[0][1]["Authorization"], "Bearer t")
        self.assertNotIn("Mcp-Session-Id", SEEN[0][1])
        self.assertEqual(SEEN[2][1]["Mcp-Session-Id"], "sess-1")
        self.assertEqual(SEEN[3][0]["params"], {"cursor": "p2"})
        self.assertEqual(SEEN[4][0]["params"], {"name": "find", "arguments": {"id": "A1"}})


if __name__ == "__main__":
    unittest.main()
