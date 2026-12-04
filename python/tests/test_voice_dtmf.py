"""Keypad keys: the send_dtmf tool and caller key presses, on every connector. Loopback only, driven by FakePhone."""
import asyncio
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
    openai_chat,
    openai_realtime,
    openai_stt,
    openai_tts,
    pipeline,
)
from test_voice import run  # noqa: E402
from test_voice_pipeline import Services, tool_call  # noqa: E402
from test_voice_tools import until  # noqa: E402

PRESSED = "(The caller pressed 3 on the keypad.)"


async def phone_bridge(model_fn, make_handler, drive, direction="outbound"):
    """A fake model server + a media stream server; ``drive(phone, state)`` plays the phone side with FakePhone."""
    state = {"messages": []}

    async def serve(reader, writer):
        _, headers = await _ws.read_request(reader)
        ws = await _ws.accept(reader, writer, headers)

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
    errors = []
    handler = make_handler("ws://127.0.0.1:%d/model" % port)
    async with MediaStreamServer(handler, host="127.0.0.1", port=0, on_error=errors.append) as server:
        async with FakePhone(server, direction=direction) as phone:
            out = await drive(phone, state)
    fake.close()
    await fake.wait_closed()
    assert not errors, errors
    return state, out


def calls(name, args, call_id):
    return {"type": "function_call", "name": name, "call_id": call_id, "arguments": args}


class DigitsTests(unittest.TestCase):
    def test_check_digits(self):
        self.assertEqual(_voice_tools.check_digits(" 12 34# "), "1234#")
        self.assertEqual(_voice_tools.check_digits("1,,2*"), "1,,2*")
        self.assertEqual(_voice_tools.check_digits(5), "5")
        for bad in ("", ",", "12a", "1" * 21, None):
            with self.assertRaises(ValueError):
                _voice_tools.check_digits(bad)


class OpenAITests(unittest.TestCase):
    def test_send_dtmf_and_caller_keys(self):
        async def model(ws, state):
            await until(state, lambda m: m["type"] == "session.update")
            await ws.send(json.dumps({"type": "response.created"}))
            item = calls("send_dtmf", '{"digits":"1,2#"}', "d1")
            await ws.send(json.dumps({"type": "response.output_item.done", "item": item}))
            item = calls("send_dtmf", '{"digits":"9x"}', "d2")
            await ws.send(json.dumps({"type": "response.output_item.done", "item": item}))
            await until(state, lambda m: m.get("item", {}).get("call_id") == "d1")
            await ws.send(json.dumps({"type": "response.done"}))
            await until(state, lambda m: m.get("item", {}).get("role") == "user")
            await ws.send(json.dumps({"type": "response.created"}))  # the answer to the key press
            await asyncio.sleep(0.3)
            await ws.send(json.dumps({"type": "response.done"}))

        async def drive(phone, state):
            await phone.wait_for(lambda m: m["event"] == "dtmf" and m["dtmf"]["digit"] == "#")
            await until(state, lambda m: m.get("item", {}).get("call_id") == "d2")
            await phone.press("3")
            await until(state, lambda m: m["type"] == "response.cancel" or m.get("item", {}).get("role") == "user")
            await asyncio.sleep(0.5)

        state, _ = run(
            phone_bridge(
                model,
                lambda url: openai_realtime(api_key="k", instructions="x", url=url, dtmf=True, hangup=False),
                drive,
            )
        )
        tools = state["messages"][0]["session"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["send_dtmf"])
        self.assertEqual(tools[0]["parameters"]["required"], ["digits"])
        outputs = {
            m["item"]["call_id"]: m["item"]["output"]
            for m in state["messages"]
            if m["type"] == "conversation.item.create" and m["item"]["type"] == "function_call_output"
        }
        self.assertEqual(outputs["d1"], "pressed 1,2#")
        self.assertTrue(outputs["d2"].startswith("error: only 0-9"))
        kinds = [m["type"] for m in state["messages"]]
        # a bad request gets one follow-up (to correct it), good key presses none; the caller's key gets one
        self.assertEqual(kinds.count("response.create"), 2)
        texts = [m["item"]["content"][0]["text"] for m in state["messages"] if m.get("item", {}).get("role") == "user"]
        self.assertEqual(texts, [PRESSED])

    def test_off_by_default(self):
        async def model(ws, state):
            await until(state, lambda m: m["type"] == "session.update")
            await ws.send(json.dumps({"type": "response.output_item.done", "item": calls("send_dtmf", '{"digits":"1"}', "d1")}))
            await asyncio.sleep(0.2)

        async def drive(phone, state):
            await asyncio.sleep(0.3)
            return phone.dtmf

        state, pressed = run(
            phone_bridge(model, lambda url: openai_realtime(api_key="k", instructions="x", url=url, hangup=False), drive)
        )
        self.assertNotIn("tools", state["messages"][0]["session"])
        self.assertEqual(pressed, "")
        self.assertFalse([m for m in state["messages"] if m["type"] == "conversation.item.create"])


class OtherModelTests(unittest.TestCase):
    def test_gemini(self):
        async def model(ws, state):
            await until(state, lambda m: "setup" in m)
            await ws.send(json.dumps({"setupComplete": {}}))
            await ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "c1", "name": "send_dtmf", "args": {"digits": "0"}}]}}))
            await until(state, lambda m: "toolResponse" in m)

        async def drive(phone, state):
            await phone.wait_for("dtmf")
            await phone.press("3")
            await until(state, lambda m: "clientContent" in m)
            return phone.dtmf

        state, pressed = run(
            phone_bridge(model, lambda url: gemini_live(api_key="k", instructions="x", url=url, dtmf=True), drive)
        )
        declared = state["messages"][0]["setup"]["tools"][0]["functionDeclarations"]
        self.assertEqual([d["name"] for d in declared], ["hang_up", "send_dtmf"])
        self.assertEqual(pressed, "0")
        response = next(m for m in state["messages"] if "toolResponse" in m)["toolResponse"]["functionResponses"][0]
        self.assertEqual(response["response"], {"result": "pressed 0"})
        turn = next(m for m in state["messages"] if "clientContent" in m)["clientContent"]
        self.assertEqual(turn, {"turns": [{"role": "user", "parts": [{"text": PRESSED}]}], "turnComplete": True})

    def test_deepgram(self):
        async def model(ws, state):
            await until(state, lambda m: m.get("type") == "Settings")
            await ws.send(json.dumps({"type": "SettingsApplied"}))
            fn = {"id": "f1", "name": "send_dtmf", "arguments": '{"digits":"*7"}', "client_side": True}
            await ws.send(json.dumps({"type": "FunctionCallRequest", "functions": [fn]}))
            await until(state, lambda m: m.get("type") == "InjectUserMessage")

        async def drive(phone, state):
            await phone.wait_for(lambda m: m["event"] == "dtmf" and m["dtmf"]["digit"] == "7")
            await phone.press("3")
            await until(state, lambda m: m.get("type") == "InjectUserMessage")
            return phone.dtmf

        state, pressed = run(
            phone_bridge(
                model, lambda url: deepgram_agent(api_key="k", instructions="x", url=url, dtmf=True, hangup=False), drive
            )
        )
        self.assertEqual([f["name"] for f in state["messages"][0]["agent"]["think"]["functions"]], ["send_dtmf"])
        self.assertEqual(pressed, "*7")
        reply = next(m for m in state["messages"] if m.get("type") == "FunctionCallResponse")
        self.assertEqual(reply["content"], "pressed *7")
        self.assertEqual(next(m for m in state["messages"] if m.get("type") == "InjectUserMessage")["content"], PRESSED)

    def test_elevenlabs(self):
        async def model(ws, state):
            await until(state, lambda m: m.get("type") == "conversation_initiation_client_data")
            meta = {"user_input_audio_format": "ulaw_8000", "agent_output_audio_format": "ulaw_8000"}
            await ws.send(json.dumps({"type": "conversation_initiation_metadata", "conversation_initiation_metadata_event": meta}))
            tc = {"tool_name": "send_dtmf", "tool_call_id": "t1", "parameters": {"digits": "5"}}
            await ws.send(json.dumps({"type": "client_tool_call", "client_tool_call": tc}))
            await until(state, lambda m: m.get("type") == "user_message")

        async def drive(phone, state):
            await phone.wait_for("dtmf")
            await phone.press("3")
            await until(state, lambda m: m.get("type") == "user_message")
            return phone.dtmf

        state, pressed = run(
            phone_bridge(model, lambda url: elevenlabs_agent(agent_id="a", url=url, dtmf=True), drive)
        )
        self.assertEqual(pressed, "5")
        result = next(m for m in state["messages"] if m.get("type") == "client_tool_result")
        self.assertEqual((result["result"], result["is_error"]), ("pressed 5", False))
        self.assertEqual(next(m for m in state["messages"] if m.get("type") == "user_message")["text"], PRESSED)


class PipelineTests(unittest.TestCase):
    def test_send_dtmf_and_caller_keys(self):
        replies = [
            [tool_call("send_dtmf", '{"digits":"2"}')],  # after pressing, no new request: the menu talks next
            [{"content": "3번을 누르셨네요, 확인했습니다."}],
        ]

        async def go():
            services = Services(replies)
            await services.start()
            events = []
            handler = pipeline(
                stt=openai_stt(api_key="k", url=services.stt_url),
                llm=openai_chat(api_key="k", base_url=services.http_url),
                tts=openai_tts(api_key="k", base_url=services.http_url),
                instructions="x",
                hangup=False,
                dtmf=True,
                on_event=lambda call, event: events.append(event),
            )
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                async with FakePhone(server, direction="outbound") as phone:
                    await phone.silence(0.1, realtime=False)
                    for _ in range(100):
                        if services.stt_ws is not None:
                            break
                        await asyncio.sleep(0.02)
                    await services.heard("원하시는 메뉴를 누르세요. 상담원은 2번.")
                    await phone.wait_for("dtmf")
                    await asyncio.sleep(0.2)
                    await phone.press("3")
                    await phone.wait_for_audio(0.02)
                    pressed = phone.dtmf
            await services.close()
            return services, events, pressed

        services, events, pressed = run(go())
        self.assertEqual(pressed, "2")
        self.assertEqual(len(services.chat), 2)
        self.assertEqual(services.chat[0]["tools"][0]["function"]["name"], "send_dtmf")
        history = services.chat[1]["messages"]
        self.assertEqual(history[-2], {"role": "tool", "tool_call_id": "tc1", "content": "pressed 2"})
        self.assertEqual(history[-1], {"role": "user", "content": PRESSED})
        self.assertIn({"type": "dtmf", "digit": "3"}, events)


if __name__ == "__main__":
    unittest.main()
