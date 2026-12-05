"""A voice agent assembled from three parts: speech-to-text, a text model, text-to-speech.

Imported by :mod:`katcloud.voice`; use the names from there.

Unlike the speech-to-speech handlers, the words that are spoken are exactly the
text the model wrote, so a greeting or a legal notice is read as written, and
any text model with an OpenAI-compatible chat endpoint can be used.
"""

import asyncio
import base64
import json
import math
import re
import ssl as _ssl
import time
import urllib.parse
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

from . import _ws
from ._voice_tools import Toolbox, key_pressed, last_words, transfer_failed_note

OPENAI_API_URL = "https://api.openai.com/v1"
OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime"
DEEPGRAM_LISTEN_URL = "wss://api.deepgram.com/v1/listen"
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech"


class VoiceServiceError(Exception):
    """A speech or model service answered with an error."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__("HTTP %d: %s" % (status, body[:300]))
        self.status = status
        self.body = body


# ---------------------------------------------------------------- streaming HTTP (no dependencies)


async def http_stream(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    ssl: Any = None,
    timeout: float = 30.0,
) -> AsyncIterator[bytes]:
    """Send one HTTP/1.1 request and yield the response body as it arrives."""
    parts = urllib.parse.urlsplit(url)
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    context = (ssl or _ssl.create_default_context()) if secure else None
    reader, writer = await asyncio.wait_for(asyncio.open_connection(parts.hostname, port, ssl=context), timeout)
    try:
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        host = parts.hostname + ("" if parts.port is None else ":%d" % parts.port)
        lines = ["%s %s HTTP/1.1" % (method, path), "Host: " + host, "Connection: close", "Accept-Encoding: identity"]
        lines += ["%s: %s" % item for item in (headers or {}).items()]
        if body is not None:
            lines.append("Content-Length: %d" % len(body))
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + (body or b""))
        await writer.drain()
        head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)).decode("latin-1").split("\r\n")
        status = int(head[0].split(" ", 2)[1])
        fields = {}
        for line in head[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip().lower()] = value.strip()

        async def chunks() -> AsyncIterator[bytes]:
            if "chunked" in fields.get("transfer-encoding", "").lower():
                while True:
                    size = int((await reader.readline()).split(b";")[0].strip() or b"0", 16)
                    if size == 0:
                        return
                    yield await reader.readexactly(size)
                    await reader.readexactly(2)
            elif "content-length" in fields:
                left = int(fields["content-length"])
                while left > 0:
                    data = await reader.read(min(left, 16384))
                    if not data:
                        return
                    left -= len(data)
                    yield data
            else:
                while True:
                    data = await reader.read(16384)
                    if not data:
                        return
                    yield data

        if status >= 400:
            text = b""
            async for data in chunks():
                text += data
                if len(text) > 4000:
                    break
            raise VoiceServiceError(status, text.decode("utf-8", "replace"))
        async for data in chunks():
            yield data
    finally:
        writer.close()


async def sse(chunks: AsyncIterator[bytes]) -> AsyncIterator[str]:
    """The ``data:`` payloads of a server-sent event stream."""
    buffer = b""
    async for data in chunks:
        buffer += data
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            line = line.strip()
            if line.startswith(b"data:"):
                yield line[5:].strip().decode("utf-8", "replace")


# ---------------------------------------------------------------- speech-to-text


class _SttSession:
    """Yields ``("speech_started", None)`` and ``("transcript", text)``."""

    def __init__(self, ws: "_ws.WebSocket") -> None:
        self.ws = ws

    async def send(self, audio: bytes) -> None:
        raise NotImplementedError

    def __aiter__(self) -> AsyncIterator[Tuple[str, Any]]:
        return self.events()

    async def events(self) -> AsyncIterator[Tuple[str, Any]]:
        raise NotImplementedError
        yield  # pragma: no cover

    async def close(self) -> None:
        await self.ws.close(1000)


class _OpenAISttSession(_SttSession):
    async def send(self, audio: bytes) -> None:
        import base64

        await self.ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(audio).decode("ascii")}))

    async def events(self) -> AsyncIterator[Tuple[str, Any]]:
        while True:
            try:
                event = json.loads(await self.ws.recv())
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "input_audio_buffer.speech_started":
                yield "speech_started", None
            elif kind == "conversation.item.input_audio_transcription.completed":
                yield "transcript", (event.get("transcript") or "").strip()
            elif kind == "error":
                raise VoiceServiceError(0, json.dumps(event.get("error"), ensure_ascii=False))


class _Stt:
    def __init__(self, connect: Callable[[Any], Awaitable[_SttSession]]) -> None:
        self.connect = connect


def openai_stt(
    *,
    api_key: str,
    model: str = "gpt-4o-mini-transcribe",
    language: Optional[str] = "ko",
    silence_ms: int = 500,
    session: Optional[Dict[str, Any]] = None,
    url: str = OPENAI_REALTIME_URL,
    ssl: Any = None,
) -> _Stt:
    """Speech-to-text with OpenAI's streaming transcription. Phone audio is sent as it is (G.711)."""

    async def connect(call: Any) -> _SttSession:
        ws = await _ws.connect(
            url + ("&" if "?" in url else "?") + "intent=transcription",
            headers={"Authorization": "Bearer " + api_key},
            ssl=ssl,
        )
        transcription: Dict[str, Any] = {"model": model}
        if language:
            transcription["language"] = language
        config: Dict[str, Any] = {
            "type": "transcription",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcma" if call.codec == "PCMA" else "audio/pcmu"},
                    "transcription": transcription,
                    "turn_detection": {"type": "server_vad", "silence_duration_ms": silence_ms},
                }
            },
        }
        if session:
            _merge(config, session)
        await ws.send(json.dumps({"type": "session.update", "session": config}))
        return _OpenAISttSession(ws)

    return _Stt(connect)


class _DeepgramSttSession(_SttSession):
    def __init__(self, ws: "_ws.WebSocket") -> None:
        super().__init__(ws)
        self.parts: List[str] = []

    async def send(self, audio: bytes) -> None:
        await self.ws.send(audio)

    async def events(self) -> AsyncIterator[Tuple[str, Any]]:
        while True:
            raw = await self.ws.recv()
            if not isinstance(raw, str):
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            kind = event.get("type")
            if kind == "SpeechStarted":
                yield "speech_started", None
            elif kind == "Results":
                text = (((event.get("channel") or {}).get("alternatives") or [{}])[0].get("transcript") or "").strip()
                if text and event.get("is_final"):
                    self.parts.append(text)
                if event.get("speech_final") and self.parts:
                    text, self.parts = " ".join(self.parts), []
                    yield "transcript", text
            elif kind == "UtteranceEnd" and self.parts:
                text, self.parts = " ".join(self.parts), []
                yield "transcript", text

    async def close(self) -> None:
        try:
            await self.ws.send(json.dumps({"type": "CloseStream"}))
        except _ws.WebSocketClosed:
            pass
        await self.ws.close(1000)


def deepgram_stt(
    *,
    api_key: str,
    model: str = "nova-3",
    language: Optional[str] = "ko",
    silence_ms: int = 500,
    params: Optional[Dict[str, Any]] = None,
    url: str = DEEPGRAM_LISTEN_URL,
    ssl: Any = None,
) -> _Stt:
    """Speech-to-text with Deepgram's streaming API. Phone audio is sent as it is (G.711)."""

    async def connect(call: Any) -> _SttSession:
        query: Dict[str, Any] = {
            "model": model,
            "encoding": "alaw" if call.codec == "PCMA" else "mulaw",
            "sample_rate": 8000,
            "channels": 1,
            "interim_results": "true",
            "vad_events": "true",
            "endpointing": silence_ms,
            "utterance_end_ms": max(1000, silence_ms),
            "smart_format": "true",
        }
        if language:
            query["language"] = language
        query.update(params or {})
        target = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        ws = await _ws.connect(target, headers={"Authorization": "Token " + api_key}, ssl=ssl)
        return _DeepgramSttSession(ws)

    return _Stt(connect)


# ---------------------------------------------------------------- text model


class _Llm:
    def __init__(self, stream: Callable[[List[Dict[str, Any]], List[Dict[str, Any]]], AsyncIterator[Tuple[str, Any]]]) -> None:
        self.stream = stream


def openai_chat(
    *,
    api_key: str,
    model: str = "gpt-4o-mini",
    base_url: str = OPENAI_API_URL,
    options: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    ssl: Any = None,
) -> _Llm:
    """A text model behind an OpenAI-compatible ``/chat/completions`` endpoint.

    ``base_url`` selects the service: OpenAI by default, or any provider with a
    compatible endpoint (Groq, DeepSeek, Together, Fireworks, Mistral, xAI,
    Ollama, ...). ``options`` is merged into the request (temperature, ...).
    """

    async def stream(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> AsyncIterator[Tuple[str, Any]]:
        body: Dict[str, Any] = {"model": model, "messages": messages, "stream": True}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        body.update(options or {})
        request_headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
        request_headers.update(headers or {})
        calls: Dict[int, Dict[str, Any]] = {}
        chunks = http_stream(
            "POST", base_url.rstrip("/") + "/chat/completions", request_headers, json.dumps(body).encode("utf-8"), ssl=ssl
        )
        async for data in sse(chunks):
            if data == "[DONE]":
                break
            try:
                delta = (json.loads(data).get("choices") or [{}])[0].get("delta") or {}
            except ValueError:
                continue
            if delta.get("content"):
                yield "text", delta["content"]
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                fn = tc.get("function") or {}
                slot["id"] = tc.get("id") or slot["id"]
                slot["name"] += fn.get("name") or ""
                slot["arguments"] += fn.get("arguments") or ""
                if tc.get("extra_content"):  # Gemini's thought signature: must be sent back as it came
                    slot["extra_content"] = tc["extra_content"]
        if calls:
            yield "tool_calls", [calls[i] for i in sorted(calls)]

    return _Llm(stream)


# ---------------------------------------------------------------- text-to-speech


class _Tts:
    def __init__(self, stream: Callable[[str, Any], AsyncIterator[bytes]]) -> None:
        self.stream = stream  # yields G.711 in the call's codec


def openai_tts(
    *,
    api_key: str,
    model: str = "gpt-4o-mini-tts",
    voice: str = "alloy",
    instructions: Optional[str] = None,
    base_url: str = OPENAI_API_URL,
    ssl: Any = None,
) -> _Tts:
    """Text-to-speech with OpenAI. The 24 kHz speech is converted to the call's codec."""

    async def stream(text: str, call: Any) -> AsyncIterator[bytes]:
        from .voice import pcm16_to_alaw, pcm16_to_ulaw, resample_pcm16

        body: Dict[str, Any] = {"model": model, "voice": voice, "input": text, "response_format": "pcm"}
        if instructions:
            body["instructions"] = instructions
        headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
        encode = pcm16_to_alaw if call.codec == "PCMA" else pcm16_to_ulaw
        rest = b""
        chunks = http_stream("POST", base_url.rstrip("/") + "/audio/speech", headers, json.dumps(body).encode("utf-8"), ssl=ssl)
        async for data in chunks:
            rest += data
            usable = len(rest) - len(rest) % 6  # whole groups of three 16-bit samples: 24 kHz -> 8 kHz
            if usable:
                yield encode(resample_pcm16(rest[:usable], 24000, 8000))
                rest = rest[usable:]

    return _Tts(stream)


def elevenlabs_tts(
    *,
    api_key: str,
    voice_id: str,
    model: str = "eleven_flash_v2_5",
    options: Optional[Dict[str, Any]] = None,
    base_url: str = ELEVENLABS_TTS_URL,
    ssl: Any = None,
) -> _Tts:
    """Text-to-speech with ElevenLabs. Speech arrives as G.711 at 8 kHz, with no conversion."""

    async def stream(text: str, call: Any) -> AsyncIterator[bytes]:
        fmt = "alaw_8000" if call.codec == "PCMA" else "ulaw_8000"
        body: Dict[str, Any] = {"text": text, "model_id": model}
        body.update(options or {})
        headers = {"xi-api-key": api_key, "Content-Type": "application/json"}
        target = "%s/%s/stream?output_format=%s" % (base_url.rstrip("/"), urllib.parse.quote(voice_id, safe=""), fmt)
        async for data in http_stream("POST", target, headers, json.dumps(body).encode("utf-8"), ssl=ssl):
            yield data

    return _Tts(stream)


DEEPGRAM_SPEAK_URL = "https://api.deepgram.com/v1/speak"
GOOGLE_TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
GOOGLE_TOKEN_REUSE_SECONDS = 300  # a token from access_token() is reused this long


def _strip_wav(data: bytes) -> bytes:
    """The samples of a WAV file, or the bytes as they are when there is no WAV header."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    at = 12
    while at + 8 <= len(data):
        size = int.from_bytes(data[at + 4 : at + 8], "little")
        if data[at : at + 4] == b"data":
            return data[at + 8 : at + 8 + size]
        at += 8 + size + (size & 1)
    return b""


def deepgram_tts(
    *,
    api_key: str,
    model: str = "aura-2-thalia-en",
    options: Optional[Dict[str, Any]] = None,
    base_url: str = DEEPGRAM_SPEAK_URL,
    ssl: Any = None,
) -> _Tts:
    """Text-to-speech with Deepgram Aura. Speech arrives as G.711 at 8 kHz, with no conversion.

    ``model`` picks the voice and its language; ``options`` adds query parameters.
    """

    async def stream(text: str, call: Any) -> AsyncIterator[bytes]:
        query: Dict[str, Any] = {
            "model": model,
            "encoding": "alaw" if call.codec == "PCMA" else "mulaw",
            "sample_rate": 8000,
            "container": "none",
        }
        query.update(options or {})
        headers = {"Authorization": "Token " + api_key, "Content-Type": "application/json"}
        target = base_url + "?" + urllib.parse.urlencode(query)
        async for data in http_stream("POST", target, headers, json.dumps({"text": text}).encode("utf-8"), ssl=ssl):
            yield data

    return _Tts(stream)


def google_tts(
    *,
    api_key: Optional[str] = None,
    access_token: Any = None,
    project: Optional[str] = None,
    language: str = "ko-KR",
    voice: Optional[str] = None,
    options: Optional[Dict[str, Any]] = None,
    url: str = GOOGLE_TTS_URL,
    ssl: Any = None,
) -> _Tts:
    """Text-to-speech with Google Cloud Text-to-Speech, in the call's G.711 codec at 8 kHz.

    Give either ``api_key`` (a Google Cloud API key allowed to use the
    Text-to-Speech API) or ``access_token``: an OAuth token, or a function
    (plain or async) that returns a fresh one, for example from
    ``google.auth`` with a service account. ``project`` bills that project
    (``x-goog-user-project``), which user credentials need. ``voice`` is a voice name such as ``"ko-KR-Chirp3-HD-Aoede"`` (the language's
    default voice when left out). ``options`` is merged into the request
    (``{"audioConfig": {"speakingRate": 1.1}}``). Each sentence comes back whole.
    A token from the function is reused for five minutes, then fetched again;
    after a 401 it is fetched again at once and the sentence retried once. A
    plain function runs in a worker thread so the call never waits on it.
    """

    if not api_key and access_token is None:
        raise ValueError("google_tts needs api_key or access_token")
    cached: Dict[str, Any] = {"token": None, "at": 0.0}

    async def token_for(fresh: bool) -> str:
        if not callable(access_token):
            return str(access_token)
        now = time.monotonic()
        if not fresh and cached["token"] is not None and now - cached["at"] < GOOGLE_TOKEN_REUSE_SECONDS:
            return cached["token"]
        if asyncio.iscoroutinefunction(access_token):
            token = await access_token()
        else:  # a plain function may block (gcloud takes seconds), so keep it off the event loop
            token = await asyncio.get_running_loop().run_in_executor(None, access_token)
        if asyncio.iscoroutine(token):
            token = await token
        cached["token"], cached["at"] = str(token), time.monotonic()
        return cached["token"]

    async def stream(text: str, call: Any) -> AsyncIterator[bytes]:
        body: Dict[str, Any] = {
            "input": {"text": text},
            "voice": {"languageCode": language},
            "audioConfig": {"audioEncoding": "ALAW" if call.codec == "PCMA" else "MULAW", "sampleRateHertz": 8000},
        }
        if voice:
            body["voice"]["name"] = voice
        _merge(body, options or {})
        headers = {"Content-Type": "application/json"}
        if access_token is None:
            headers["X-Goog-Api-Key"] = str(api_key)
        if project:
            headers["x-goog-user-project"] = project
        payload = json.dumps(body).encode("utf-8")
        raw = b""
        fresh = False
        while True:
            if access_token is not None:
                headers["Authorization"] = "Bearer " + await token_for(fresh)
            try:
                async for data in http_stream("POST", url, headers, payload, ssl=ssl):
                    raw += data
                break
            except VoiceServiceError as error:  # an expired token: fetch a new one and try once more
                if error.status != 401 or fresh or not callable(access_token):
                    raise
                fresh, raw = True, b""
        try:
            content = json.loads(raw.decode("utf-8")).get("audioContent") or ""
        except ValueError:
            raise VoiceServiceError(200, raw.decode("utf-8", "replace")) from None
        audio = _strip_wav(base64.b64decode(content))
        if audio:
            yield audio

    return _Tts(stream)


TYPECAST_TTS_URL = "https://api.typecast.ai/v1/text-to-speech/stream"
TYPECAST_STREAM_RATE = 32000  # the streaming endpoint's WAV is 16-bit mono at 32 kHz


def _wav_head(data: bytes, default_rate: int) -> Optional[Tuple[int, int]]:
    """``(sample_rate, offset of the samples)`` of a WAV stream's start, or None while more bytes are needed.

    Bytes without a WAV header are taken as 16-bit mono PCM at ``default_rate``.
    The data chunk's size is ignored: a stream announces an unknown length.
    """
    if len(data) < 12:
        return None if b"RIFF".startswith(data[:4]) else (default_rate, 0)
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return default_rate, 0
    rate, at = default_rate, 12
    while at + 8 <= len(data):
        kind, size = data[at : at + 4], int.from_bytes(data[at + 4 : at + 8], "little")
        if kind == b"data":
            return rate, at + 8
        if at + 8 + size > len(data):
            return None
        if kind == b"fmt " and size >= 16:
            tag, channels = int.from_bytes(data[at + 8 : at + 10], "little"), int.from_bytes(data[at + 10 : at + 12], "little")
            bits = int.from_bytes(data[at + 22 : at + 24], "little")
            if tag not in (1, 0xFFFE) or channels != 1 or bits != 16:
                raise VoiceServiceError(200, "unsupported WAV: format %d, %d channels, %d bits" % (tag, channels, bits))
            rate = int.from_bytes(data[at + 12 : at + 16], "little")
        at += 8 + size + (size & 1)
    return None


def typecast_tts(
    *,
    api_key: str,
    voice_id: str,
    model: str = "ssfm-v30",
    language: Optional[str] = None,
    prompt: Optional[Dict[str, Any]] = None,
    output: Optional[Dict[str, Any]] = None,
    options: Optional[Dict[str, Any]] = None,
    url: str = TYPECAST_TTS_URL,
    ssl: Any = None,
) -> _Tts:
    """Text-to-speech with Typecast, streamed and converted to the call's codec.

    ``voice_id`` is a Typecast voice (``tc_...``, or ``uc_...`` for a custom
    voice; list them with Typecast's ``GET /v3/voices``). ``language`` is an ISO 639-3
    code such as ``"kor"`` (detected when left out). ``prompt`` sets the
    emotion (``{"emotion_type": "preset", "emotion_preset": "happy"}`` or
    ``{"emotion_type": "smart"}``); ``output`` sets ``audio_pitch``,
    ``audio_tempo`` or ``target_lufs``. ``options`` is merged into the request.
    The 32 kHz WAV stream is resampled to 8 kHz G.711 as it arrives.
    """

    async def stream(text: str, call: Any) -> AsyncIterator[bytes]:
        from .voice import pcm16_to_alaw, pcm16_to_ulaw, resample_pcm16

        body: Dict[str, Any] = {"voice_id": voice_id, "text": text, "model": model}
        if language:
            body["language"] = language
        if prompt:
            body["prompt"] = dict(prompt)
        body["output"] = dict(output or {})
        _merge(body, options or {})
        body["output"]["audio_format"] = "wav"  # MP3 cannot be decoded without a dependency
        headers = {"X-API-KEY": api_key, "Content-Type": "application/json"}
        encode = pcm16_to_alaw if call.codec == "PCMA" else pcm16_to_ulaw
        rest, rate, group = b"", 0, 2
        async for data in http_stream("POST", url, headers, json.dumps(body).encode("utf-8"), ssl=ssl):
            rest += data
            if not rate:
                head = _wav_head(rest, TYPECAST_STREAM_RATE)
                if head is None:
                    continue
                rate, rest = head[0], rest[head[1] :]
                group = 2 * (rate // math.gcd(rate, 8000))  # whole groups of samples that make whole 8 kHz samples
            usable = len(rest) - len(rest) % group
            if usable:
                yield encode(resample_pcm16(rest[:usable], rate, 8000))
                rest = rest[usable:]
        if not rate and rest:  # a reply shorter than a WAV header
            head = _wav_head(rest, TYPECAST_STREAM_RATE)
            if head is not None:
                rate, rest = head[0], rest[head[1] :]
        if rate and len(rest) >= 2:
            yield encode(resample_pcm16(rest[: len(rest) & ~1], rate, 8000))

    return _Tts(stream)


# ---------------------------------------------------------------- the pipeline

_SENTENCE_END = re.compile(r"""[.!?]+["')\]]*\s+|[。！？]+|\n+""")


def _split_sentence(text: str, minimum: int = 12) -> Tuple[Optional[str], str]:
    """Cut the first complete sentence off ``text`` (None while there is none yet)."""
    for match in _SENTENCE_END.finditer(text):
        if match.end() >= minimum:
            return text[: match.end()].strip(), text[match.end() :]
    return None, text


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def _drop_unanswered_tool_calls(history: List[Dict[str, Any]]) -> None:
    """After an interruption: a reply whose tool calls did not all get results must not stay in the history."""
    for index in range(len(history) - 1, -1, -1):
        message = history[index]
        if message.get("role") == "tool":
            continue
        wanted = {tc["id"] for tc in message.get("tool_calls") or []}
        got = {m.get("tool_call_id") for m in history[index + 1 :]}
        if wanted and not wanted <= got:
            del history[index:]
        return


def pipeline(
    *,
    stt: Any,
    llm: Any,
    tts: Any,
    instructions: str,
    greeting: Optional[str] = None,
    tools: Optional[List[Any]] = None,
    hangup: bool = True,
    transfer_to: Optional[List[Any]] = None,
    on_event: Optional[Callable[[Any, Dict[str, Any]], Any]] = None,
    max_tool_rounds: int = 5,
    dtmf: bool = False,
    warm_transfer: bool = False,
    bridge_timeout: Optional[int] = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler assembled from speech-to-text, a text model and text-to-speech.

    ``greeting`` is spoken word for word. The caller can interrupt: speech stops
    and the model answers what was said. ``tools``, ``hangup`` and
    ``transfer_to`` work as in :func:`katcloud.voice.openai_realtime`.
    ``dtmf=True`` adds a ``send_dtmf`` tool that presses keypad keys. Keys the
    caller presses stop the current answer and reach the model as a user
    message (``(The caller pressed 1 on the keypad.)``).
    ``warm_transfer=True`` makes ``transfer_call`` a warm transfer: the model
    also writes a short ``summary`` for the staff member; when they answer,
    the summary is spoken to them alone (the caller hears hold music) and the
    caller is connected once it has played. If the staff member hangs up
    first, the caller comes back to the model. ``bridge_timeout`` (1-120 s,
    KAT's default 30) connects them anyway when the briefing takes longer.
    Once connected, ``on_event`` gets ``{"type": "transfer.bridged", "reason":
    "request" | "timeout"}`` and ``call.transfer_result`` says the same.
    ``on_event(call, event)`` receives ``{"type": "transcript" | "dtmf" |
    "speech" | "briefing" | "transfer.bridged" | "tool_call" | "error", ...}``.
    """
    if warm_transfer and bridge_timeout is not None:
        from .voice import check_bridge_timeout

        check_bridge_timeout(bridge_timeout)

    async def handler(call: Any) -> None:
        toolbox = Toolbox(call, tools, hangup, transfer_to, dtmf=dtmf, warm=warm_transfer, bridge_timeout=bridge_timeout)
        specs = toolbox.spoken_specs
        history: List[Dict[str, Any]] = [{"role": "system", "content": instructions}]
        session = await stt.connect(call)
        current: Dict[str, Any] = {"task": None}

        async def notify(event: Dict[str, Any]) -> None:
            if on_event is not None:
                result = on_event(call, event)
                if asyncio.iscoroutine(result):
                    await result

        trace = toolbox.trace
        timing: Dict[str, Any] = {"since": None, "span": None}

        async def speak(text: str, kind: str = "speech") -> None:
            if not text.strip():
                return
            await notify({"type": kind, "text": text})
            trace.debug("saying %r", text)
            async for audio in tts.stream(text, call):
                if timing["since"] is not None:
                    ms = int((time.monotonic() - timing["since"]) * 1000)
                    timing["since"] = None
                    trace.event("first audio", ms=ms)
                    if timing["span"] is not None:
                        timing["span"].set("first_audio_ms", ms)
                toolbox.heard_audio()
                await call.send_audio(audio)

        async def respond() -> None:
            with trace.span("katcloud.turn") as span:
                timing["span"] = span
                try:
                    await answer(span)
                finally:
                    timing["span"] = None

        async def answer(span: Any) -> None:
            said = ""
            rounds = 0
            try:
                for _ in range(max_tool_rounds + 1):
                    rounds += 1
                    span.set("model_requests", rounds)
                    said, buffer, tool_calls = "", "", []
                    async for kind, value in llm.stream(history, specs):
                        if kind == "text":
                            buffer += value
                            while True:
                                sentence, buffer = _split_sentence(buffer)
                                if sentence is None:
                                    break
                                await speak(sentence)
                                said += sentence + " "
                        elif kind == "tool_calls":
                            tool_calls = value
                    if buffer.strip():
                        await speak(buffer.strip())
                        said += buffer.strip()
                    message: Dict[str, Any] = {"role": "assistant", "content": said.strip() or None}
                    if tool_calls:
                        message["tool_calls"] = [
                            dict(
                                {"id": tc["id"], "type": "function", "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"}},
                                **({"extra_content": tc["extra_content"]} if tc.get("extra_content") else {}),
                            )
                            for tc in tool_calls
                        ]
                    history.append(message)
                    spoke, said = bool(said.strip()), ""
                    if not tool_calls:
                        break
                    quiet = True
                    for tc in tool_calls:
                        await notify({"type": "tool_call", "name": tc["name"], "arguments": tc["arguments"]})
                        if toolbox.is_action(tc["name"]) and not spoke:
                            await speak(last_words(tc["arguments"]))
                        output = await toolbox.run(tc["name"], tc["arguments"])
                        history.append({"role": "tool", "tool_call_id": tc["id"], "content": output})
                        quiet = quiet and not toolbox.wants_reply(tc["name"], output)
                    if toolbox.pending:
                        break  # hanging up or transferring: nothing more to say
                    if quiet:
                        break  # keys pressed: the phone menu speaks next
                await toolbox.turn_done()
            except asyncio.CancelledError:
                span.set("interrupted", True)
                trace.debug("interrupted")
                _drop_unanswered_tool_calls(history)
                if said.strip():  # keep what the caller actually heard
                    history.append({"role": "assistant", "content": said.strip()})
                raise
            except Exception as error:
                span.error(error)
                trace.event("turn failed", 30, error=repr(error))
                _drop_unanswered_tool_calls(history)
                await notify({"type": "error", "error": error})

        async def greet() -> None:
            try:
                await speak(greeting or "")
                history.append({"role": "assistant", "content": greeting})
            except asyncio.CancelledError:
                history.append({"role": "assistant", "content": greeting})
                raise
            except Exception as error:
                await notify({"type": "error", "error": error})

        async def brief() -> None:
            # Warm transfer answered: only the staff member hears this. Bridge once it has played.
            try:
                await speak(toolbox.summary, "briefing")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                await notify({"type": "error", "error": error})
            await toolbox.briefed()

        async def interrupt() -> None:
            task = current["task"]
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            current["task"] = None

        def start(coro: Any) -> None:
            current["task"] = asyncio.ensure_future(coro)

        async def phone_to_stt() -> None:
            async for event in call:
                if event.type == "media":
                    if event.payload and event.track != "agent":  # the staff member's words are not for the model
                        await session.send(event.audio)
                    continue
                if event.type == "transfer.bridged":
                    await notify({"type": "transfer.bridged", "reason": (event.data.get("transfer") or {}).get("reason")})
                result = await toolbox.phone_event(event)
                if result == "end":
                    return
                if result == "briefing":
                    await interrupt()
                    start(brief())
                elif result == "transfer_failed":
                    await interrupt()
                    history.append({"role": "user", "content": transfer_failed_note(event)})
                    start(respond())
                elif result == "dtmf" and toolbox.pending is None and not call.briefing:
                    trace.debug("key pressed")
                    await notify({"type": "dtmf", "digit": event.digit})
                    if current["task"] is not None and not current["task"].done():
                        await interrupt()  # a key press cuts the answer off, like speech does
                        await call.clear()
                    history.append({"role": "user", "content": key_pressed(event.digit)})
                    start(respond())

        async def stt_to_model() -> None:
            async for kind, value in session:
                if call.briefing:
                    continue  # the caller is on hold
                if kind == "speech_started":
                    if toolbox.pending is None:  # the caller talks over us: stop speaking
                        await interrupt()
                        await call.clear()
                elif kind == "transcript" and value:
                    trace.debug("heard %r", value)
                    timing["since"] = time.monotonic()
                    await notify({"type": "transcript", "text": value})
                    await interrupt()
                    history.append({"role": "user", "content": value})
                    start(respond())

        if greeting:
            start(greet())
        tasks = [asyncio.ensure_future(phone_to_stt()), asyncio.ensure_future(stt_to_model())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                error = t.exception()
                if error is not None and not isinstance(error, _ws.WebSocketClosed):
                    raise error
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await interrupt()
            toolbox.close()
            await session.close()

    return handler
