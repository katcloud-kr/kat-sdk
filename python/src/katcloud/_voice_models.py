"""Call handlers that connect a KAT Cloud call to hosted speech-to-speech services.

Imported by :mod:`katcloud.voice`; use the names from there.
"""

import asyncio
import base64
import json
import urllib.request
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import _ws

GEMINI_LIVE_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
ELEVENLABS_URL = "wss://api.elevenlabs.io/v1/convai/conversation"
ELEVENLABS_SIGNED_URL = "https://api.elevenlabs.io/v1/convai/conversation/get-signed-url"
DEEPGRAM_AGENT_URL = "wss://agent.deepgram.com/v1/agent/converse"


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def _dumps(message: Dict[str, Any]) -> str:
    return json.dumps(message, separators=(",", ":"))


def _loads(raw: Any) -> Optional[Dict[str, Any]]:
    """Parse a JSON frame (text or binary). None when it is not a JSON object."""
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).decode("utf-8")
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


async def _notify(on_event: Any, call: Any, event: Dict[str, Any]) -> None:
    if on_event is not None:
        result = on_event(call, event)
        if asyncio.iscoroutine(result):
            await result


async def _run(model_ws: "_ws.WebSocket", *coros: Awaitable[Any]) -> None:
    """Run the pumps until the first one ends, then stop the rest and close the model socket."""
    tasks: List["asyncio.Future[Any]"] = [asyncio.ensure_future(c) for c in coros]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            error = t.exception()
            if error is not None and not isinstance(error, _ws.WebSocketClosed):
                raise error
    finally:
        for t in tasks:
            t.cancel()
        await model_ws.close(1000)


def _g711_to_pcm(call: Any, data: bytes) -> bytes:
    from .voice import alaw_to_pcm16, ulaw_to_pcm16

    return alaw_to_pcm16(data) if call.codec == "PCMA" else ulaw_to_pcm16(data)


# ---------------------------------------------------------------- Gemini Live


def gemini_live(
    *,
    api_key: str,
    instructions: str,
    model: str = "gemini-4-live",
    voice: Optional[str] = None,
    greeting: Optional[str] = None,
    setup: Optional[Dict[str, Any]] = None,
    url: str = GEMINI_LIVE_URL,
    on_event: Optional[Callable[[Any, Dict[str, Any]], Any]] = None,
    ssl: Any = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler that connects the caller to a Google Gemini Live model.

    The caller's audio is sent as 16-bit PCM at 8 kHz and the model's 24 kHz
    speech is converted back to the call's codec. ``setup`` is merged into the
    ``setup`` message (tools, transcription, voice activity settings).
    """

    async def handler(call: Any) -> None:
        model_ws = await _ws.connect("%s%skey=%s" % (url, "&" if "?" in url else "?", api_key), ssl=ssl)
        config: Dict[str, Any] = {
            "model": model if model.startswith("models/") else "models/" + model,
            "generationConfig": {"responseModalities": ["AUDIO"]},
            "systemInstruction": {"parts": [{"text": instructions}]},
        }
        if voice:
            config["generationConfig"]["speechConfig"] = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}
        if setup:
            _merge(config, setup)

        async def phone_to_model() -> None:
            async for event in call:
                if event.type == "media" and event.payload:
                    pcm = _g711_to_pcm(call, event.audio)
                    await model_ws.send(
                        _dumps(
                            {
                                "realtimeInput": {
                                    "audio": {
                                        "data": base64.b64encode(pcm).decode("ascii"),
                                        "mimeType": "audio/pcm;rate=8000",
                                    }
                                }
                            }
                        )
                    )
                elif event.type == "stop":
                    return

        async def model_to_phone() -> None:
            while True:
                event = _loads(await model_ws.recv())
                if event is None:
                    continue
                content = event.get("serverContent") or {}
                if content.get("interrupted"):
                    await call.clear()
                for part in (content.get("modelTurn") or {}).get("parts") or []:
                    data = (part.get("inlineData") or {}).get("data")
                    if data:
                        await call.send_pcm16(base64.b64decode(data), 24000)
                await _notify(on_event, call, event)

        try:
            await model_ws.send(_dumps({"setup": config}))
            while True:  # nothing else may be sent before setupComplete
                event = _loads(await model_ws.recv())
                if event is not None:
                    await _notify(on_event, call, event)
                    if "setupComplete" in event:
                        break
            if greeting:
                await model_ws.send(
                    _dumps(
                        {
                            "clientContent": {
                                "turns": [
                                    {
                                        "role": "user",
                                        "parts": [{"text": "Greet the caller by saying exactly: " + greeting}],
                                    }
                                ],
                                "turnComplete": True,
                            }
                        }
                    )
                )
        except _ws.WebSocketClosed:
            await model_ws.close(1000)
            return
        except BaseException:
            await model_ws.close(1000)
            raise
        await _run(model_ws, phone_to_model(), model_to_phone())

    return handler


# ---------------------------------------------------------------- ElevenLabs Agents


def _fetch_signed_url(endpoint: str, agent_id: str, api_key: str) -> str:
    request = urllib.request.Request(
        "%s?agent_id=%s" % (endpoint, urllib.request.quote(agent_id, safe="")),
        headers={"xi-api-key": api_key, "User-Agent": "katcloud-sdk"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))["signed_url"]


def _rate(fmt: str) -> int:
    try:
        return int(fmt.rsplit("_", 1)[1])
    except (IndexError, ValueError):
        return 16000


def elevenlabs_agent(
    *,
    agent_id: str,
    api_key: Optional[str] = None,
    instructions: Optional[str] = None,
    greeting: Optional[str] = None,
    init: Optional[Dict[str, Any]] = None,
    url: str = ELEVENLABS_URL,
    signed_url_endpoint: str = ELEVENLABS_SIGNED_URL,
    on_event: Optional[Callable[[Any, Dict[str, Any]], Any]] = None,
    ssl: Any = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler that connects the caller to an ElevenLabs agent.

    ``api_key`` is needed for private agents (a signed address is requested for
    each call). ``instructions`` and ``greeting`` override the agent's prompt
    and first message when the agent allows overrides. ``init`` is merged into
    the ``conversation_initiation_client_data`` message (dynamic variables, …).

    The audio formats are the ones set on the agent. ``ulaw_8000`` on both
    sides passes phone audio straight through; PCM formats are converted.
    """

    async def handler(call: Any) -> None:
        from .voice import pcm16_to_ulaw, resample_pcm16, ulaw_to_pcm16

        if api_key:
            loop = asyncio.get_running_loop()
            target = await loop.run_in_executor(None, _fetch_signed_url, signed_url_endpoint, agent_id, api_key)
        else:
            target = "%s%sagent_id=%s" % (url, "&" if "?" in url else "?", agent_id)
        model_ws = await _ws.connect(target, ssl=ssl)
        first: Dict[str, Any] = {"type": "conversation_initiation_client_data"}
        agent_override: Dict[str, Any] = {}
        if instructions:
            agent_override["prompt"] = {"prompt": instructions}
        if greeting:
            agent_override["first_message"] = greeting
        if agent_override:
            first["conversation_config_override"] = {"agent": agent_override}
        if init:
            _merge(first, init)
        formats = {"in": "pcm_16000", "out": "pcm_16000"}
        ready = asyncio.Event()

        def to_model(data: bytes) -> bytes:
            fmt = formats["in"]
            if fmt == "ulaw_8000":
                return data if call.codec == "PCMU" else pcm16_to_ulaw(_g711_to_pcm(call, data))
            return resample_pcm16(_g711_to_pcm(call, data), 8000, _rate(fmt))

        async def to_phone(payload: str) -> None:
            fmt = formats["out"]
            if fmt == "ulaw_8000":
                if call.codec == "PCMU":
                    await call.send_audio_base64(payload)
                else:
                    await call.send_pcm16(ulaw_to_pcm16(base64.b64decode(payload)))
            else:
                await call.send_pcm16(base64.b64decode(payload), _rate(fmt))

        async def phone_to_model() -> None:
            async for event in call:
                if event.type == "media" and event.payload and ready.is_set():
                    chunk = to_model(event.audio)
                    await model_ws.send(_dumps({"user_audio_chunk": base64.b64encode(chunk).decode("ascii")}))
                elif event.type == "stop":
                    return

        async def model_to_phone() -> None:
            while True:
                event = _loads(await model_ws.recv())
                if event is None:
                    continue
                kind = event.get("type")
                if kind == "conversation_initiation_metadata":
                    meta = event.get("conversation_initiation_metadata_event") or {}
                    formats["in"] = meta.get("user_input_audio_format") or formats["in"]
                    formats["out"] = meta.get("agent_output_audio_format") or formats["out"]
                    ready.set()
                elif kind == "audio":
                    payload = (event.get("audio_event") or {}).get("audio_base_64")
                    if payload:
                        await to_phone(payload)
                elif kind == "interruption":
                    await call.clear()
                elif kind == "ping":
                    await model_ws.send(
                        _dumps({"type": "pong", "event_id": (event.get("ping_event") or {}).get("event_id")})
                    )
                await _notify(on_event, call, event)

        try:
            await model_ws.send(_dumps(first))
        except _ws.WebSocketClosed:
            return
        await _run(model_ws, phone_to_model(), model_to_phone())

    return handler


# ---------------------------------------------------------------- Deepgram Voice Agent


def deepgram_agent(
    *,
    api_key: str,
    instructions: str,
    greeting: Optional[str] = None,
    listen: Optional[Dict[str, Any]] = None,
    think: Optional[Dict[str, Any]] = None,
    speak: Optional[Dict[str, Any]] = None,
    settings: Optional[Dict[str, Any]] = None,
    url: str = DEEPGRAM_AGENT_URL,
    keep_alive_seconds: float = 5.0,
    on_event: Optional[Callable[[Any, Dict[str, Any]], Any]] = None,
    ssl: Any = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler that connects the caller to a Deepgram Voice Agent.

    Phone audio passes straight through (G.711, 8 kHz). ``listen``, ``think``
    and ``speak`` are the provider objects of the ``Settings`` message, for
    example ``think={"type": "open_ai", "model": "gpt-4o-mini"}``; ``settings``
    is merged into the whole message.
    """

    async def handler(call: Any) -> None:
        encoding = "alaw" if call.codec == "PCMA" else "mulaw"
        model_ws = await _ws.connect(url, headers={"Authorization": "Token " + api_key}, ssl=ssl)
        config: Dict[str, Any] = {
            "type": "Settings",
            "audio": {
                "input": {"encoding": encoding, "sample_rate": 8000},
                "output": {"encoding": encoding, "sample_rate": 8000, "container": "none"},
            },
            "agent": {
                "listen": {"provider": listen or {"type": "deepgram", "model": "nova-3"}},
                "think": {"provider": think or {"type": "open_ai", "model": "gpt-4o-mini"}, "prompt": instructions},
                "speak": {"provider": speak or {"type": "deepgram", "model": "aura-2-thalia-en"}},
            },
        }
        if greeting:
            config["agent"]["greeting"] = greeting
        if settings:
            _merge(config, settings)
        ready = asyncio.Event()

        async def phone_to_model() -> None:
            async for event in call:
                if event.type == "media" and event.payload and ready.is_set():
                    await model_ws.send(event.audio)
                elif event.type == "stop":
                    return

        async def model_to_phone() -> None:
            while True:
                raw = await model_ws.recv()
                if isinstance(raw, (bytes, bytearray)):
                    await call.send_audio(bytes(raw))
                    continue
                event = _loads(raw)
                if event is None:
                    continue
                kind = event.get("type")
                if kind == "SettingsApplied":
                    ready.set()
                elif kind == "UserStartedSpeaking":
                    await call.clear()
                await _notify(on_event, call, event)

        async def keep_alive() -> None:
            while True:
                await asyncio.sleep(keep_alive_seconds)
                await model_ws.send(_dumps({"type": "KeepAlive"}))

        try:
            await model_ws.send(_dumps(config))
        except _ws.WebSocketClosed:
            return
        await _run(model_ws, phone_to_model(), model_to_phone(), keep_alive())

    return handler
