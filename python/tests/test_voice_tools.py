"""Tools (your own functions, hang-up, transfer) on every voice model connector. Loopback only."""
import asyncio
import json
import os
import sys
import unittest
from typing import List, Optional

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import _voice_tools, _ws  # noqa: E402
from katcloud.voice import (  # noqa: E402
    MediaStreamServer,
    deepgram_agent,
    elevenlabs_agent,
    gemini_live,
    openai_realtime,
    tool,
)
from test_voice import START, b64, dial, media, recv_json, run  # noqa: E402

seen = {}


async def check_order(order_id: str, detail: bool = False) -> dict:
    """Look up an order."""
    await asyncio.sleep(0.05)
    return {"order": order_id, "status": "배송 완료"}


def who(call) -> str:
    """Who is calling."""
    seen["caller"] = call.from_number
    return call.from_number


def broken():
    raise RuntimeError("db down")


async def bridge(model_fn, make_handler, drive, binary_ok=False):
    """A fake model server + a media stream server; ``drive(ws)`` plays the phone side."""
    state = {"messages": []}

    async def serve(reader, writer):
        _, headers = await _ws.read_request(reader)
        ws = await _ws.accept(reader, writer, headers)
        state["ws"] = ws

        async def read():
            try:
                while True:
                    raw = await ws.recv()
                    if isinstance(raw, str):
                        state["messages"].append(json.loads(raw))
            except _ws.WebSocketClosed:
                pass

        reader_task = asyncio.ensure_future(read())
        try:
            await model_fn(ws, state)
            await reader_task
        except _ws.WebSocketClosed:
            pass

    fake = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = fake.sockets[0].getsockname()[1]
    async with MediaStreamServer(make_handler("ws://127.0.0.1:%d/model" % port), host="127.0.0.1", port=0) as server:
        ws = await dial(server)
        await ws.send(json.dumps(START))
        out = await drive(ws, state)
    fake.close()
    await fake.wait_closed()
    return state, out


async def until(state, test, timeout=3):
    """Wait until a message from the SDK to the model matches."""
    for _ in range(int(timeout / 0.02)):
        for m in state["messages"]:
            if test(m):
                return m
        await asyncio.sleep(0.02)
    raise AssertionError("no matching message; got %r" % state["messages"])


async def hung_up_after_mark(ws):
    """The SDK sends the hang-up mark; once the phone reports it as played, the SDK closes the call."""
    while True:
        msg = await recv_json(ws)
        if msg["event"] == "mark":
            break
    await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": msg["mark"]}))
    try:
        while True:
            await asyncio.wait_for(ws.recv(), 3)
    except _ws.WebSocketClosed as closed:
        return msg["mark"]["name"], closed.code


class DescribeTests(unittest.TestCase):
    def test_schema_from_signature(self):
        spec = _voice_tools.describe(check_order)
        self.assertEqual((spec["name"], spec["description"]), ("check_order", "Look up an order."))
        self.assertEqual(
            spec["parameters"],
            {
                "type": "object",
                "properties": {"order_id": {"type": "string"}, "detail": {"type": "boolean"}},
                "required": ["order_id"],
            },
        )

    def test_types_decorator_and_dict(self):
        @tool(name="find", description="Find things.")
        def f(tags: List[str], limit: Optional[int] = None, call=None):
            return None

        spec = _voice_tools.describe(f)
        self.assertEqual((spec["name"], spec["description"], spec["wants_call"]), ("find", "Find things.", True))
        self.assertEqual(
            spec["parameters"]["properties"],
            {"tags": {"type": "array", "items": {"type": "string"}}, "limit": {"type": "integer"}},
        )
        spec = _voice_tools.describe({"name": "x", "handler": lambda: 1})
        self.assertEqual(spec["parameters"], {"type": "object", "properties": {}})
        with self.assertRaises(ValueError):
            _voice_tools.describe({"name": "x"})


class OpenAITests(unittest.TestCase):
    def test_own_tools(self):
        async def model(ws, state):
            await until(state, lambda m: m["type"] == "input_audio_buffer.append")
            await ws.send(json.dumps({"type": "response.created"}))
            for i, (name, args) in enumerate((("check_order", '{"order_id":"A1"}'), ("who", ""), ("broken", "{}"))):
                item = {"type": "function_call", "name": name, "call_id": "fc_%d" % i, "arguments": args}
                await ws.send(json.dumps({"type": "response.output_item.done", "item": item}))
            await asyncio.sleep(0.2)  # the slow tool finishes while the response is still running
            await ws.send(json.dumps({"type": "response.done"}))

        async def drive(ws, state):
            await ws.send(json.dumps(media(b"\x22" * 160)))
            await until(state, lambda m: m["type"] == "response.create")
            await asyncio.sleep(0.1)
            await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))

        state, _ = run(
            bridge(
                model,
                lambda url: openai_realtime(api_key="k", instructions="x", url=url, tools=[check_order, who, broken]),
                drive,
            )
        )
        tools = state["messages"][0]["session"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["check_order", "who", "broken", "hang_up"])
        self.assertEqual(tools[0]["type"], "function")
        outputs = {m["item"]["call_id"]: m["item"]["output"] for m in state["messages"] if m["type"] == "conversation.item.create"}
        self.assertEqual(json.loads(outputs["fc_0"]), {"order": "A1", "status": "배송 완료"})
        self.assertEqual(outputs["fc_1"], "01012345678")
        self.assertEqual(outputs["fc_2"], "error: db down")
        self.assertEqual(seen["caller"], "01012345678")
        kinds = [m["type"] for m in state["messages"]]
        # every result is followed by a request to speak, and only after the running response ended
        self.assertEqual(kinds.count("response.create"), 3)
        self.assertGreater(kinds.index("response.create"), max(i for i, k in enumerate(kinds) if k == "conversation.item.create") - 3)


class GeminiTests(unittest.TestCase):
    def test_tools_and_hang_up(self):
        async def model(ws, state):
            await until(state, lambda m: "setup" in m)
            await ws.send(json.dumps({"setupComplete": {}}))
            await until(state, lambda m: "realtimeInput" in m)
            call = {"functionCalls": [{"id": "c1", "name": "check_order", "args": {"order_id": "A1"}}]}
            await ws.send(json.dumps({"toolCall": call}))
            await until(state, lambda m: "toolResponse" in m)
            await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "c2", "name": "hang_up", "args": {}}]}}))
            await until(state, lambda m: m.get("toolResponse", {}).get("functionResponses", [{}])[0].get("id") == "c2")
            await ws.send(json.dumps({"serverContent": {"turnComplete": True}}))

        async def drive(ws, state):
            await ws.send(json.dumps(media(b"\xff" * 160)))
            return await hung_up_after_mark(ws)

        state, out = run(
            bridge(model, lambda url: gemini_live(api_key="k", instructions="x", url=url, tools=[check_order]), drive)
        )
        declared = state["messages"][0]["setup"]["tools"][0]["functionDeclarations"]
        self.assertEqual([d["name"] for d in declared], ["check_order", "hang_up"])
        self.assertNotIn("parameters", declared[1])  # no empty schema for tools without arguments
        responses = [m["toolResponse"]["functionResponses"][0] for m in state["messages"] if "toolResponse" in m]
        self.assertEqual(responses[0]["name"], "check_order")
        self.assertEqual(json.loads(responses[0]["response"]["result"])["order"], "A1")
        self.assertEqual(responses[1], {"id": "c2", "name": "hang_up", "response": {"result": "ok"}})
        self.assertEqual(out, ("katcloud:hang_up", 1000))


class DeepgramTests(unittest.TestCase):
    def test_tools_and_transfer(self):
        async def model(ws, state):
            await until(state, lambda m: m.get("type") == "Settings")
            await ws.send(json.dumps({"type": "SettingsApplied"}))
            fns = [
                {"id": "f1", "name": "check_order", "arguments": '{"order_id":"A1"}', "client_side": True},
                {"id": "f2", "name": "server_thing", "arguments": "{}", "client_side": False},
                {"id": "f3", "name": "transfer_call", "arguments": "{}", "client_side": True},
            ]
            await ws.send(json.dumps({"type": "FunctionCallRequest", "functions": fns}))
            await until(state, lambda m: m.get("id") == "f3")
            await ws.send(json.dumps({"type": "AgentAudioDone"}))

        async def drive(ws, state):
            mark = await recv_json(ws)
            await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": mark["mark"]}))
            transfer = await recv_json(ws)
            failed = {"event": "transfer.failed", "streamSid": "MZ1", "transfer": {"reason": "NO_TARGET_ANSWERED"}}
            await ws.send(json.dumps(failed))
            await until(state, lambda m: m.get("type") == "InjectUserMessage")
            await until(state, lambda m: m.get("id") == "f1")
            await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))
            return mark, transfer

        state, (mark, transfer) = run(
            bridge(
                model,
                lambda url: deepgram_agent(
                    api_key="k", instructions="x", url=url, tools=[check_order], transfer_to=["01011112222"]
                ),
                drive,
            )
        )
        functions = state["messages"][0]["agent"]["think"]["functions"]
        self.assertEqual([f["name"] for f in functions], ["check_order", "hang_up", "transfer_call"])
        replies = {m["id"]: m for m in state["messages"] if m.get("type") == "FunctionCallResponse"}
        self.assertEqual(sorted(replies), ["f1", "f3"])  # the server-side function is left alone
        self.assertEqual(json.loads(replies["f1"]["content"])["status"], "배송 완료")
        self.assertEqual(mark["mark"]["name"], "katcloud:transfer_call")
        self.assertEqual(transfer["transfer"], {"targets": [{"number": "01011112222"}], "onFail": "resume"})
        # the think model is a text model: the built-in actions carry the last words
        self.assertEqual(functions[1]["parameters"]["required"], ["message"])
        self.assertEqual(functions[0]["parameters"]["required"], ["order_id"])

    def _hang_up(self, spoke_first):
        """The model calls hang_up after the caller's words; ``spoke_first``: the agent already answered."""

        async def model(ws, state):
            await until(state, lambda m: m.get("type") == "Settings")
            await ws.send(json.dumps({"type": "SettingsApplied"}))
            await ws.send(json.dumps({"type": "ConversationText", "role": "assistant", "content": "Hello."}))
            await ws.send(json.dumps({"type": "ConversationText", "role": "user", "content": "Please hang up now."}))
            if spoke_first:
                await ws.send(json.dumps({"type": "ConversationText", "role": "assistant", "content": "Bye now."}))
            fn = {"id": "h1", "name": "hang_up", "arguments": '{"message":"Goodbye!"}', "client_side": True}
            await ws.send(json.dumps({"type": "FunctionCallRequest", "functions": [fn]}))
            await until(state, lambda m: m.get("id") == "h1")
            state["first_done"] = len(state["messages"])
            await ws.send(json.dumps({"type": "AgentAudioDone"}))  # the end of an earlier answer
            await asyncio.sleep(0.2)
            state["mark_early"] = state.get("mark_seen", False)
            if not spoke_first:
                await ws.send(json.dumps({"type": "AgentStartedSpeaking"}))
                await ws.send(json.dumps({"type": "ConversationText", "role": "assistant", "content": "Goodbye!"}))
                await ws.send(b"\xff" * 160)
                await ws.send(json.dumps({"type": "AgentAudioDone"}))

        async def drive(ws, state):
            while True:
                msg = await recv_json(ws)
                if msg["event"] == "mark":
                    break
            state["mark_seen"] = True
            await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": msg["mark"]}))
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), 3)
            except _ws.WebSocketClosed as closed:
                return msg["mark"]["name"], closed.code

        return run(bridge(model, lambda url: deepgram_agent(api_key="k", instructions="x", url=url), drive))

    def test_hang_up_without_words_says_them_first(self):
        state, out = self._hang_up(spoke_first=False)
        kinds = [m.get("type") for m in state["messages"]]
        self.assertEqual(state["messages"][kinds.index("InjectAgentMessage")], {"type": "InjectAgentMessage", "message": "Goodbye!"})
        self.assertLess(kinds.index("InjectAgentMessage"), kinds.index("FunctionCallResponse"))
        self.assertFalse(state["mark_early"])  # not after the AgentAudioDone of an earlier answer
        self.assertEqual(out, ("katcloud:hang_up", 1000))

    def test_hang_up_after_words_says_nothing_more(self):
        state, out = self._hang_up(spoke_first=True)
        self.assertNotIn("InjectAgentMessage", [m.get("type") for m in state["messages"]])
        self.assertEqual(out, ("katcloud:hang_up", 1000))

    def test_refused_last_words(self):
        async def model(ws, state):
            await until(state, lambda m: m.get("type") == "Settings")
            await ws.send(json.dumps({"type": "SettingsApplied"}))
            fn = {"id": "h1", "name": "hang_up", "arguments": '{"message":"Goodbye!"}', "client_side": True}
            await ws.send(json.dumps({"type": "FunctionCallRequest", "functions": [fn]}))
            await until(state, lambda m: m.get("type") == "InjectAgentMessage")
            await ws.send(json.dumps({"type": "InjectionRefused"}))
            await ws.send(json.dumps({"type": "AgentAudioDone"}))

        async def drive(ws, state):
            return await hung_up_after_mark(ws)

        _, out = run(bridge(model, lambda url: deepgram_agent(api_key="k", instructions="x", url=url), drive))
        self.assertEqual(out, ("katcloud:hang_up", 1000))


class ElevenLabsTests(unittest.TestCase):
    def test_client_tools_and_agent_ending_the_call(self):
        async def model(ws, state):
            await until(state, lambda m: m.get("type") == "conversation_initiation_client_data")
            meta = {"user_input_audio_format": "ulaw_8000", "agent_output_audio_format": "ulaw_8000"}
            await ws.send(json.dumps({"type": "conversation_initiation_metadata", "conversation_initiation_metadata_event": meta}))
            tc = {"tool_name": "check_order", "tool_call_id": "t1", "parameters": {"order_id": "A1"}}
            await ws.send(json.dumps({"type": "client_tool_call", "client_tool_call": tc}))
            tc = {"tool_name": "broken", "tool_call_id": "t2", "parameters": {}}
            await ws.send(json.dumps({"type": "client_tool_call", "client_tool_call": tc}))
            await until(state, lambda m: m.get("tool_call_id") == "t1")
            await ws.send(json.dumps({"type": "audio", "audio_event": {"audio_base_64": b64(b"\x33" * 160)}}))
            await ws.close(1000)  # the agent's own "end call"

        async def drive(ws, state):
            while (await recv_json(ws))["event"] != "mark":
                pass
            await ws.send(json.dumps(media(bytes([255]) * 160)))  # the caller's audio keeps coming meanwhile
            await asyncio.sleep(0.1)
            await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": {"name": "katcloud:hang_up"}}))
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), 3)
            except _ws.WebSocketClosed as closed:
                return "katcloud:hang_up", closed.code

        state, out = run(
            bridge(model, lambda url: elevenlabs_agent(agent_id="a", url=url, tools=[check_order, broken]), drive)
        )
        results = {m["tool_call_id"]: m for m in state["messages"] if m.get("type") == "client_tool_result"}
        self.assertEqual(json.loads(results["t1"]["result"])["order"], "A1")
        self.assertFalse(results["t1"]["is_error"])
        self.assertEqual((results["t2"]["result"], results["t2"]["is_error"]), ("error: db down", True))
        self.assertEqual(out, ("katcloud:hang_up", 1000))


if __name__ == "__main__":
    unittest.main()
