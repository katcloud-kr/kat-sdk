"""Warm transfer on the speech-to-speech connectors (OpenAI Realtime, Gemini Live, ElevenLabs, Deepgram).

Loopback only: a fake model server on one side, FakePhone on the other.
"""
import asyncio
import base64
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import _voice_tools, _ws  # noqa: E402
from katcloud.voice import (  # noqa: E402
    FakePhone,
    MediaStreamServer,
    deepgram_agent,
    elevenlabs_agent,
    gemini_live,
    openai_realtime,
)
from test_voice import run  # noqa: E402

STAFF = "01012345678"
SUMMARY = "김민수 고객님이 주문 A1 환불을 요청하십니다."
WARM_ARGS = {"message": "담당자에게 연결해 드릴게요.", "summary": SUMMARY}
DIRECT_ARGS = {"message": "담당자에게 연결해 드릴게요."}


def b64(data):
    return base64.b64encode(data).decode("ascii")


async def until(state, test, timeout=5):
    """Wait until a message from the SDK to the model matches."""
    for _ in range(int(timeout / 0.02)):
        for m in state["messages"]:
            if test(m):
                return m
        await asyncio.sleep(0.02)
    raise AssertionError("no matching message; got %r" % state["messages"])


class OpenAI:
    name = "openai_realtime"

    @staticmethod
    def make(url, **kw):
        return openai_realtime(api_key="k", instructions="x", url=url, hangup=False, transfer_to=[STAFF], **kw)

    @staticmethod
    async def ready(ws, state):
        await until(state, lambda m: m.get("type") == "session.update")

    @staticmethod
    def transfer_spec(state):
        return next(t for t in state["messages"][0]["session"]["tools"] if t["name"] == "transfer_call")

    @staticmethod
    async def transfer(ws, state, args):
        await ws.send(json.dumps({"type": "response.created"}))
        item = {"type": "function_call", "name": "transfer_call", "call_id": "fc1", "arguments": json.dumps(args)}
        await ws.send(json.dumps({"type": "response.output_item.done", "item": item}))
        await until(state, lambda m: m.get("item", {}).get("type") == "function_call_output")
        await ws.send(json.dumps({"type": "response.done"}))

    @staticmethod
    def asked_to_brief(m):
        response = m.get("response") or {}
        return m.get("type") == "response.create" and SUMMARY in (response.get("instructions") or "")

    @staticmethod
    async def speak(ws):
        await ws.send(json.dumps({"type": "response.created"}))
        await ws.send(json.dumps({"type": "response.output_audio.delta", "delta": b64(b"\x11" * 160)}))
        await ws.send(json.dumps({"type": "response.done"}))

    @staticmethod
    def caller_audio(m):
        return m.get("type") == "input_audio_buffer.append"

    @staticmethod
    def told(m, text):
        content = (m.get("item") or {}).get("content") or [{}]
        return m.get("type") == "conversation.item.create" and content[0].get("text") == text


class Gemini:
    name = "gemini_live"

    @staticmethod
    def make(url, **kw):
        return gemini_live(api_key="k", instructions="x", url=url, hangup=False, transfer_to=[STAFF], **kw)

    @staticmethod
    async def ready(ws, state):
        await until(state, lambda m: "setup" in m)
        await ws.send(json.dumps({"setupComplete": {}}))

    @staticmethod
    def transfer_spec(state):
        declared = state["messages"][0]["setup"]["tools"][0]["functionDeclarations"]
        return next(d for d in declared if d["name"] == "transfer_call")

    @staticmethod
    async def transfer(ws, state, args):
        call = {"functionCalls": [{"id": "c1", "name": "transfer_call", "args": args}]}
        await ws.send(json.dumps({"toolCall": call}))
        await until(state, lambda m: "toolResponse" in m)
        await ws.send(json.dumps({"serverContent": {"turnComplete": True}}))

    @staticmethod
    def asked_to_brief(m):
        turns = (m.get("clientContent") or {}).get("turns") or [{}]
        return SUMMARY in json.dumps(turns, ensure_ascii=False)

    @staticmethod
    async def speak(ws):
        part = {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": b64(b"\x00\x01" * 480)}}
        await ws.send(json.dumps({"serverContent": {"modelTurn": {"parts": [part]}}}))
        await ws.send(json.dumps({"serverContent": {"turnComplete": True}}))

    @staticmethod
    def caller_audio(m):
        return "realtimeInput" in m

    @staticmethod
    def told(m, text):
        turns = (m.get("clientContent") or {}).get("turns") or [{}]
        return (turns[0].get("parts") or [{}])[0].get("text") == text


class ElevenLabs:
    name = "elevenlabs_agent"

    @staticmethod
    def make(url, **kw):
        return elevenlabs_agent(agent_id="a", url=url, hangup=False, transfer_to=[STAFF], **kw)

    @staticmethod
    async def ready(ws, state):
        await until(state, lambda m: m.get("type") == "conversation_initiation_client_data")
        meta = {"user_input_audio_format": "ulaw_8000", "agent_output_audio_format": "ulaw_8000"}
        await ws.send(json.dumps({"type": "conversation_initiation_metadata", "conversation_initiation_metadata_event": meta}))

    transfer_spec = None  # the client tools are defined on the agent in ElevenLabs

    @staticmethod
    async def transfer(ws, state, args):
        tc = {"tool_name": "transfer_call", "tool_call_id": "t1", "parameters": args}
        await ws.send(json.dumps({"type": "client_tool_call", "client_tool_call": tc}))
        await until(state, lambda m: m.get("tool_call_id") == "t1")
        # no end-of-turn event: the transfer starts once the agent has been quiet for a moment

    @staticmethod
    def asked_to_brief(m):
        return m.get("type") == "user_message" and SUMMARY in (m.get("text") or "")

    @staticmethod
    async def speak(ws):
        await ws.send(json.dumps({"type": "audio", "audio_event": {"audio_base_64": b64(b"\x11" * 160)}}))

    @staticmethod
    def caller_audio(m):
        return "user_audio_chunk" in m

    @staticmethod
    def told(m, text):
        return m.get("type") == "user_message" and m.get("text") == text


class Deepgram:
    name = "deepgram_agent"

    @staticmethod
    def make(url, **kw):
        return deepgram_agent(api_key="k", instructions="x", url=url, hangup=False, transfer_to=[STAFF], **kw)

    @staticmethod
    async def ready(ws, state):
        await until(state, lambda m: m.get("type") == "Settings")
        await ws.send(json.dumps({"type": "SettingsApplied"}))

    @staticmethod
    def transfer_spec(state):
        return next(f for f in state["messages"][0]["agent"]["think"]["functions"] if f["name"] == "transfer_call")

    @staticmethod
    async def transfer(ws, state, args):
        await ws.send(json.dumps({"type": "ConversationText", "role": "assistant", "content": args["message"]}))
        fn = {"id": "f1", "name": "transfer_call", "arguments": json.dumps(args), "client_side": True}
        await ws.send(json.dumps({"type": "FunctionCallRequest", "functions": [fn]}))
        await until(state, lambda m: m.get("type") == "FunctionCallResponse")
        await ws.send(json.dumps({"type": "AgentAudioDone"}))

    @staticmethod
    def asked_to_brief(m):
        return m.get("type") == "InjectAgentMessage" and m.get("message") == SUMMARY

    @staticmethod
    async def speak(ws):
        await ws.send(json.dumps({"type": "ConversationText", "role": "assistant", "content": SUMMARY}))
        await ws.send(b"\x11" * 160)
        await ws.send(json.dumps({"type": "AgentAudioDone"}))

    @staticmethod
    def caller_audio(m):
        return "binary" in m

    @staticmethod
    def told(m, text):
        return m.get("type") == "InjectUserMessage" and m.get("content") == text


CONNECTORS = (OpenAI, Gemini, ElevenLabs, Deepgram)


async def call_with(connector, drive, **options):
    """A fake model server, a MediaStreamServer with the connector, and a FakePhone; ``drive`` plays both sides."""
    state = {"messages": []}
    connected: "asyncio.Future[_ws.WebSocket]" = asyncio.get_running_loop().create_future()

    async def serve(reader, writer):
        _, headers = await _ws.read_request(reader)
        ws = await _ws.accept(reader, writer, headers)
        connected.set_result(ws)
        try:
            while True:
                raw = await ws.recv()
                state["messages"].append(json.loads(raw) if isinstance(raw, str) else {"binary": len(raw)})
        except _ws.WebSocketClosed:
            pass

    fake = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = "ws://127.0.0.1:%d/model" % fake.sockets[0].getsockname()[1]
    errors = []
    try:
        async with MediaStreamServer(connector.make(url, **options), host="127.0.0.1", port=0, on_error=errors.append) as server:
            async with FakePhone(server) as phone:
                ws = await asyncio.wait_for(connected, 5)
                await connector.ready(ws, state)
                await phone.send_audio(b"\xff" * 160, realtime=False)  # the caller talks to the model
                await until(state, connector.caller_audio)
                out = await drive(phone, ws, state)
    finally:
        fake.close()
        await fake.wait_closed()
    assert not errors, errors
    return state, out


def heard(connector, state):
    return sum(1 for m in state["messages"] if connector.caller_audio(m))


class RealtimeWarmTransferTests(unittest.TestCase):
    def test_brief_then_bridge(self):
        for connector in CONNECTORS:
            with self.subTest(connector.name):

                async def drive(phone, ws, state, connector=connector):
                    await connector.transfer(ws, state, WARM_ARGS)
                    transfer = await phone.wait_for("transfer")
                    before = heard(connector, state)
                    await phone.answer_transfer(STAFF, warm=True, bridge_timeout=40)
                    await phone.send_audio(b"\x02" * 320, realtime=False, track="agent")  # "네, 말씀하세요"
                    await phone.send_audio(b"\x03" * 160, realtime=False)  # the caller is on hold
                    await until(state, connector.asked_to_brief)
                    await connector.speak(ws)
                    bridge = await phone.wait_for("transfer.bridge")
                    await asyncio.sleep(0.1)
                    staff_frames = heard(connector, state) - before
                    await phone.bridged()
                    return transfer, bridge, staff_frames, list(phone.messages)

                state, (transfer, bridge, staff_frames, messages) = run(
                    call_with(connector, drive, warm_transfer=True, bridge_timeout=40)
                )
                self.assertEqual(
                    transfer["transfer"],
                    {"targets": [{"number": STAFF}], "onFail": "resume", "mode": "warm", "bridgeTimeoutSec": 40},
                )
                self.assertEqual(set(bridge), {"event", "streamSid"})
                marks = [m["mark"]["name"] for m in messages if m["event"] == "mark"]
                self.assertEqual(marks, ["katcloud:transfer_call", "katcloud:bridge"])
                after = [m["event"] for m in messages[messages.index(transfer) + 1 :]]
                self.assertIn("media", after)  # the briefing, heard by the staff member
                self.assertLess(after.index("media"), after.index("mark"))
                self.assertEqual(staff_frames, 0)  # neither the staff member nor the caller on hold reach the model
                if connector.transfer_spec:
                    self.assertIn("summary", connector.transfer_spec(state)["parameters"]["required"])

    def test_no_summary_is_a_direct_transfer(self):
        for connector in CONNECTORS:
            with self.subTest(connector.name):

                async def drive(phone, ws, state, connector=connector):
                    await connector.transfer(ws, state, DIRECT_ARGS)
                    transfer = await phone.wait_for("transfer")
                    await phone.answer_transfer(STAFF)  # a direct transfer: the stream ends
                    await asyncio.sleep(0.1)
                    return transfer

                state, transfer = run(call_with(connector, drive, warm_transfer=True))
                self.assertEqual(transfer["transfer"], {"targets": [{"number": STAFF}], "onFail": "resume"})
                self.assertFalse([m for m in state["messages"] if connector.asked_to_brief(m)])

    def test_staff_hangs_up_before_bridge(self):
        for connector in CONNECTORS:
            with self.subTest(connector.name):

                async def drive(phone, ws, state, connector=connector):
                    await connector.transfer(ws, state, WARM_ARGS)
                    await phone.wait_for("transfer")
                    await phone.answer_transfer(STAFF, warm=True)
                    await until(state, connector.asked_to_brief)
                    await phone.send_event("transfer.failed", {"reason": "AGENT_HANGUP", "mode": "warm", "resumed": True})
                    await until(state, lambda m: connector.told(m, _voice_tools.WARM_AGENT_HANGUP))
                    await connector.speak(ws)  # the model tells the caller
                    await asyncio.sleep(0.2)
                    before = heard(connector, state)
                    await phone.send_audio(b"\x04" * 160, realtime=False)  # the caller talks to the model again
                    await until(state, lambda m: heard(connector, state) > before)
                    return list(phone.events)

                _, sent = run(call_with(connector, drive, warm_transfer=True))
                self.assertNotIn("transfer.bridge", sent)
                self.assertIn("clear", sent)  # what was left of the briefing is not played to the caller

    def test_bridge_timeout_range(self):
        for connector in CONNECTORS:
            with self.subTest(connector.name):
                for bad in (0, 121, 2.5):
                    with self.assertRaises(ValueError):
                        connector.make("ws://127.0.0.1:1/model", warm_transfer=True, bridge_timeout=bad)
                connector.make("ws://127.0.0.1:1/model", warm_transfer=True, bridge_timeout=120)

    def test_off_by_default(self):
        for connector in (OpenAI, Gemini):
            with self.subTest(connector.name):

                async def drive(phone, ws, state, connector=connector):
                    return None

                state, _ = run(call_with(connector, drive))
                self.assertEqual(connector.transfer_spec(state).get("parameters", {}).get("properties") or {}, {})


if __name__ == "__main__":
    unittest.main()
