"""A stand-in for KAT Cloud's side of a media stream, for tests.

Imported by :mod:`katcloud.voice`; use the name from there.
"""

import asyncio
import base64
import json
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Union

from . import _ws
from .webhook import compute_signature

FRAME_BYTES = 160  # 20 ms of G.711 at 8 kHz


def _wav_to_g711(data: bytes, codec: str) -> bytes:
    """The audio of a WAV file as G.711 at 8 kHz in ``codec``. Bytes without a WAV header are returned as they are."""
    from .voice import alaw_to_pcm16, pcm16_to_alaw, pcm16_to_ulaw, resample_pcm16, ulaw_to_pcm16

    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    fmt: Optional[bytes] = None
    samples = b""
    at = 12
    while at + 8 <= len(data):
        kind = data[at : at + 4]
        size = int.from_bytes(data[at + 4 : at + 8], "little")
        body = data[at + 8 : at + 8 + size]
        if kind == b"fmt ":
            fmt = body
        elif kind == b"data":
            samples = body
        at += 8 + size + (size & 1)
    if fmt is None or len(fmt) < 16:
        raise ValueError("WAV file without a format chunk")
    tag = int.from_bytes(fmt[0:2], "little")
    channels = int.from_bytes(fmt[2:4], "little")
    rate = int.from_bytes(fmt[4:8], "little")
    bits = int.from_bytes(fmt[14:16], "little")
    if tag == 0xFFFE and len(fmt) >= 26:  # WAVE_FORMAT_EXTENSIBLE: the real format is in the sub-format
        tag = int.from_bytes(fmt[24:26], "little")
    if channels != 1:
        raise ValueError("WAV file must be mono, not %d channels" % channels)
    if tag in (6, 7) and rate == 8000:  # already G.711
        same = (tag == 7) == (codec == "PCMU")
        if same:
            return samples
        pcm = alaw_to_pcm16(samples) if tag == 6 else ulaw_to_pcm16(samples)
    elif tag == 1 and bits == 16:
        pcm = resample_pcm16(samples, rate, 8000)
    else:
        raise ValueError("WAV file must be 16-bit PCM or 8 kHz G.711 (format %d, %d bits, %d Hz)" % (tag, bits, rate))
    return pcm16_to_alaw(pcm) if codec == "PCMA" else pcm16_to_ulaw(pcm)


class FakePhone:
    """Plays KAT Cloud's part of a call against your :class:`MediaStreamServer`, over loopback.

    For tests: no public address, tunnel or phone needed. It connects like KAT
    does (``connected``, ``start``), sends the caller's audio in 20 ms frames,
    presses keys, answers ``mark`` messages as if the audio before them had
    played, keeps everything the handler sends, and hangs up::

        async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
            async with FakePhone(server) as phone:
                await phone.send_audio(open("hello.ulaw", "rb").read())
                reply = await phone.wait_for("media")
                await phone.press("1")
            # leaving the block hangs up (``stop``)

    ``target`` is the server or a ``ws://`` address. ``codec`` is ``"PCMU"``
    or ``"PCMA"``; ``direction``, ``from_number``, ``to_number`` and
    ``custom_parameters`` fill the ``start`` message. ``secret`` signs the
    connection like KAT Cloud does (for servers started with ``secret=``).
    ``auto_mark=False`` leaves marks unanswered; answer them with
    :meth:`ack_mark`.
    """

    def __init__(
        self,
        target: Any,
        *,
        codec: str = "PCMU",
        direction: str = "inbound",
        from_number: str = "01000000000",
        to_number: str = "07000000000",
        custom_parameters: Optional[Dict[str, Any]] = None,
        secret: Optional[str] = None,
        auto_mark: bool = True,
        path: str = "/",
    ) -> None:
        if isinstance(target, str):
            self.url = target
        else:
            host = getattr(target, "host", "127.0.0.1")
            if host in ("0.0.0.0", "", None):
                host = "127.0.0.1"
            elif host == "::":
                host = "::1"
            if ":" in host:
                host = "[%s]" % host
            self.url = "ws://%s:%d%s" % (host, target.port, getattr(target, "path", None) or path)
        if codec not in ("PCMU", "PCMA"):
            raise ValueError("codec must be PCMU or PCMA")
        self.codec = codec
        self.call_id = "call-" + uuid.uuid4().hex[:12]
        self.stream_id = "MZ" + uuid.uuid4().hex[:16]
        self.direction = direction
        self.from_number = from_number
        self.to_number = to_number
        self.custom_parameters = dict(custom_parameters or {})
        self.secret = secret
        self.auto_mark = auto_mark
        self.messages: List[Dict[str, Any]] = []  # everything the handler sent, in order
        self.close_code: Optional[int] = None
        self._ws: Optional[_ws.WebSocket] = None
        self._reader: Optional["asyncio.Task[Any]"] = None
        self._changed: Optional[asyncio.Event] = None
        self._cursor = 0
        self._seq = 0
        self._chunk = 0
        self._started = 0.0

    # ---- connecting

    async def connect(self) -> "FakePhone":
        """Dial the server and send ``connected`` and ``start``."""
        headers: Dict[str, str] = {}
        if self.secret:
            ts = int(time.time())
            headers = {
                "X-Kat-Call-Id": self.call_id,
                "X-Kat-Stream-Id": self.stream_id,
                "X-Webhook-Timestamp": str(ts),
                "X-Webhook-Signature": compute_signature(self.secret, ts, "%s.%s" % (self.call_id, self.stream_id)),
            }
        self._changed = asyncio.Event()
        self._ws = await _ws.connect(self.url, headers=headers)
        self._started = time.monotonic()
        await self._send({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        encoding = "audio/x-alaw" if self.codec == "PCMA" else "audio/x-mulaw"
        start = {
            "streamId": self.stream_id,
            "callId": self.call_id,
            "accountId": "KATtest",
            "tracks": ["inbound"],
            "mediaFormat": {"encoding": encoding, "sampleRate": 8000, "channels": 1},
            "customParameters": self.custom_parameters,
            "direction": self.direction,
            "from": self.from_number,
            "to": self.to_number,
        }
        await self._send({"event": "start", "start": start})
        self._reader = asyncio.ensure_future(self._read())
        return self

    async def __aenter__(self) -> "FakePhone":
        return await self.connect()

    async def __aexit__(self, *exc: Any) -> None:
        await self.hangup()

    async def _send(self, message: Dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("call connect() first")
        self._seq += 1
        message = dict(message, sequenceNumber=str(self._seq), streamSid=self.stream_id)
        await self._ws.send(json.dumps(message, separators=(",", ":")))

    async def _read(self) -> None:
        assert self._ws is not None and self._changed is not None
        try:
            while True:
                raw = await self._ws.recv()
                if not isinstance(raw, str):
                    continue
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                self.messages.append(message)
                if message.get("event") == "mark" and self.auto_mark:
                    # KAT answers a mark once the audio sent before it has played; here, at once.
                    await self.ack_mark((message.get("mark") or {}).get("name"))
                self._changed.set()
        except _ws.WebSocketClosed as closed:
            self.close_code = closed.code
        finally:
            if self.close_code is None:
                self.close_code = 1006
            self._changed.set()

    # ---- what the handler sent

    @property
    def ended(self) -> bool:
        """True once the handler closed the call (or :meth:`hangup` was called)."""
        return self.close_code is not None

    @property
    def audio(self) -> bytes:
        """All audio the handler played, as G.711 in the call's codec."""
        return b"".join(base64.b64decode((m.get("media") or {}).get("payload") or "") for m in self.messages if m.get("event") == "media")

    @property
    def pcm16(self) -> bytes:
        """All audio the handler played, as 16-bit PCM at 8 kHz."""
        from .voice import alaw_to_pcm16, ulaw_to_pcm16

        return alaw_to_pcm16(self.audio) if self.codec == "PCMA" else ulaw_to_pcm16(self.audio)

    @property
    def events(self) -> List[str]:
        """The ``event`` of every message the handler sent, in order (``media``, ``mark``, ``clear``, ...)."""
        return [m.get("event") for m in self.messages]

    @property
    def dtmf(self) -> str:
        """Keys the handler pressed, in order."""
        return "".join(str((m.get("dtmf") or {}).get("digit") or "") for m in self.messages if m.get("event") == "dtmf")

    async def wait_for(
        self, match: Union[str, Callable[[Dict[str, Any]], bool]], timeout: float = 5.0
    ) -> Dict[str, Any]:
        """The next message from the handler with this ``event`` (or for which ``match(message)`` is true).

        Each call continues after the message the previous one returned, so
        ``wait_for("media")`` twice gives two different frames.
        """
        test = (lambda m: m.get("event") == match) if isinstance(match, str) else match
        assert self._changed is not None, "call connect() first"
        deadline = time.monotonic() + timeout
        while True:
            for i in range(self._cursor, len(self.messages)):
                if test(self.messages[i]):
                    self._cursor = i + 1
                    return self.messages[i]
            if self.ended:
                raise AssertionError("the call ended (code %s) before %r arrived" % (self.close_code, match))
            left = deadline - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError("no %r from the handler within %s s; got %r" % (match, timeout, self.events))
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except asyncio.TimeoutError:
                pass

    async def wait_for_audio(self, seconds: float = 0.02, timeout: float = 5.0) -> bytes:
        """Wait until the handler has played at least ``seconds`` of audio in all; returns all of it."""
        assert self._changed is not None, "call connect() first"
        want = int(seconds * 8000)
        deadline = time.monotonic() + timeout
        while len(self.audio) < want:
            if self.ended:
                raise AssertionError("the call ended before %s s of audio arrived" % seconds)
            left = deadline - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError("only %d of %d bytes of audio within %s s" % (len(self.audio), want, timeout))
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except asyncio.TimeoutError:
                pass
        return self.audio

    async def wait_closed(self, timeout: float = 5.0) -> int:
        """Wait until the handler ends the call; returns the WebSocket close code (1000 for a normal hang-up)."""
        if self._reader is not None:
            await asyncio.wait_for(asyncio.shield(self._reader), timeout)
        return self.close_code if self.close_code is not None else 1006

    # ---- acting as the caller

    async def send_audio(self, audio: bytes, *, realtime: bool = True, track: str = "inbound") -> None:
        """Send the caller's audio (G.711 in the call's codec) in 20 ms frames.

        With ``realtime`` (the default) the frames are paced like a real call,
        20 ms apart; ``realtime=False`` sends them all at once.
        ``track="agent"`` sends it as the staff member's voice during a warm
        transfer instead.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        for n, at in enumerate(range(0, len(audio), FRAME_BYTES)):
            if self.ended:
                return
            if realtime and n:
                delay = started + n * 0.02 - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
            self._chunk += 1
            frame = audio[at : at + FRAME_BYTES]
            media = {
                "track": track,
                "chunk": str(self._chunk),
                "timestamp": str(int((time.monotonic() - self._started) * 1000)),
                "payload": base64.b64encode(frame).decode("ascii"),
            }
            try:
                await self._send({"event": "media", "media": media})
            except _ws.WebSocketClosed:
                return

    async def send_pcm16(self, pcm: bytes, sample_rate: int = 8000, *, realtime: bool = True, track: str = "inbound") -> None:
        """Send the caller's audio as 16-bit little-endian mono PCM (converted to the call's codec)."""
        from .voice import pcm16_to_alaw, pcm16_to_ulaw, resample_pcm16

        pcm = resample_pcm16(pcm, sample_rate, 8000)
        encoded = pcm16_to_alaw(pcm) if self.codec == "PCMA" else pcm16_to_ulaw(pcm)
        await self.send_audio(encoded, realtime=realtime, track=track)

    async def send_file(self, path: str, *, realtime: bool = True) -> None:
        """Send a recording: a WAV file (16-bit PCM at any rate, or 8 kHz G.711, mono) or raw G.711 bytes."""
        with open(path, "rb") as f:
            data = f.read()
        await self.send_audio(_wav_to_g711(data, self.codec), realtime=realtime)

    async def silence(self, seconds: float, *, realtime: bool = True) -> None:
        """Send ``seconds`` of silence, the way a quiet caller's line sounds."""
        quiet = b"\xd5" if self.codec == "PCMA" else b"\xff"
        await self.send_audio(quiet * int(seconds * 8000), realtime=realtime)

    async def press(self, digits: str, *, gap: float = 0.1) -> None:
        """Press keypad keys (``dtmf`` events), ``gap`` seconds apart."""
        for i, digit in enumerate(str(digits)):
            if i and gap:
                await asyncio.sleep(gap)
            await self._send({"event": "dtmf", "dtmf": {"track": "inbound_track", "digit": digit}})

    async def ack_mark(self, name: Optional[str]) -> None:
        """Report a mark as played (done for you unless ``auto_mark=False``)."""
        try:
            await self._send({"event": "mark", "mark": {"name": name}})
        except _ws.WebSocketClosed:
            pass

    async def send_event(self, event: str, data: Optional[Dict[str, Any]] = None) -> None:
        """Send any other event, for example ``send_event("transfer.failed", {"reason": "NO_ANSWER"})``."""
        message: Dict[str, Any] = {"event": event}
        key = event.split(".")[0]
        message[key] = dict(data or {})
        await self._send(message)

    async def answer_transfer(
        self, number: str = "01012345678", *, warm: bool = False, bridge_timeout: int = 30, index: int = 0
    ) -> None:
        """A staff member answers the transfer: ``transfer.answered``.

        With ``warm=True`` it is a warm transfer's answer (``mode: "warm"``):
        the handler is now briefing the staff member. Reply with
        ``send_audio(..., track="agent")`` for their voice, and
        ``send_event("transfer.failed", {"reason": "AGENT_HANGUP", "mode": "warm", "resumed": True})``
        or :meth:`bridged` to end the briefing.
        """
        data: Dict[str, Any] = {"number": number, "index": index}
        if warm:
            data.update(mode="warm", bridgeTimeoutSec=bridge_timeout)
        await self.send_event("transfer.answered", data)

    async def bridged(self, reason: str = "request") -> None:
        """A warm transfer is connected, as KAT reports it: ``transfer.bridged``, then ``stop`` and the stream closes."""
        await self.send_event("transfer.bridged", {"mode": "warm", "reason": reason})
        await self.hangup()

    async def hangup(self) -> None:
        """The caller hangs up: send ``stop`` and close the connection."""
        if self._ws is None:
            return
        if not self.ended and not self._ws.closed:
            try:
                await self._send({"event": "stop", "stop": {"callId": self.call_id, "reason": "caller hung up"}})
            except _ws.WebSocketClosed:
                pass
            try:
                await asyncio.wait_for(asyncio.shield(self._reader), 2)  # type: ignore[arg-type]
            except (asyncio.TimeoutError, Exception):
                pass
        await self._ws.close(1000)
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        if self.close_code is None:
            self.close_code = 1000
