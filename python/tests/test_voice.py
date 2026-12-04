"""katcloud.voice: codecs, the media stream server and the realtime bridge. Loopback only."""
import asyncio
import base64
import json
import os
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud import _ws, compute_signature  # noqa: E402
from katcloud import voice  # noqa: E402
from katcloud.voice import MediaStreamServer, openai_realtime  # noqa: E402

SECRET = "whsec_test"
START = {
    "event": "start",
    "sequenceNumber": "1",
    "streamSid": "MZ1",
    "start": {
        "streamId": "MZ1",
        "callId": "call-1",
        "accountId": "KAT7",
        "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1},
        "customParameters": {"customerId": "c-1"},
        "direction": "inbound",
        "from": "01012345678",
        "to": "07012345678",
    },
}


def b64(data):
    return base64.b64encode(data).decode("ascii")


def media(data, seq=2):
    return {"event": "media", "sequenceNumber": str(seq), "streamSid": "MZ1", "media": {"track": "inbound", "payload": b64(data)}}


async def dial(server, headers=None, path="/"):
    ws = await _ws.connect("ws://127.0.0.1:%d%s" % (server.port, path), headers=headers)
    await ws.send(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
    return ws


async def recv_json(ws, timeout=3):
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 15))


class CodecTests(unittest.TestCase):
    def test_ulaw_known_values(self):
        self.assertEqual(voice.ulaw_to_pcm16(b"\xff"), struct.pack("<h", 0))
        self.assertEqual(voice.ulaw_to_pcm16(b"\x00"), struct.pack("<h", -32124))
        self.assertEqual(voice.ulaw_to_pcm16(b"\x80"), struct.pack("<h", 32124))
        self.assertEqual(voice.pcm16_to_ulaw(struct.pack("<h", 0)), b"\xff")

    def test_alaw_known_values(self):
        self.assertEqual(voice.alaw_to_pcm16(b"\xd5"), struct.pack("<h", 8))
        self.assertEqual(voice.alaw_to_pcm16(b"\x55"), struct.pack("<h", -8))
        self.assertEqual(voice.alaw_to_pcm16(b"\xaa"), struct.pack("<h", 32256))

    def test_round_trip(self):
        every = bytes(range(256))
        self.assertEqual(voice.pcm16_to_alaw(voice.alaw_to_pcm16(every)), every)
        back = voice.pcm16_to_ulaw(voice.ulaw_to_pcm16(every))
        for i in range(256):
            if i != 0x7F:  # negative zero has the same value as 0xFF
                self.assertEqual(back[i], i)

    def test_encode_is_close(self):
        for value in (-30000, -1234, -5, 5, 999, 20000):
            pcm = struct.pack("<h", value)
            for enc, dec in ((voice.pcm16_to_ulaw, voice.ulaw_to_pcm16), (voice.pcm16_to_alaw, voice.alaw_to_pcm16)):
                (got,) = struct.unpack("<h", dec(enc(pcm)))
                self.assertLess(abs(got - value), max(16, abs(value) * 0.07), (value, got))

    def test_resample(self):
        pcm = struct.pack("<4h", 0, 100, 200, 300)
        self.assertEqual(len(voice.resample_pcm16(pcm, 8000, 16000)), 16)
        self.assertEqual(len(voice.resample_pcm16(pcm * 6, 24000, 8000)), 16)
        self.assertEqual(voice.resample_pcm16(pcm, 8000, 8000), pcm)
        up = struct.unpack("<8h", voice.resample_pcm16(pcm, 8000, 16000))
        self.assertEqual(up[:4], (0, 50, 100, 150))


class ServerTests(unittest.TestCase):
    def test_echo_and_controls(self):
        seen = {}

        async def handle(call):
            seen["call"] = call
            async for event in call:
                if event.type == "media":
                    await call.send_audio(event.audio)
                    await call.mark("m1")
                elif event.type == "dtmf":
                    seen["digit"] = event.digit
                    await call.clear()
                    await call.send_dtmf("9#")
                    await call.transfer("01011112222", {"number": "0212345678", "timeoutSec": 20}, on_fail="resume")
                elif event.type == "stop":
                    seen["stopped"] = True

        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0) as server:
                ws = await dial(server)
                await ws.send(json.dumps(START))
                await ws.send(json.dumps(media(b"\x7f" * 160)))
                out = [await recv_json(ws), await recv_json(ws)]
                await ws.send(json.dumps({"event": "dtmf", "streamSid": "MZ1", "dtmf": {"digit": "1"}}))
                out += [await recv_json(ws) for _ in range(4)]
                await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {"callId": "call-1"}}))
                with self.assertRaises(_ws.WebSocketClosed) as cm:
                    await asyncio.wait_for(ws.recv(), 3)
                return out, cm.exception.code

        out, code = run(go())
        call = seen["call"]
        self.assertEqual((call.call_id, call.stream_id, call.codec, call.direction), ("call-1", "MZ1", "PCMU", "inbound"))
        self.assertEqual((call.from_number, call.to_number), ("01012345678", "07012345678"))
        self.assertEqual(call.custom_parameters, {"customerId": "c-1"})
        self.assertFalse(call.is_test)
        self.assertEqual(out[0], {"event": "media", "media": {"payload": b64(b"\x7f" * 160)}, "streamSid": "MZ1"})
        self.assertEqual(out[1], {"event": "mark", "mark": {"name": "m1"}, "streamSid": "MZ1"})
        self.assertEqual(seen["digit"], "1")
        self.assertEqual(out[2]["event"], "clear")
        self.assertEqual([o["dtmf"]["digit"] for o in out[3:5]], ["9", "#"])
        self.assertEqual(
            out[5]["transfer"],
            {"targets": [{"number": "01011112222"}, {"number": "0212345678", "timeoutSec": 20}], "onFail": "resume"},
        )
        self.assertTrue(seen["stopped"])
        self.assertEqual(code, 1000)

    def test_handler_return_hangs_up(self):
        async def handle(call):
            await call.send_pcm16(struct.pack("<2h", 0, 0))

        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0) as server:
                ws = await dial(server)
                start = json.loads(json.dumps(START))
                start["start"]["mediaFormat"]["encoding"] = "audio/x-alaw"
                await ws.send(json.dumps(start))
                first = await recv_json(ws)
                with self.assertRaises(_ws.WebSocketClosed) as cm:
                    await asyncio.wait_for(ws.recv(), 3)
                return first, cm.exception.code

        first, code = run(go())
        self.assertEqual(base64.b64decode(first["media"]["payload"]), b"\xd5\xd5")  # A-law silence
        self.assertEqual(code, 1000)

    def test_handler_error_is_reported_and_server_survives(self):
        errors = []

        async def handle(call):
            raise ValueError("boom")

        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0, on_error=errors.append) as server:
                for _ in range(2):
                    ws = await dial(server)
                    await ws.send(json.dumps(START))
                    with self.assertRaises(_ws.WebSocketClosed):
                        await asyncio.wait_for(ws.recv(), 3)

        run(go())
        self.assertEqual([str(e) for e in errors], ["boom", "boom"])

    def test_signature_and_path(self):
        calls = []

        async def handle(call):
            calls.append(call.call_id)

        def signed(ts, secret=SECRET):
            return {
                "X-Kat-Call-Id": "call-1",
                "X-Kat-Stream-Id": "MZ1",
                "X-Webhook-Timestamp": str(ts),
                "X-Webhook-Signature": compute_signature(secret, ts, b"call-1.MZ1"),
            }

        async def go():
            now = int(time.time())
            async with MediaStreamServer(handle, host="127.0.0.1", port=0, secret=SECRET, path="/stream") as server:
                results = []
                for headers, path in (
                    (None, "/stream"),
                    (signed(now, "whsec_other"), "/stream"),
                    (signed(now - 3600), "/stream"),
                    (signed(now), "/other"),
                ):
                    try:
                        await dial(server, headers, path)
                        results.append("accepted")
                    except _ws.HandshakeError as e:
                        results.append(str(e).split("HTTP/1.1 ")[1][:3])
                ws = await dial(server, signed(now), "/stream?x=1")
                await ws.send(json.dumps(START))
                with self.assertRaises(_ws.WebSocketClosed):
                    await asyncio.wait_for(ws.recv(), 3)
                return results

        self.assertEqual(run(go()), ["401", "401", "401", "404"])
        self.assertEqual(calls, ["call-1"])

    def test_large_and_fragmented_frames(self):
        got = []

        async def handle(call):
            async for event in call:
                if event.type == "media":
                    got.append(len(event.audio))
                    if len(got) == 2:
                        return

        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0) as server:
                ws = await dial(server)
                await ws.send(json.dumps(START))
                await ws.send(json.dumps(media(b"\x01" * 70000)))  # 64-bit length frame
                data = json.dumps(media(b"\x02" * 300)).encode()
                await ws._write(0x9, b"ping")
                ws._writer.write(bytes([0x01, 0x80 | 100]) + b"\0\0\0\0" + data[:100])  # first fragment, zero mask
                rest = data[100:]
                ws._writer.write(bytes([0x80, 0x80 | 126]) + struct.pack("!H", len(rest)) + b"\0\0\0\0" + rest)
                await ws._writer.drain()
                with self.assertRaises(_ws.WebSocketClosed):
                    await asyncio.wait_for(ws.recv(), 3)

        run(go())
        self.assertEqual(got, [70000, 300])


class RealtimeBridgeTests(unittest.TestCase):
    def test_bridge(self):
        model = {"messages": [], "headers": None, "target": None}
        events = []

        async def fake_model(reader, writer):
            target, headers = await _ws.read_request(reader)
            model["target"], model["headers"] = target, headers
            ws = await _ws.accept(reader, writer, headers)
            try:
                while True:
                    msg = json.loads(await ws.recv())
                    model["messages"].append(msg)
                    if msg["type"] == "input_audio_buffer.append":
                        await ws.send(json.dumps({"type": "input_audio_buffer.speech_started"}))
                        await ws.send(json.dumps({"type": "response.output_audio.delta", "delta": b64(b"\x11" * 160)}))
            except _ws.WebSocketClosed:
                model["closed"] = True

        async def go():
            fake = await asyncio.start_server(fake_model, "127.0.0.1", 0)
            port = fake.sockets[0].getsockname()[1]
            handler = openai_realtime(
                api_key="sk-test",
                instructions="Be brief.",
                voice="marin",
                greeting="안녕하세요",
                session={"audio": {"input": {"turn_detection": {"type": "semantic_vad"}}}},
                url="ws://127.0.0.1:%d/v1/realtime" % port,
                hangup=False,
                on_event=lambda call, event: events.append(event["type"]),
            )
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                ws = await dial(server)
                await ws.send(json.dumps(START))
                await ws.send(json.dumps(media(b"\x22" * 160)))
                out = [await recv_json(ws), await recv_json(ws)]
                await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))
                with self.assertRaises(_ws.WebSocketClosed):
                    await asyncio.wait_for(ws.recv(), 3)
                for _ in range(50):
                    if model.get("closed"):
                        break
                    await asyncio.sleep(0.02)
            fake.close()
            await fake.wait_closed()
            return out

        out = run(go())
        self.assertEqual(model["target"], "/v1/realtime?model=gpt-realtime-2.1")
        self.assertEqual(model["headers"]["authorization"], "Bearer sk-test")
        first, second, third = model["messages"][:3]
        self.assertEqual(
            first,
            {
                "type": "session.update",
                "session": {
                    "type": "realtime",
                    "instructions": "Be brief.",
                    "audio": {
                        "input": {"format": {"type": "audio/pcmu"}, "turn_detection": {"type": "semantic_vad"}},
                        "output": {"format": {"type": "audio/pcmu"}, "voice": "marin"},
                    },
                },
            },
        )
        self.assertEqual(second["type"], "response.create")
        self.assertIn("안녕하세요", second["response"]["instructions"])
        self.assertEqual(third, {"type": "input_audio_buffer.append", "audio": b64(b"\x22" * 160)})
        self.assertEqual(out[0]["event"], "clear")
        self.assertEqual(out[1]["media"]["payload"], b64(b"\x11" * 160))
        self.assertEqual(events[:2], ["input_audio_buffer.speech_started", "response.output_audio.delta"])
        self.assertTrue(model.get("closed"))


    def _tool_run(self, tool, direction, drive, **options):
        model = {"messages": []}

        async def fake_model(reader, writer):
            _, headers = await _ws.read_request(reader)
            ws = await _ws.accept(reader, writer, headers)
            try:
                while True:
                    msg = json.loads(await ws.recv())
                    model["messages"].append(msg)
                    if msg["type"] == "input_audio_buffer.append" and not model.get("called"):
                        model["called"] = True
                        await ws.send(json.dumps({"type": "response.output_audio.delta", "delta": b64(b"\x11" * 160)}))
                        item = {"type": "function_call", "name": tool, "call_id": "fc_1", "arguments": "{}"}
                        await ws.send(json.dumps({"type": "response.output_item.done", "item": item}))
                        await ws.send(json.dumps({"type": "response.done"}))
            except _ws.WebSocketClosed:
                pass

        async def go():
            fake = await asyncio.start_server(fake_model, "127.0.0.1", 0)
            port = fake.sockets[0].getsockname()[1]
            handler = openai_realtime(api_key="k", instructions="x", url="ws://127.0.0.1:%d/v1/realtime" % port, **options)
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                ws = await dial(server)
                start = json.loads(json.dumps(START))
                start["start"]["direction"] = direction
                await ws.send(json.dumps(start))
                await ws.send(json.dumps(media(b"\x22" * 160)))
                out = [await recv_json(ws), await recv_json(ws)]
                result = await drive(ws, out)
            fake.close()
            await fake.wait_closed()
            return out, result

        out, result = run(go())
        return model, out, result

    def test_hang_up_tool(self):
        async def drive(ws, out):
            # KAT reports the mark once the goodbye has played; the handler then ends and the call is hung up
            await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": {"name": out[1]["mark"]["name"]}}))
            with self.assertRaises(_ws.WebSocketClosed) as cm:
                await asyncio.wait_for(ws.recv(), 3)
            return cm.exception.code

        model, out, code = self._tool_run("hang_up", "outbound", drive, transfer_to=["01011112222"])
        tools = model["messages"][0]["session"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["hang_up"])  # no transfer tool on outbound calls
        self.assertEqual(out[0]["event"], "media")
        self.assertEqual(out[1], {"event": "mark", "mark": {"name": "katcloud:hang_up"}, "streamSid": "MZ1"})
        self.assertIn(
            {"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": "fc_1", "output": "ok"}},
            model["messages"],
        )
        self.assertEqual(code, 1000)

    def test_transfer_tool(self):
        async def drive(ws, out):
            await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": {"name": out[1]["mark"]["name"]}}))
            transfer = await recv_json(ws)
            failed = {"event": "transfer.failed", "streamSid": "MZ1", "transfer": {"reason": "NO_TARGET_ANSWERED", "resumed": True}}
            await ws.send(json.dumps(failed))
            await asyncio.sleep(0.2)
            await ws.send(json.dumps({"event": "stop", "streamSid": "MZ1", "stop": {}}))
            with self.assertRaises(_ws.WebSocketClosed):
                await asyncio.wait_for(ws.recv(), 3)
            return transfer

        model, out, transfer = self._tool_run(
            "transfer_call", "inbound", drive, transfer_to=["01011112222"], session={"tools": [{"type": "function", "name": "mine"}]}
        )
        tools = model["messages"][0]["session"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["mine", "hang_up", "transfer_call"])
        self.assertEqual(out[1]["mark"]["name"], "katcloud:transfer_call")
        self.assertEqual(transfer["transfer"], {"targets": [{"number": "01011112222"}], "onFail": "resume"})
        kinds = [m["type"] for m in model["messages"]]
        self.assertEqual(kinds[-1], "response.create")  # the model is told the transfer failed
        self.assertIn("transfer failed", model["messages"][-2]["item"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
