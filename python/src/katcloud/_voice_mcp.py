"""Tools from an MCP server (HTTP), for the ``tools=`` argument of the voice handlers.

Imported by :mod:`katcloud.voice`; use the names from there.
"""

import asyncio
import json
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Iterable, List, Optional

PROTOCOL_VERSION = "2025-03-26"


class McpError(Exception):
    """The MCP server refused a request or returned an error."""


class _McpClient:
    def __init__(self, url: str, headers: Optional[Dict[str, str]], timeout: float) -> None:
        self.url = url
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.session_id: Optional[str] = None
        self.next_id = 0

    def post(self, method: str, params: Optional[Dict[str, Any]] = None, notification: bool = False) -> Dict[str, Any]:
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notification:
            self.next_id += 1
            message["id"] = self.next_id
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "katcloud-sdk",
        }
        headers.update(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(self.url, data=json.dumps(message).encode("utf-8"), method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                self.session_id = response.headers.get("Mcp-Session-Id") or self.session_id
                text = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            raise McpError("HTTP %d: %s" % (error.code, error.read().decode("utf-8", "replace")[:300])) from None
        if notification:
            return {}
        reply: Optional[Dict[str, Any]] = None
        if text.lstrip().startswith("{"):
            reply = json.loads(text)
        else:  # a server-sent event stream: the answer is the message with our id
            for line in text.splitlines():
                if line.startswith("data:"):
                    try:
                        candidate = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(candidate, dict) and candidate.get("id") == message["id"]:
                        reply = candidate
        if reply is None:
            raise McpError("no answer to %s" % method)
        if reply.get("error"):
            raise McpError(str((reply["error"] or {}).get("message") or reply["error"]))
        return reply.get("result") or {}


def _caller(client: _McpClient, name: str) -> Callable[..., Any]:
    async def handler(**arguments: Any) -> str:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, client.post, "tools/call", {"name": name, "arguments": arguments})
        parts = [c.get("text") or "" for c in result.get("content") or [] if c.get("type") == "text"]
        text = "\n".join(p for p in parts if p)
        if not text and result.get("structuredContent") is not None:
            text = json.dumps(result["structuredContent"], ensure_ascii=False)
        if result.get("isError"):
            raise McpError(text or "tool failed")
        return text or "ok"

    return handler


async def mcp_tools(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    only: Optional[Iterable[str]] = None,
    timeout: float = 30.0,
) -> List[Dict[str, Any]]:
    """Fetch the tools of an MCP server (streamable HTTP) for use as ``tools=``.

    Call it once when your program starts::

        tools = await mcp_tools("https://example.com/mcp", headers={"Authorization": "Bearer ..."})
        handler = openai_realtime(api_key=..., instructions=..., tools=tools + [my_function])

    ``only`` keeps just the named tools. A voice model works best with a
    handful of tools, so pick the ones the call needs.
    """
    client = _McpClient(url, headers, timeout)
    loop = asyncio.get_running_loop()
    init = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "katcloud-sdk", "version": "1"}}
    await loop.run_in_executor(None, client.post, "initialize", init)
    try:
        await loop.run_in_executor(None, client.post, "notifications/initialized", None, True)
    except McpError:
        pass  # servers without sessions may refuse it
    wanted = set(only) if only is not None else None
    tools: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    while True:
        result = await loop.run_in_executor(None, client.post, "tools/list", {"cursor": cursor} if cursor else {})
        for item in result.get("tools") or []:
            if wanted is not None and item.get("name") not in wanted:
                continue
            tools.append(
                {
                    "name": item["name"],
                    "description": item.get("description") or "",
                    "parameters": {k: v for k, v in (item.get("inputSchema") or {}).items() if k != "$schema"}
                    or {"type": "object", "properties": {}},
                    "handler": _caller(client, item["name"]),
                }
            )
        cursor = result.get("nextCursor")
        if not cursor:
            return tools
