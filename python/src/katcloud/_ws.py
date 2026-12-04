"""Minimal RFC 6455 WebSocket (server and client) on asyncio streams. Standard library only.

Internal helper for :mod:`katcloud.voice`. Text and binary messages, ping/pong, close,
fragmented messages. No extensions (no compression).
"""

import asyncio
import base64
import hashlib
import os
import struct
from typing import Any, Dict, Optional, Tuple, Union
from urllib.parse import urlsplit

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 4 * 1024 * 1024
MAX_HEADER = 32 * 1024


class WebSocketClosed(Exception):
    """The peer closed the connection (``code`` is the close code, 1006 if it just dropped)."""

    def __init__(self, code: int = 1006) -> None:
        super().__init__("websocket closed (%d)" % code)
        self.code = code


class HandshakeError(Exception):
    pass


def _accept_value(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + _GUID).encode("ascii")).digest()).decode("ascii")


def _xor(data: bytes, key: bytes) -> bytes:
    n = len(data)
    if not n:
        return data
    pad = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(pad, "big")).to_bytes(n, "big")


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, mask: bool) -> None:
        self._reader = reader
        self._writer = writer
        self._mask = mask  # clients mask what they send; servers do not
        self._lock = asyncio.Lock()
        self.closed = False
        self.close_code: Optional[int] = None

    async def _write(self, opcode: int, payload: bytes) -> None:
        head = bytearray([0x80 | opcode])
        n = len(payload)
        m = 0x80 if self._mask else 0
        if n < 126:
            head.append(m | n)
        elif n < 65536:
            head.append(m | 126)
            head += struct.pack("!H", n)
        else:
            head.append(m | 127)
            head += struct.pack("!Q", n)
        if self._mask:
            key = os.urandom(4)
            head += key
            payload = _xor(payload, key)
        async with self._lock:
            self._writer.write(bytes(head) + payload)
            await self._writer.drain()

    async def send(self, message: Union[str, bytes]) -> None:
        if self.closed:
            raise WebSocketClosed(self.close_code or 1006)
        try:
            if isinstance(message, str):
                await self._write(0x1, message.encode("utf-8"))
            else:
                await self._write(0x2, bytes(message))
        except (ConnectionError, OSError):
            self._mark_closed(1006)
            raise WebSocketClosed(1006)

    def _mark_closed(self, code: int) -> None:
        if not self.closed:
            self.closed = True
            self.close_code = code
        try:
            self._writer.close()
        except Exception:
            pass

    async def recv(self) -> Union[str, bytes]:
        """Next text (str) or binary (bytes) message. Raises :class:`WebSocketClosed` at the end."""
        parts = []
        size = 0
        first_opcode = 0
        while True:
            if self.closed:
                raise WebSocketClosed(self.close_code or 1006)
            try:
                b0, b1 = await self._reader.readexactly(2)
                n = b1 & 0x7F
                if n == 126:
                    (n,) = struct.unpack("!H", await self._reader.readexactly(2))
                elif n == 127:
                    (n,) = struct.unpack("!Q", await self._reader.readexactly(8))
                if n > MAX_MESSAGE:
                    await self.close(1009)
                    raise WebSocketClosed(1009)
                key = await self._reader.readexactly(4) if b1 & 0x80 else b""
                payload = await self._reader.readexactly(n) if n else b""
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self._mark_closed(1006)
                raise WebSocketClosed(1006)
            if key:
                payload = _xor(payload, key)
            opcode = b0 & 0x0F
            if opcode == 0x8:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
                try:
                    await self._write(0x8, payload[:2])
                except Exception:
                    pass
                self._mark_closed(code)
                raise WebSocketClosed(code)
            if opcode == 0x9:
                try:
                    await self._write(0xA, payload)
                except (ConnectionError, OSError):
                    pass
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                first_opcode = opcode
                parts = [payload]
                size = len(payload)
            elif opcode == 0x0:
                parts.append(payload)
                size += len(payload)
                if size > MAX_MESSAGE:
                    await self.close(1009)
                    raise WebSocketClosed(1009)
            else:
                continue
            if b0 & 0x80:
                data = b"".join(parts)
                if first_opcode == 0x1:
                    return data.decode("utf-8", "replace")
                return data

    async def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        try:
            await self._write(0x8, struct.pack("!H", code))
        except Exception:
            pass
        self._mark_closed(code)


async def _read_head(reader: asyncio.StreamReader) -> Tuple[str, Dict[str, str]]:
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError):
        raise HandshakeError("no HTTP header")
    if len(raw) > MAX_HEADER:
        raise HandshakeError("header too large")
    lines = raw.decode("latin-1").split("\r\n")
    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return lines[0], headers


async def read_request(reader: asyncio.StreamReader) -> Tuple[str, Dict[str, str]]:
    """Server side: read the upgrade request. Returns (path with query, lower-cased headers)."""
    first, headers = await _read_head(reader)
    parts = first.split(" ")
    if len(parts) < 2 or parts[0] != "GET":
        raise HandshakeError("not a GET request")
    if headers.get("upgrade", "").lower() != "websocket" or not headers.get("sec-websocket-key"):
        raise HandshakeError("not a websocket upgrade")
    return parts[1], headers


async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, headers: Dict[str, str]) -> WebSocket:
    writer.write(
        (
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Accept: %s\r\n\r\n" % _accept_value(headers["sec-websocket-key"])
        ).encode("ascii")
    )
    await writer.drain()
    return WebSocket(reader, writer, mask=False)


async def reject(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    body = reason.encode("utf-8")
    try:
        writer.write(
            (
                "HTTP/1.1 %d %s\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: %d\r\n"
                "Connection: close\r\n\r\n" % (status, reason, len(body))
            ).encode("latin-1", "replace")
            + body
        )
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


async def connect(
    url: str, headers: Optional[Dict[str, str]] = None, ssl: Any = None, timeout: float = 10.0
) -> WebSocket:
    """Client side: open ``ws://`` or ``wss://``. ``ssl`` is an optional ``ssl.SSLContext``."""
    u = urlsplit(url)
    if u.scheme not in ("ws", "wss"):
        raise ValueError("url must start with ws:// or wss://")
    secure = u.scheme == "wss"
    host = u.hostname or ""
    port = u.port or (443 if secure else 80)
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    kwargs: Dict[str, Any] = {}
    if secure:
        kwargs["ssl"] = ssl if ssl is not None else True
        kwargs["server_hostname"] = host
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, **kwargs), timeout)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    default_port = 443 if secure else 80
    lines = [
        "GET %s HTTP/1.1" % path,
        "Host: %s" % (host if port == default_port else "%s:%d" % (host, port)),
        "Upgrade: websocket",
        "Connection: Upgrade",
        "Sec-WebSocket-Key: %s" % key,
        "Sec-WebSocket-Version: 13",
    ]
    for k, v in (headers or {}).items():
        if "\r" in k or "\n" in k or "\r" in str(v) or "\n" in str(v):
            raise ValueError("header must not contain a line break")
        lines.append("%s: %s" % (k, v))
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
    await writer.drain()
    try:
        first, resp = await asyncio.wait_for(_read_head(reader), timeout)
    except Exception:
        writer.close()
        raise
    status = first.split(" ")[1] if len(first.split(" ")) > 1 else ""
    if status != "101" or resp.get("sec-websocket-accept") != _accept_value(key):
        writer.close()
        raise HandshakeError("websocket handshake failed: %s" % first)
    return WebSocket(reader, writer, mask=True)
