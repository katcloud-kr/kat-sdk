"""Voice agents on KAT Cloud media streams (standard library only).

KAT Cloud connects a phone call to your server over WebSocket and exchanges the
audio as G.711 8 kHz frames (docs: https://katcloud.kr/docs/api, "Media Stream").
This module is the server side of that connection::

    from katcloud.voice import MediaStreamServer

    async def handle(call):
        async for event in call:              # caller audio, keypad, marks
            if event.type == "media":
                await call.send_audio(event.audio)   # echo back

    MediaStreamServer(handle, port=8080, secret="whsec_...").run()

To put a speech-to-speech model on the line, use a ready-made handler
(``openai_realtime``, ``gemini_live``, ``elevenlabs_agent``, ``deepgram_agent``)::

    from katcloud.voice import MediaStreamServer, openai_realtime

    MediaStreamServer(
        openai_realtime(api_key="sk-...", instructions="You are a clinic receptionist."),
        port=8080,
    ).run()

KAT Cloud only connects to public ``wss://`` addresses. Either put this server
behind a TLS proxy (nginx, a load balancer, a tunnel) or pass ``ssl=``.
"""

import array
import asyncio
import base64
import json
import sys
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional
from urllib.parse import urlsplit

from . import _ws
from ._voice_trace import trace_of
from .webhook import DEFAULT_TOLERANCE_SECONDS, SecretArg, verify_signature

__all__ = [
    "Call",
    "FakePhone",
    "McpError",
    "MediaStreamServer",
    "StreamEvent",
    "alaw_to_pcm16",
    "VoiceServiceError",
    "anthropic_chat",
    "deepgram_agent",
    "deepgram_stt",
    "deepgram_tts",
    "elevenlabs_agent",
    "elevenlabs_tts",
    "gemini_live",
    "google_tts",
    "mcp_tools",
    "openai_chat",
    "openai_realtime",
    "openai_stt",
    "openai_tts",
    "pcm16_to_alaw",
    "pipeline",
    "pcm16_to_ulaw",
    "resample_pcm16",
    "tool",
    "typecast_tts",
    "ulaw_to_pcm16",
]

FRAME_BYTES = 160  # 20 ms of G.711 at 8 kHz
SAMPLE_RATE = 8000

# ---------------------------------------------------------------- G.711


def _ulaw2lin(u: int) -> int:
    u = ~u & 0xFF
    t = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4)
    return (0x84 - t) if (u & 0x80) else (t - 0x84)


def _lin2ulaw(s: int) -> int:
    sign = 0
    if s < 0:
        sign = 0x80
        s = -s
    if s > 32635:
        s = 32635
    s += 0x84
    exp = 7
    mask = 0x4000
    while exp > 0 and not (s & mask):
        exp -= 1
        mask >>= 1
    return ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0F)) & 0xFF


def _alaw2lin(a: int) -> int:
    a ^= 0x55
    t = (a & 0x0F) << 4
    seg = (a & 0x70) >> 4
    if seg == 0:
        t += 8
    elif seg == 1:
        t += 0x108
    else:
        t = (t + 0x108) << (seg - 1)
    return t if (a & 0x80) else -t


_ALAW_SEG_END = (0x1F, 0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF)


def _lin2alaw(s: int) -> int:
    if s >= 0:
        mask = 0xD5
    else:
        mask = 0x55
        s = -s - 1
    s >>= 3
    seg = 0
    while seg < 8 and s > _ALAW_SEG_END[seg]:
        seg += 1
    if seg >= 8:
        return 0x7F ^ mask
    aval = seg << 4
    aval |= ((s >> 1) if seg < 2 else (s >> seg)) & 0x0F
    return aval ^ mask


_tables: Dict[str, Any] = {}


def _decode_table(name: str) -> List[int]:
    key = "d" + name
    if key not in _tables:
        fn = _ulaw2lin if name == "u" else _alaw2lin
        _tables[key] = [fn(i) for i in range(256)]
    return _tables[key]


def _encode_table(name: str) -> bytes:
    key = "e" + name
    if key not in _tables:
        fn = _lin2ulaw if name == "u" else _lin2alaw
        _tables[key] = bytes(fn(i - 32768) for i in range(65536))
    return _tables[key]


def _decode(data: bytes, name: str) -> bytes:
    table = _decode_table(name)
    out = array.array("h", [table[b] for b in data])
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def _encode(pcm: bytes, name: str) -> bytes:
    table = _encode_table(name)
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) & ~1])
    if sys.byteorder == "big":
        samples.byteswap()
    return bytes(table[s + 32768] for s in samples)


def ulaw_to_pcm16(data: bytes) -> bytes:
    """G.711 mu-law (PCMU) to 16-bit little-endian PCM."""
    return _decode(data, "u")


def pcm16_to_ulaw(pcm: bytes) -> bytes:
    """16-bit little-endian PCM to G.711 mu-law (PCMU)."""
    return _encode(pcm, "u")


def alaw_to_pcm16(data: bytes) -> bytes:
    """G.711 A-law (PCMA) to 16-bit little-endian PCM."""
    return _decode(data, "a")


def pcm16_to_alaw(pcm: bytes) -> bytes:
    """16-bit little-endian PCM to G.711 A-law (PCMA)."""
    return _encode(pcm, "a")


def resample_pcm16(pcm: bytes, from_rate: int, to_rate: int) -> bytes:
    """Change the sample rate of 16-bit mono PCM (linear interpolation).

    Good enough for speech between 8, 16 and 24 kHz. Each call is independent,
    so pass whole chunks rather than single samples.
    """
    if from_rate == to_rate or not pcm:
        return pcm
    src = array.array("h")
    src.frombytes(pcm[: len(pcm) & ~1])
    if sys.byteorder == "big":
        src.byteswap()
    n = len(src)
    if from_rate % to_rate == 0 and n >= from_rate // to_rate:
        k = from_rate // to_rate  # whole-number downsampling: average each group (less aliasing)
        out = array.array("h", [sum(src[i : i + k]) // k for i in range(0, n - k + 1, k)])
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()
    out_n = max(1, int(n * to_rate / from_rate))
    step = from_rate / to_rate
    out = array.array("h", bytes(2 * out_n))
    last = n - 1
    for i in range(out_n):
        pos = i * step
        j = int(pos)
        if j >= last:
            out[i] = src[last]
        else:
            frac = pos - j
            out[i] = int(src[j] + (src[j + 1] - src[j]) * frac)
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


# ---------------------------------------------------------------- call


class StreamEvent:
    """One message from KAT Cloud during a call.

    ``type`` is ``media``, ``dtmf``, ``mark``, ``transfer.ringing``,
    ``transfer.answered``, ``transfer.bridged``, ``transfer.failed`` or ``stop``. ``audio`` holds the
    audio for ``media`` (raw G.711 in the call's codec), ``digit`` the key for
    ``dtmf``, ``name`` the mark name. ``data`` is the full message.

    ``track`` says whose audio a ``media`` event carries: ``"inbound"`` (the
    caller) or ``"agent"`` (the staff member, while you brief them during a
    warm transfer).
    """

    __slots__ = ("type", "data", "payload")

    def __init__(self, type: str, data: Dict[str, Any], payload: Optional[str] = None) -> None:
        self.type = type
        self.data = data
        self.payload = payload  # base64 audio as received

    @property
    def audio(self) -> bytes:
        return base64.b64decode(self.payload) if self.payload else b""

    @property
    def digit(self) -> Optional[str]:
        return (self.data.get("dtmf") or {}).get("digit")

    @property
    def name(self) -> Optional[str]:
        return (self.data.get("mark") or {}).get("name")

    @property
    def track(self) -> Optional[str]:
        """``"inbound"`` (caller) or ``"agent"`` (staff during a warm transfer) for ``media``; None otherwise."""
        if self.type != "media":
            return None
        return (self.data.get("media") or {}).get("track") or "inbound"

    def __repr__(self) -> str:
        return "StreamEvent(%r)" % self.type


_END = object()


class Call:
    """A phone call connected to your server. Created by :class:`MediaStreamServer`."""

    def __init__(self, ws: "_ws.WebSocket", start: Dict[str, Any], headers: Dict[str, str]) -> None:
        self._ws = ws
        self._queue: "asyncio.Queue[Any]" = asyncio.Queue()
        self._pending_media = 0
        self.start: Dict[str, Any] = start
        self.headers = headers
        self.stream_id: str = start.get("streamId") or start.get("streamSid") or ""
        self.call_id: str = start.get("callId") or start.get("callSid") or ""
        self.account_id: str = start.get("accountId") or start.get("accountSid") or ""
        self.direction: Optional[str] = start.get("direction")
        self.from_number: Optional[str] = start.get("from")
        self.to_number: Optional[str] = start.get("to")
        self.custom_parameters: Dict[str, Any] = start.get("customParameters") or {}
        encoding = (start.get("mediaFormat") or {}).get("encoding") or "audio/x-mulaw"
        self.codec: str = "PCMA" if "alaw" in encoding else "PCMU"
        self.ended = False
        # True while a warm transfer is in its briefing phase: from ``transfer.answered`` (mode warm) until the
        # call is bridged (``transfer.bridged`` / ``stop``) or comes back (``transfer.failed``). Audio you send
        # then reaches only the staff member.
        self.briefing = False
        # How the last transfer went: None, "answered" (direct), "briefing" (warm, staff answered),
        # "bridged:request" / "bridged:timeout" (warm, caller connected) or "failed:<reason>".
        self.transfer_result: Optional[str] = None

    @property
    def is_test(self) -> bool:
        """True for the console's connection test (no real caller)."""
        return bool(self.custom_parameters.get("isTest"))

    # ---- receiving

    def _push(self, event: Any) -> None:
        if isinstance(event, StreamEvent) and (event.type.startswith("transfer.") or event.type == "stop"):
            self._transfer_event(event)
        if isinstance(event, StreamEvent) and event.type == "media":
            if self._pending_media >= 500:  # 10 s behind: drop instead of growing
                return
            self._pending_media += 1
        self._queue.put_nowait(event)

    def _transfer_event(self, event: StreamEvent) -> None:
        info = event.data.get("transfer") or {}
        if event.type == "transfer.answered":
            self.briefing = info.get("mode") == "warm"
            self.transfer_result = "briefing" if self.briefing else "answered"
        elif event.type == "transfer.bridged":
            self.briefing = False
            self.transfer_result = "bridged:%s" % (info.get("reason") or "request")
            trace_of(self).event("transfer bridged", reason=info.get("reason"))
        elif event.type == "transfer.failed":
            self.briefing = False
            self.transfer_result = "failed:%s" % (info.get("reason") or "UNKNOWN")
        elif event.type == "stop":
            self.briefing = False

    def __aiter__(self) -> AsyncIterator[StreamEvent]:
        return self._events()

    async def _events(self) -> AsyncIterator[StreamEvent]:
        while True:
            event = await self._queue.get()
            if event is _END:
                self._queue.put_nowait(_END)
                return
            if event.type == "media":
                self._pending_media -= 1
            yield event

    async def audio(self) -> AsyncIterator[bytes]:
        """Just the caller's audio chunks (raw G.711, 160 bytes per 20 ms).

        The staff member's audio during a warm transfer (``track == "agent"``)
        is left out; iterate the call itself to receive it.
        """
        async for event in self:
            if event.type == "media" and event.track != "agent":
                yield event.audio

    async def pcm16(self) -> AsyncIterator[bytes]:
        """The caller's audio as 16-bit little-endian PCM, 8 kHz mono."""
        decode = alaw_to_pcm16 if self.codec == "PCMA" else ulaw_to_pcm16
        async for chunk in self.audio():
            yield decode(chunk)

    # ---- sending

    async def _send(self, message: Dict[str, Any]) -> bool:
        if self.ended or self._ws.closed:
            return False
        message["streamSid"] = self.stream_id
        try:
            await self._ws.send(json.dumps(message, separators=(",", ":")))
            return True
        except _ws.WebSocketClosed:
            return False

    async def send_audio(self, audio: bytes) -> bool:
        """Play audio to the caller. Raw G.711 in the call's codec (``call.codec``)."""
        return await self.send_audio_base64(base64.b64encode(audio).decode("ascii"))

    async def send_audio_base64(self, payload: str) -> bool:
        return await self._send({"event": "media", "media": {"payload": payload}})

    async def send_pcm16(self, pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bool:
        """Play 16-bit little-endian mono PCM to the caller (resampled to 8 kHz if needed)."""
        if sample_rate != SAMPLE_RATE:
            pcm = resample_pcm16(pcm, sample_rate, SAMPLE_RATE)
        encode = pcm16_to_alaw if self.codec == "PCMA" else pcm16_to_ulaw
        return await self.send_audio(encode(pcm))

    async def mark(self, name: str) -> bool:
        """Ask for a ``mark`` event when everything sent so far has been played."""
        return await self._send({"event": "mark", "mark": {"name": name}})

    async def clear(self) -> bool:
        """Barge-in: drop audio that has not been played yet."""
        return await self._send({"event": "clear"})

    async def send_dtmf(self, digits: str) -> bool:
        """Press keypad keys (``0-9``, ``*``, ``#``) toward the caller."""
        ok = True
        for d in str(digits):
            ok = await self._send({"event": "dtmf", "dtmf": {"digit": d}}) and ok
        return ok

    async def transfer(
        self, *numbers: Any, on_fail: str = "hangup", warm: bool = False, bridge_timeout: Optional[int] = None
    ) -> bool:
        """Hand the call to a person (inbound calls only).

        ``numbers`` are phone numbers or ``{"number": ..., "timeoutSec": ...}``;
        they are tried in order. ``on_fail="resume"`` returns to this stream when
        nobody answers. Progress arrives as ``transfer.*`` events.

        ``warm=True``: a warm transfer. When the staff member answers, a
        ``transfer.answered`` event arrives (``mode: "warm"``) and the caller
        hears hold music; from then on the audio you send reaches only the staff
        member, and theirs arrives as ``media`` with ``track == "agent"``. Brief
        them, then call :meth:`bridge_transfer` to connect the caller, or
        :meth:`cancel_transfer` to hang up on the staff member and carry on
        with the caller. ``bridge_timeout`` (1-120 s, 30 when left out): KAT
        connects them by itself when you have not bridged by then. Once they
        are connected a ``transfer.bridged`` event arrives (``reason``:
        ``"request"`` or ``"timeout"``), then ``stop``. :attr:`transfer_result`
        follows the outcome.
        """
        targets = [n if isinstance(n, dict) else {"number": str(n)} for n in numbers]
        self.transfer_result = None
        body: Dict[str, Any] = {"targets": targets, "onFail": on_fail}
        if warm:
            body["mode"] = "warm"
            if bridge_timeout is not None:
                body["bridgeTimeoutSec"] = check_bridge_timeout(bridge_timeout)
        return await self._send({"event": "transfer", "transfer": body})

    async def bridge_transfer(self) -> bool:
        """Warm transfer: connect the caller to the staff member you have briefed.

        Send it after ``transfer.answered``; earlier it is ignored. KAT answers
        with ``transfer.bridged`` and the stream then ends (``stop``), as with
        a direct transfer.
        """
        return await self._send({"event": "transfer.bridge"})

    async def cancel_transfer(self) -> bool:
        """Warm transfer: hang up on the staff member; the caller comes back to this stream.

        A ``transfer.failed`` event follows (``reason: "CANCELLED"``, ``resumed: true``).
        """
        return await self._send({"event": "transfer.cancel"})

    async def hangup(self) -> None:
        """End the call (closes the stream)."""
        self.ended = True
        await self._ws.close(1000)


def check_bridge_timeout(seconds: Any) -> int:
    """A warm transfer's bridge timeout: a whole number of seconds from 1 to 120. Raises ValueError otherwise."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != int(seconds) or not 1 <= seconds <= 120:
        raise ValueError("bridge_timeout must be a whole number of seconds from 1 to 120, not %r" % (seconds,))
    return int(seconds)


Handler = Callable[[Call], Awaitable[Any]]

# ---------------------------------------------------------------- server


class MediaStreamServer:
    """WebSocket server that KAT Cloud connects to for each call.

    ``handler(call)`` is awaited once per call, after the audio is connected.
    When it returns, the call is hung up. Use this server's public ``wss://``
    address as ``streamUrl`` (outbound call, or a number's inbound setting).

    ``secret``: webhook signing secret (``whsec_...``). When given, connections
    without a valid KAT Cloud signature are refused. Recommended in production.
    ``path``: accept only this path (for example ``"/stream"``).
    ``ssl``: an ``ssl.SSLContext`` to serve ``wss://`` directly.
    """

    def __init__(
        self,
        handler: Handler,
        *,
        host: str = "0.0.0.0",
        port: int = 8080,
        path: Optional[str] = None,
        secret: Optional[SecretArg] = None,
        tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
        ssl: Any = None,
        on_error: Optional[Callable[[BaseException], Any]] = None,
    ) -> None:
        self.handler = handler
        self.host = host
        self.port = port
        self.path = path
        self.secret = secret
        self.tolerance_seconds = tolerance_seconds
        self.ssl = ssl
        self.on_error = on_error
        self._server: Optional[asyncio.AbstractServer] = None
        self._tasks: "set[asyncio.Task[Any]]" = set()

    async def start(self) -> "MediaStreamServer":
        self._server = await asyncio.start_server(self._connection, self.host, self.port, ssl=self.ssl)
        sockets = self._server.sockets or []
        if sockets:
            self.port = sockets[0].getsockname()[1]
        return self

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        await self._server.serve_forever()

    def run(self) -> None:
        """Start and block until interrupted."""
        try:
            asyncio.run(self.serve_forever())
        except KeyboardInterrupt:
            pass

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def __aenter__(self) -> "MediaStreamServer":
        return await self.start()

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    def _report(self, error: BaseException) -> None:
        if self.on_error is not None:
            try:
                self.on_error(error)
            except Exception:
                pass

    def _signed(self, headers: Dict[str, str]) -> bool:
        signed_text = "%s.%s" % (headers.get("x-kat-call-id", ""), headers.get("x-kat-stream-id", ""))
        return verify_signature(
            signed_text.encode("utf-8"),
            headers.get("x-webhook-timestamp"),
            headers.get("x-webhook-signature"),
            self.secret,  # type: ignore[arg-type]
            tolerance_seconds=self.tolerance_seconds,
        )

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            await self._serve_one(reader, writer)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never let one call take the server down
            self._report(e)
        finally:
            if task is not None:
                self._tasks.discard(task)
            try:
                writer.close()
            except Exception:
                pass

    async def _serve_one(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            target, headers = await asyncio.wait_for(_ws.read_request(reader), 10)
        except (_ws.HandshakeError, asyncio.TimeoutError):
            await _ws.reject(writer, 400, "Bad Request")
            return
        if self.path is not None and urlsplit(target).path != self.path:
            await _ws.reject(writer, 404, "Not Found")
            return
        if self.secret and not self._signed(headers):
            await _ws.reject(writer, 401, "Unauthorized")
            return
        ws = await _ws.accept(reader, writer, headers)
        call: Optional[Call] = None
        handler_task: Optional["asyncio.Task[Any]"] = None

        async def run_handler(c: Call) -> None:
            trace = trace_of(c)
            trace.start()
            failure: Optional[BaseException] = None
            try:
                with trace.active():
                    await self.handler(c)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                failure = e
                self._report(e)
            finally:
                trace.finish(failure)
                c.ended = True
                await ws.close(1000)

        try:
            while True:
                try:
                    raw = await ws.recv()
                except _ws.WebSocketClosed:
                    break
                if not isinstance(raw, str):
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("event")
                if kind == "start" and call is None:
                    call = Call(ws, msg.get("start") or {}, headers)
                    if not call.stream_id:
                        call.stream_id = msg.get("streamSid") or ""
                    handler_task = asyncio.ensure_future(run_handler(call))
                elif call is None or not isinstance(kind, str):
                    continue
                elif kind == "media":
                    media = msg.get("media") or {}
                    call._push(StreamEvent("media", msg, media.get("payload")))
                elif kind == "stop":
                    call._push(StreamEvent("stop", msg))
                    break
                elif kind != "connected":
                    call._push(StreamEvent(kind, msg))
        finally:
            if call is not None:
                call.ended = True
                call._push(_END)
            if handler_task is not None:
                try:
                    await handler_task
                except asyncio.CancelledError:
                    handler_task.cancel()
                    raise
            await ws.close(1000)


# ---------------------------------------------------------------- speech-to-speech bridge

from ._voice_tools import MARK_PREFIX as _MARK_PREFIX, Toolbox, briefing_note, key_pressed, transfer_failed_note  # noqa: E402

OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime"


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def openai_realtime(
    *,
    api_key: str,
    instructions: str,
    model: str = "gpt-realtime-2.1",
    voice: Optional[str] = None,
    greeting: Optional[str] = None,
    session: Optional[Dict[str, Any]] = None,
    url: str = OPENAI_REALTIME_URL,
    on_event: Optional[Callable[[Call, Dict[str, Any]], Any]] = None,
    ssl: Any = None,
    hangup: bool = True,
    transfer_to: Optional[List[Any]] = None,
    tools: Optional[List[Any]] = None,
    dtmf: bool = False,
    warm_transfer: bool = False,
    bridge_timeout: Optional[int] = None,
) -> Handler:
    """A call handler that connects the caller to an OpenAI Realtime model.

    Audio passes straight through as G.711 in both directions (no transcoding),
    and the model's speech is cut off when the caller starts talking.

    ``greeting``: what the model should say first. Without it the model waits
    for the caller to speak. ``session``: extra fields merged into the
    ``session.update`` message (tools, turn detection, and so on).
    ``on_event(call, event)``: called for every event from the model, for
    logging, transcripts or tool calls.

    ``hangup``: let the model end the call (a ``hang_up`` tool; on by default).
    The call ends after the model's last words have been played.
    ``transfer_to``: phone numbers (or ``{"number", "timeoutSec"}``) the model
    may hand the call to with a ``transfer_call`` tool. Inbound calls only; if
    nobody answers, the call returns to the model.
    ``tools``: your own functions the model may call. The name, the docstring
    and the type hints become the tool definition; the return value is given
    back to the model. A parameter named ``call`` receives the :class:`Call`.
    ``dtmf``: let the model press keypad keys with a ``send_dtmf`` tool, for
    example to get through a phone menu on an outbound call (off by default).
    Keys the caller presses are always passed to the model as a short user
    message, for example ``(The caller pressed 1 on the keypad.)``.
    ``warm_transfer=True`` makes ``transfer_call`` a warm transfer, as in
    :func:`katcloud.voice.pipeline`: the model also writes a short ``summary``;
    when the staff member answers, the model is asked to say it to them alone
    (the caller hears hold music) and the caller is connected once it has
    played. If the staff member hangs up first, the caller comes back to the
    model. ``bridge_timeout`` (1-120 s, KAT's default 30) connects them anyway
    when the briefing takes longer.
    """
    if warm_transfer and bridge_timeout is not None:
        check_bridge_timeout(bridge_timeout)

    async def handler(call: Call) -> None:
        fmt = "audio/pcma" if call.codec == "PCMA" else "audio/pcmu"
        model_ws = await _ws.connect(
            "%s%smodel=%s" % (url, "&" if "?" in url else "?", model),
            headers={"Authorization": "Bearer " + api_key},
            ssl=ssl,
        )
        config: Dict[str, Any] = {
            "type": "realtime",
            "instructions": instructions,
            "audio": {"input": {"format": {"type": fmt}}, "output": {"format": {"type": fmt}}},
        }
        if voice:
            config["audio"]["output"]["voice"] = voice
        if session:
            _merge(config, session)
        toolbox = Toolbox(call, tools, hangup, transfer_to, dtmf=dtmf, warm=warm_transfer, bridge_timeout=bridge_timeout)
        if toolbox.specs:
            config["tools"] = list(config.get("tools") or []) + [dict(spec, type="function") for spec in toolbox.specs]
        idle = asyncio.Event()  # no response in progress, so a new one may be requested
        idle.set()
        reply_queued = {"v": False}
        brief = {"v": False}  # the briefing response was requested and has not ended yet

        async def send(message: Dict[str, Any]) -> None:
            await model_ws.send(json.dumps(message, separators=(",", ":")))

        async def say(text: str) -> None:
            item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
            await send({"type": "conversation.item.create", "item": item})
            await send({"type": "response.create"})

        async def answer(item: Dict[str, Any], follow_up: bool) -> None:
            output = await toolbox.run(item["name"], item.get("arguments"))
            await send(
                {
                    "type": "conversation.item.create",
                    "item": {"type": "function_call_output", "call_id": item.get("call_id"), "output": output},
                }
            )
            if follow_up and toolbox.wants_reply(item["name"], output):  # let the model speak about the result
                await idle.wait()
                await send({"type": "response.create"})

        async def reply_soon() -> None:
            try:
                await idle.wait()
                await send({"type": "response.create"})
            finally:
                reply_queued["v"] = False

        async def key(digit: str) -> None:
            item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": key_pressed(digit)}]}
            await send({"type": "conversation.item.create", "item": item})
            if reply_queued["v"]:
                return  # one answer for keys pressed in a row
            reply_queued["v"] = True
            if not idle.is_set():  # a key press cuts the model off, like speech does
                await send({"type": "response.cancel"})
                await call.clear()
            toolbox.spawn(reply_soon())

        async def brief_staff() -> None:
            # Warm transfer answered: only the staff member hears the model now. Bridge once its words have played.
            await idle.wait()
            if not call.briefing:
                return
            brief["v"] = True
            response = {"instructions": briefing_note(toolbox.summary), "tool_choice": "none"}
            await send({"type": "response.create", "response": response})

        async def say_when_idle(text: str) -> None:
            await idle.wait()
            await say(text)

        async def phone_to_model() -> None:
            async for event in call:
                if event.type == "media":
                    # the staff member's words are not for the model; the caller is on hold while briefing
                    if event.payload and event.track != "agent" and not call.briefing:
                        await send({"type": "input_audio_buffer.append", "audio": event.payload})
                    continue
                result = await toolbox.phone_event(event)
                if result == "end":
                    return
                if result == "briefing":
                    toolbox.spawn(brief_staff())
                elif result == "transfer_failed":
                    if brief["v"]:  # the staff member left during the briefing: stop it
                        brief["v"] = False
                        if not idle.is_set():
                            await send({"type": "response.cancel"})
                    toolbox.spawn(say_when_idle(transfer_failed_note(event)))
                elif result == "dtmf" and not call.briefing:
                    await key(event.digit or "")

        async def model_to_phone() -> None:
            while True:
                raw = await model_ws.recv()
                if not isinstance(raw, str):
                    continue
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                kind = event.get("type")
                if kind in ("response.output_audio.delta", "response.audio.delta"):
                    if event.get("delta"):
                        toolbox.heard_audio()
                        await call.send_audio_base64(event["delta"])
                elif kind == "input_audio_buffer.speech_started":
                    await call.clear()
                elif kind == "response.created":
                    idle.clear()
                elif kind == "response.output_item.done":
                    item = event.get("item") or {}
                    if item.get("type") == "function_call" and toolbox.knows(item.get("name")):
                        if toolbox.is_action(item["name"]):
                            await answer(item, False)
                        else:
                            toolbox.spawn(answer(item, True))
                elif kind == "response.done":
                    idle.set()
                    await toolbox.turn_done()  # the mark comes back once everything said so far has played
                    if brief["v"]:
                        brief["v"] = False
                        await toolbox.briefed()
                if on_event is not None:
                    result = on_event(call, event)
                    if asyncio.iscoroutine(result):
                        await result

        try:
            await send({"type": "session.update", "session": config})
            if greeting:
                await send(
                    {
                        "type": "response.create",
                        "response": {"instructions": "Greet the caller by saying exactly: " + greeting},
                    }
                )
            tasks = [asyncio.ensure_future(phone_to_model()), asyncio.ensure_future(model_to_phone())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                error = t.exception()
                if error is not None and not isinstance(error, _ws.WebSocketClosed):
                    raise error
        finally:
            toolbox.close()
            await model_ws.close(1000)

    return handler


from ._voice_models import deepgram_agent, elevenlabs_agent, gemini_live  # noqa: E402
from ._voice_tools import tool  # noqa: E402,F401
from ._voice_mcp import McpError, mcp_tools  # noqa: E402,F401
from ._voice_anthropic import anthropic_chat  # noqa: E402,F401
from ._voice_testing import FakePhone  # noqa: E402,F401
from ._voice_pipeline import (  # noqa: E402,F401
    VoiceServiceError,
    deepgram_stt,
    deepgram_tts,
    elevenlabs_tts,
    google_tts,
    openai_chat,
    openai_stt,
    openai_tts,
    pipeline,
    typecast_tts,
)
