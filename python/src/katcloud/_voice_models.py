"""Call handlers that connect a KAT Cloud call to hosted speech-to-speech services.

Imported by :mod:`katcloud.voice`; use the names from there.
"""

import asyncio
import base64
import json
import time
import urllib.request
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import _ws
from ._voice_tools import Toolbox, briefing_note, key_pressed, last_words, transfer_failed_note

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


async def _run(model_ws: "_ws.WebSocket", *coros: Awaitable[Any], toolbox: Any = None) -> None:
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
        if toolbox is not None:
            toolbox.close()
        await model_ws.close(1000)


def _check_warm(warm_transfer: bool, bridge_timeout: Optional[int]) -> None:
    if warm_transfer and bridge_timeout is not None:
        from .voice import check_bridge_timeout

        check_bridge_timeout(bridge_timeout)


def _for_model(call: Any, event: Any) -> bool:
    """Caller audio to pass to the model: not the staff member's words, and nothing while they are being briefed."""
    return bool(event.payload) and event.track != "agent" and not call.briefing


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
    hangup: bool = True,
    transfer_to: Optional[List[Any]] = None,
    tools: Optional[List[Any]] = None,
    dtmf: bool = False,
    warm_transfer: bool = False,
    bridge_timeout: Optional[int] = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler that connects the caller to a Google Gemini Live model.

    The caller's audio is sent as 16-bit PCM at 8 kHz and the model's 24 kHz
    speech is converted back to the call's codec. ``setup`` is merged into the
    ``setup`` message (tools, transcription, voice activity settings).

    ``tools``, ``hangup``, ``transfer_to`` and ``dtmf`` work as in
    :func:`katcloud.voice.openai_realtime`: your own functions the model may
    call, a ``hang_up`` tool (on by default), a ``transfer_call`` tool and a
    ``send_dtmf`` tool. Keys the caller presses reach the model as text.
    ``warm_transfer`` and ``bridge_timeout`` work as in ``openai_realtime``:
    the model is asked to say its summary to the staff member alone (Gemini
    cannot be given words to speak verbatim), and the caller is connected once
    that turn has played.
    """
    _check_warm(warm_transfer, bridge_timeout)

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
        toolbox = Toolbox(call, tools, hangup, transfer_to, dtmf=dtmf, warm=warm_transfer, bridge_timeout=bridge_timeout)
        brief = {"v": False}  # the briefing turn was asked for and has not ended yet
        if toolbox.specs:
            declarations = []
            for spec in toolbox.specs:
                if not spec["parameters"].get("properties"):
                    spec = {"name": spec["name"], "description": spec["description"]}
                declarations.append(spec)
            config["tools"] = list(config.get("tools") or []) + [{"functionDeclarations": declarations}]

        async def say(text: str) -> None:
            turn = {"role": "user", "parts": [{"text": text}]}
            await model_ws.send(_dumps({"clientContent": {"turns": [turn], "turnComplete": True}}))

        async def answer(fc: Dict[str, Any]) -> None:
            output = await toolbox.run(fc["name"], fc.get("args"))
            reply = {"id": fc.get("id"), "name": fc["name"], "response": {"result": output}}
            await model_ws.send(_dumps({"toolResponse": {"functionResponses": [reply]}}))

        async def phone_to_model() -> None:
            async for event in call:
                if event.type != "media":
                    result = await toolbox.phone_event(event)
                    if result == "end":
                        return
                    if result == "briefing":
                        # Only the staff member hears the model now. Bridge once this turn has played.
                        brief["v"] = True
                        await say(briefing_note(toolbox.summary))
                    elif result == "transfer_failed":
                        brief["v"] = False
                        await say(transfer_failed_note(event))
                    elif result == "dtmf" and not call.briefing:
                        await say(key_pressed(event.digit))
                elif _for_model(call, event):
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
                        toolbox.heard_audio()
                        await call.send_pcm16(base64.b64decode(data), 24000)
                for fc in (event.get("toolCall") or {}).get("functionCalls") or []:
                    if toolbox.knows(fc.get("name")):
                        if toolbox.is_action(fc["name"]):
                            await answer(fc)
                        else:
                            toolbox.spawn(answer(fc))
                if content.get("turnComplete"):
                    await toolbox.turn_done()
                    if brief["v"]:
                        brief["v"] = False
                        await toolbox.briefed()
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
                await say("Greet the caller by saying exactly: " + greeting)
        except _ws.WebSocketClosed:
            await model_ws.close(1000)
            return
        except BaseException:
            await model_ws.close(1000)
            raise
        await _run(model_ws, phone_to_model(), model_to_phone(), toolbox=toolbox)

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
    hangup: bool = True,
    transfer_to: Optional[List[Any]] = None,
    tools: Optional[List[Any]] = None,
    dtmf: bool = False,
    warm_transfer: bool = False,
    bridge_timeout: Optional[int] = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler that connects the caller to an ElevenLabs agent.

    ``api_key`` is needed for private agents (a signed address is requested for
    each call). ``instructions`` and ``greeting`` override the agent's prompt
    and first message when the agent allows overrides. ``init`` is merged into
    the ``conversation_initiation_client_data`` message (dynamic variables, …).

    The audio formats are the ones set on the agent. ``ulaw_8000`` on both
    sides passes phone audio straight through; PCM formats are converted.

    ``tools``: handlers for the agent's *client tools*. The tools themselves
    (name, description, parameters) are defined on the agent in ElevenLabs;
    here a function with the same name runs them. ``hang_up`` and
    ``transfer_call`` (with ``transfer_to``) are handled the same way when the
    agent has client tools with those names. When the agent ends the
    conversation itself, the call is hung up after its last words have played.
    ``dtmf=True`` runs a client tool named ``send_dtmf`` (argument ``digits``)
    that presses keypad keys; add that client tool to the agent. Keys the
    caller presses are sent to the agent as a user message.

    ``warm_transfer=True``: a warm transfer, as in ``openai_realtime``. Give the
    agent's ``transfer_call`` client tool a ``summary`` parameter (a short
    briefing for the staff member). When the staff member answers, the agent
    is asked by a user message to say the summary to them alone; once its
    speech has stopped for 1.5 s, the caller is connected.
    """
    _check_warm(warm_transfer, bridge_timeout)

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
        toolbox = Toolbox(
            call, tools, hangup, transfer_to, quiet_seconds=1.5, dtmf=dtmf, warm=warm_transfer, bridge_timeout=bridge_timeout
        )
        agent_left = {"v": False}

        async def answer(tc: Dict[str, Any]) -> None:
            output = await toolbox.run(tc["tool_name"], tc.get("parameters"))
            reply = {"type": "client_tool_result", "tool_call_id": tc.get("tool_call_id"), "result": output}
            reply["is_error"] = output.startswith("error:")
            await model_ws.send(_dumps(reply))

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
                if event.type == "media" and agent_left["v"]:
                    continue  # only waiting for the agent's last words to play
                if event.type == "media" and _for_model(call, event) and ready.is_set():
                    chunk = to_model(event.audio)
                    await model_ws.send(_dumps({"user_audio_chunk": base64.b64encode(chunk).decode("ascii")}))
                elif event.type != "media":
                    result = await toolbox.phone_event(event)
                    if result == "end":
                        return
                    if result == "briefing":
                        # Only the staff member hears the agent now. It reports no end of turn: bridge once it is quiet.
                        since = time.monotonic()
                        await model_ws.send(_dumps({"type": "user_message", "text": briefing_note(toolbox.summary)}))
                        toolbox.spawn(toolbox.briefed_when_quiet(since))
                    elif result == "transfer_failed":
                        await model_ws.send(_dumps({"type": "user_message", "text": transfer_failed_note(event)}))
                    elif result == "dtmf" and ready.is_set() and not agent_left["v"] and not call.briefing:
                        await model_ws.send(_dumps({"type": "user_message", "text": key_pressed(event.digit)}))

        async def model_to_phone() -> None:
            while True:
                try:
                    event = _loads(await model_ws.recv())
                except _ws.WebSocketClosed:
                    if not ready.is_set() or call.ended:
                        raise
                    # The agent ended the conversation: hang up once its last words have played.
                    if "hang_up" not in toolbox.actions:
                        toolbox.actions.append("hang_up")
                    agent_left["v"] = True
                    toolbox.pending = "hang_up"
                    await toolbox.turn_done()
                    await asyncio.sleep(15)
                    raise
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
                        toolbox.heard_audio()
                        await to_phone(payload)
                elif kind == "interruption":
                    await call.clear()
                elif kind == "client_tool_call":
                    tc = event.get("client_tool_call") or {}
                    if toolbox.knows(tc.get("tool_name")):
                        if toolbox.is_action(tc["tool_name"]):
                            await answer(tc)
                        else:
                            toolbox.spawn(answer(tc))
                elif kind == "ping":
                    await model_ws.send(
                        _dumps({"type": "pong", "event_id": (event.get("ping_event") or {}).get("event_id")})
                    )
                await _notify(on_event, call, event)

        try:
            await model_ws.send(_dumps(first))
        except _ws.WebSocketClosed:
            return
        await _run(model_ws, phone_to_model(), model_to_phone(), toolbox=toolbox)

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
    hangup: bool = True,
    transfer_to: Optional[List[Any]] = None,
    tools: Optional[List[Any]] = None,
    dtmf: bool = False,
    warm_transfer: bool = False,
    bridge_timeout: Optional[int] = None,
) -> Callable[[Any], Awaitable[None]]:
    """A call handler that connects the caller to a Deepgram Voice Agent.

    Phone audio passes straight through (G.711, 8 kHz). ``listen``, ``think``
    and ``speak`` are the provider objects of the ``Settings`` message, for
    example ``think={"type": "open_ai", "model": "gpt-4o-mini"}``; ``settings``
    is merged into the whole message.

    ``tools``, ``hangup``, ``transfer_to`` and ``dtmf`` work as in
    :func:`katcloud.voice.openai_realtime`: your own functions the model may
    call, a ``hang_up`` tool (on by default), a ``transfer_call`` tool and a
    ``send_dtmf`` tool. Keys the caller presses reach the agent as text.
    ``warm_transfer`` and ``bridge_timeout`` work as in ``openai_realtime``:
    the agent speaks the summary word for word (``InjectAgentMessage``) to the
    staff member alone, and the caller is connected once it has played.
    """
    _check_warm(warm_transfer, bridge_timeout)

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
        toolbox = Toolbox(call, tools, hangup, transfer_to, dtmf=dtmf, warm=warm_transfer, bridge_timeout=bridge_timeout)
        if toolbox.specs:
            # The think model is a text model: hang_up / transfer_call carry the last words (see pipeline).
            config["agent"]["think"]["functions"] = toolbox.spoken_specs
        if settings:
            _merge(config, settings)
        ready = asyncio.Event()
        # spoke: the agent said something since the caller's last words.
        # goodbye: the last words the SDK asked the agent to say, until they have been spoken.
        # briefing: the summary was given to the agent to say to the staff member, until it has been spoken.
        turn: Dict[str, Any] = {"spoke": False, "goodbye": None, "speaking": False, "briefing": False}

        async def answer(fc: Dict[str, Any]) -> None:
            output = await toolbox.run(fc["name"], fc.get("arguments"))
            reply = {"type": "FunctionCallResponse", "id": fc.get("id"), "name": fc["name"], "content": output}
            await model_ws.send(_dumps(reply))

        async def act(fc: Dict[str, Any]) -> None:
            words = last_words(fc.get("arguments"))
            if words and not turn["spoke"]:
                # The model called hang_up / transfer_call without a word: have the agent say them first.
                # The action waits for the AgentAudioDone that follows these words.
                turn.update(goodbye=words, speaking=False)
                toolbox.trace.event("saying the last words")
                await model_ws.send(_dumps({"type": "InjectAgentMessage", "message": words}))
            await answer(fc)

        async def phone_to_model() -> None:
            async for event in call:
                if event.type == "media":
                    if _for_model(call, event) and ready.is_set():
                        await model_ws.send(event.audio)
                    continue
                result = await toolbox.phone_event(event)
                if result == "end":
                    return
                if result == "briefing":
                    # Only the staff member hears the agent now: it says the summary word for word, then we bridge.
                    turn["briefing"] = True
                    await model_ws.send(_dumps({"type": "InjectAgentMessage", "message": toolbox.summary}))
                elif result == "transfer_failed":
                    turn["briefing"] = False
                    await model_ws.send(_dumps({"type": "InjectUserMessage", "content": transfer_failed_note(event)}))
                elif result == "dtmf" and ready.is_set() and not call.briefing:
                    await model_ws.send(_dumps({"type": "InjectUserMessage", "content": key_pressed(event.digit)}))

        async def model_to_phone() -> None:
            while True:
                raw = await model_ws.recv()
                if isinstance(raw, (bytes, bytearray)):
                    toolbox.heard_audio()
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
                elif kind == "ConversationText":
                    if event.get("role") == "user":
                        turn["spoke"] = False
                    elif event.get("role") == "assistant":
                        turn["spoke"] = True
                        if turn["goodbye"] and str(event.get("content") or "").strip() == turn["goodbye"]:
                            turn["speaking"] = True
                elif kind == "FunctionCallRequest":
                    for fc in event.get("functions") or []:
                        if fc.get("client_side", True) and toolbox.knows(fc.get("name")):
                            if toolbox.is_action(fc["name"]):
                                await act(fc)
                            else:
                                toolbox.spawn(answer(fc))
                elif kind == "InjectionRefused" and turn["briefing"]:
                    # The agent would not say the summary: connect the caller without a briefing.
                    toolbox.trace.event("briefing refused", 30)
                    turn["briefing"] = False
                    await toolbox.briefed()
                elif kind == "AgentAudioDone" and turn["briefing"]:
                    turn["briefing"] = False
                    await toolbox.briefed()
                elif kind == "InjectionRefused":
                    if turn["goodbye"]:
                        # Not said: act after the next turn ends, or once the line has been quiet for a while.
                        toolbox.trace.event("last words refused", 30)
                        turn.update(goodbye=None, speaking=False)
                elif kind == "AgentAudioDone":
                    if turn["goodbye"] and not turn["speaking"]:
                        pass  # the end of an earlier answer: wait for the last words
                    else:
                        turn.update(goodbye=None, speaking=False)
                        await toolbox.turn_done()
                await _notify(on_event, call, event)

        async def keep_alive() -> None:
            while True:
                await asyncio.sleep(keep_alive_seconds)
                await model_ws.send(_dumps({"type": "KeepAlive"}))

        try:
            await model_ws.send(_dumps(config))
        except _ws.WebSocketClosed:
            return
        await _run(model_ws, phone_to_model(), model_to_phone(), keep_alive(), toolbox=toolbox)

    return handler
