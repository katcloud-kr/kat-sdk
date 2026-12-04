"""pipeline(): speech-to-text + text model + text-to-speech against fake services. Loopback only."""
import asyncio
import json
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import _voice_pipeline, _ws, voice  # noqa: E402
from katcloud.voice import (  # noqa: E402
    MediaStreamServer,
    VoiceServiceError,
    deepgram_stt,
    elevenlabs_tts,
    openai_chat,
    openai_stt,
    openai_tts,
    pipeline,
)
from test_voice import START, dial, media, recv_json, run  # noqa: E402

PCM24 = struct.pack("<6h", 300, 300, 300, -600, -600, -600) * 80  # 160 samples at 8 kHz after conversion


def check_order(order_id: str) -> str:
    """Look up an order."""
    return "배송 완료"


class Services:
    """A fake HTTP server (chat completions + speech) and a fake speech-to-text WebSocket server."""

    def __init__(self, replies):
        self.replies = list(replies)  # one list of SSE deltas per model request
        self.chat = []  # request bodies
        self.speech = []  # (path, headers, body)
        self.stt_messages = []
        self.stt_ws = None
        self.stt_target = None
        self.stt_headers = None

    async def start(self):
        self.http = await asyncio.start_server(self._http, "127.0.0.1", 0)
        self.stt = await asyncio.start_server(self._stt, "127.0.0.1", 0)
        self.http_url = "http://127.0.0.1:%d" % self.http.sockets[0].getsockname()[1]
        self.stt_url = "ws://127.0.0.1:%d/listen" % self.stt.sockets[0].getsockname()[1]

    async def close(self):
        for server in (self.http, self.stt):
            server.close()
            await server.wait_closed()

    async def _http(self, reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            path = head[0].split(" ")[1]
            headers = dict(line.split(": ", 1) for line in head[1:] if ": " in line)
            body = json.loads(await reader.readexactly(int(headers["Content-Length"])))
            if path.endswith("/chat/completions"):
                self.chat.append(body)
                deltas = self.replies.pop(0)
                if deltas == "error":
                    writer.write(b"HTTP/1.1 429 Too Many\r\nContent-Length: 9\r\n\r\nslow down")
                else:
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                    for delta in deltas:
                        data = ("data: " + json.dumps({"choices": [{"delta": delta}]}) + "\n\n").encode()
                        writer.write(b"%x\r\n%s\r\n" % (len(data), data))
                        await writer.drain()
                    writer.write(b"c\r\ndata: [DONE]\r\n0\r\n\r\n")
            else:
                self.speech.append((path, headers, body))
                audio = PCM24 if "audio/speech" in path else b"\x55" * 160
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(audio) + audio)
            await writer.drain()
        finally:
            writer.close()

    async def _stt(self, reader, writer):
        self.stt_target, self.stt_headers = await _ws.read_request(reader)
        self.stt_ws = await _ws.accept(reader, writer, self.stt_headers)
        try:
            while True:
                raw = await self.stt_ws.recv()
                self.stt_messages.append(json.loads(raw) if isinstance(raw, str) else raw)
        except _ws.WebSocketClosed:
            pass

    async def heard(self, text):
        """The speech-to-text service reports what the caller said (OpenAI's event shape)."""
        event = {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}
        await self.stt_ws.send(json.dumps(event))


def tool_call(name, arguments, call_id="tc1"):
    return {"tool_calls": [{"index": 0, "id": call_id, "function": {"name": name, "arguments": arguments}}]}


async def scenario(replies, drive, **options):
    services = Services(replies)
    await services.start()
    events = []
    handler = pipeline(
        stt=openai_stt(api_key="k", url=services.stt_url),
        llm=openai_chat(api_key="k", base_url=services.http_url),
        tts=openai_tts(api_key="k", base_url=services.http_url),
        instructions="Be brief.",
        on_event=lambda call, event: events.append(event),
        **options,
    )
    errors = []
    async with MediaStreamServer(handler, host="127.0.0.1", port=0, on_error=errors.append) as server:
        ws = await dial(server)
        await ws.send(json.dumps(START))
        for _ in range(100):
            if services.stt_ws is not None:
                break
            await asyncio.sleep(0.02)
        out = await drive(ws, services)
    await services.close()
    assert not errors, errors
    return services, events, out


async def until_closed(ws):
    try:
        while True:
            await asyncio.wait_for(ws.recv(), 3)
    except _ws.WebSocketClosed as closed:
        return closed.code


class HelperTests(unittest.TestCase):
    def test_split_sentence(self):
        split = _voice_pipeline._split_sentence
        self.assertEqual(split("아주 길고 긴 문장입니다. 다음"), ("아주 길고 긴 문장입니다.", "다음"))
        self.assertEqual(split("값은 3.5 입니다"), (None, "값은 3.5 입니다"))  # a decimal point is not an end
        self.assertEqual(split("네. 잘 알겠습니다. 다음")[0], "네. 잘 알겠습니다.")  # short sentences are joined
        self.assertEqual(split("첫 번째 줄입니다 그리고\n둘째"), ("첫 번째 줄입니다 그리고", "둘째"))

    def test_drop_unanswered_tool_calls(self):
        history = [
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "x"},
        ]
        _voice_pipeline._drop_unanswered_tool_calls(history)
        self.assertEqual(history, [{"role": "user", "content": "q"}])


class PipelineTests(unittest.TestCase):
    def test_conversation_tools_and_hang_up(self):
        replies = [
            # arguments arrive in pieces
            [
                dict(tool_call("check_order", '{"order_'), tool_calls=[dict(tool_call("check_order", '{"order_')["tool_calls"][0], extra_content={"google": {"thought_signature": "sig"}})]),
                {"tool_calls": [{"index": 0, "function": {"arguments": 'id":"A1"}'}}]},
            ],
            [{"content": "주문하신 상품은 "}, {"content": "배송 완료입니다. 더 "}, {"content": "궁금한 점 있으세요?"}],
            [tool_call("hang_up", '{"message":"감사합니다. 안녕히 계세요."}', "tc2")],
        ]

        async def drive(ws, services):
            first = await recv_json(ws)  # the greeting, word for word
            await ws.send(json.dumps(media(b"\x11" * 160)))
            await services.heard("주문 A1 어디쯤이에요?")
            audio = [await recv_json(ws), await recv_json(ws)]  # two sentences
            await services.heard("됐어요, 끊어 주세요")
            goodbye = await recv_json(ws)
            mark = await recv_json(ws)
            await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": mark["mark"]}))
            return first, audio, goodbye, mark, await until_closed(ws)

        services, events, (first, audio, goodbye, mark, code) = run(
            scenario(replies, drive, greeting="안녕하세요, 가게입니다.", tools=[check_order])
        )
        self.assertEqual(first["event"], "media")
        self.assertEqual(len(voice.ulaw_to_pcm16(__import__("base64").b64decode(first["media"]["payload"]))), 320)
        self.assertEqual([m["event"] for m in audio + [goodbye]], ["media"] * 3)
        self.assertEqual((mark["mark"]["name"], code), ("katcloud:hang_up", 1000))
        # what was sent to be spoken, exactly
        self.assertEqual(
            [body["input"] for _, _, body in services.speech],
            ["안녕하세요, 가게입니다.", "주문하신 상품은 배송 완료입니다.", "더 궁금한 점 있으세요?", "감사합니다. 안녕히 계세요."],
        )
        self.assertEqual(services.speech[0][2]["response_format"], "pcm")
        # speech-to-text session: phone audio as it is
        setup = services.stt_messages[0]
        self.assertEqual(services.stt_target, "/listen?intent=transcription")
        self.assertEqual(setup["session"]["type"], "transcription")
        self.assertEqual(setup["session"]["audio"]["input"]["format"], {"type": "audio/pcmu"})
        self.assertEqual(services.stt_messages[1]["type"], "input_audio_buffer.append")
        # model requests: tools declared, history carried over, tool result fed back
        self.assertEqual([t["function"]["name"] for t in services.chat[0]["tools"]], ["check_order", "hang_up"])
        self.assertEqual(services.chat[0]["tools"][1]["function"]["parameters"]["required"], ["message"])
        self.assertEqual([m["role"] for m in services.chat[0]["messages"]], ["system", "assistant", "user"])
        self.assertEqual(services.chat[1]["messages"][-2]["tool_calls"][0]["function"]["arguments"], '{"order_id":"A1"}')
        self.assertEqual(services.chat[1]["messages"][-2]["tool_calls"][0]["extra_content"], {"google": {"thought_signature": "sig"}})
        self.assertEqual(services.chat[1]["messages"][-1], {"role": "tool", "tool_call_id": "tc1", "content": "배송 완료"})
        self.assertEqual(services.chat[2]["messages"][-1], {"role": "user", "content": "됐어요, 끊어 주세요"})
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds.count("transcript"), 2)
        self.assertEqual(kinds.count("tool_call"), 2)

    def test_caller_interrupts_and_model_errors(self):
        replies = [[{"content": "첫 번째 대답은 아주 길게 이어집니다. "}], "error", [{"content": "다시 말씀드리겠습니다."}]]

        async def drive(ws, services):
            await services.heard("질문")
            await recv_json(ws)
            await services.stt_ws.send(json.dumps({"type": "input_audio_buffer.speech_started"}))
            clear = await recv_json(ws)
            await services.heard("잠깐만요")  # the model request fails; the call goes on
            await asyncio.sleep(0.2)
            await services.heard("다시요")
            again = await recv_json(ws)
            await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))
            return clear, again, await until_closed(ws)

        services, events, (clear, again, code) = run(scenario(replies, drive, hangup=False))
        self.assertEqual(clear["event"], "clear")
        self.assertEqual(again["event"], "media")
        self.assertNotIn("tools", services.chat[0])
        errors = [e["error"] for e in events if e["type"] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], VoiceServiceError)
        self.assertEqual((errors[0].status, errors[0].body), (429, "slow down"))
        self.assertEqual(
            [m["content"] for m in services.chat[2]["messages"][1:]],
            ["질문", "첫 번째 대답은 아주 길게 이어집니다.", "잠깐만요", "다시요"],
        )


class OtherServicesTests(unittest.TestCase):
    def test_deepgram_stt_and_elevenlabs_tts(self):
        async def go():
            services = Services([[{"content": "네, 알겠습니다 고객님."}]])
            await services.start()
            handler = pipeline(
                stt=deepgram_stt(api_key="dg", url=services.stt_url),
                llm=openai_chat(api_key="k", base_url=services.http_url, model="m", options={"temperature": 0}),
                tts=elevenlabs_tts(api_key="el", voice_id="v 1", base_url=services.http_url + "/tts"),
                instructions="x",
                hangup=False,
            )
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                ws = await dial(server)
                await ws.send(json.dumps(START))
                await ws.send(json.dumps(media(b"\x11" * 160)))
                for _ in range(100):
                    if services.stt_messages:
                        break
                    await asyncio.sleep(0.02)
                result = {"type": "Results", "is_final": True, "channel": {"alternatives": [{"transcript": "주문"}]}}
                await services.stt_ws.send(json.dumps(result))
                await services.stt_ws.send(json.dumps(dict(result, speech_final=True, channel={"alternatives": [{"transcript": "확인요"}]})))
                out = await recv_json(ws)
                await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))
                await until_closed(ws)
            await services.close()
            return services, out

        services, out = run(go())
        self.assertTrue(services.stt_target.startswith("/listen?model=nova-3&encoding=mulaw&sample_rate=8000"))
        self.assertIn("language=ko", services.stt_target)
        self.assertEqual(services.stt_headers["authorization"], "Token dg")
        self.assertEqual(services.stt_messages[0], b"\x11" * 160)  # raw phone audio
        self.assertEqual(services.chat[0]["messages"][-1], {"role": "user", "content": "주문 확인요"})
        self.assertEqual((services.chat[0]["model"], services.chat[0]["temperature"]), ("m", 0))
        path, headers, body = services.speech[0]
        self.assertEqual(path, "/tts/v%201/stream?output_format=ulaw_8000")
        self.assertEqual(headers["xi-api-key"], "el")
        self.assertEqual(body, {"text": "네, 알겠습니다 고객님.", "model_id": "eleven_flash_v2_5"})
        self.assertEqual(out["media"]["payload"], __import__("base64").b64encode(b"\x55" * 160).decode())


if __name__ == "__main__":
    unittest.main()
