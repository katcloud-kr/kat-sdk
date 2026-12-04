"""FakePhone: KAT Cloud's side of a call, for testing handlers without a phone or a tunnel. Loopback only."""
import asyncio
import os
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import _ws, voice  # noqa: E402
from katcloud.voice import FakePhone, MediaStreamServer  # noqa: E402
from test_voice import run  # noqa: E402


def wav(pcm, rate, tag=1, bits=16):
    fmt = struct.pack("<HHIIHH", tag, 1, rate, rate * bits // 8, bits // 8, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm
    return b"RIFF" + struct.pack("<I", len(body)) + body


class FakePhoneTests(unittest.TestCase):
    def test_echo_marks_keys_and_caller_hangup(self):
        seen = {"events": []}

        async def handle(call):
            seen["call"] = call
            async for event in call:
                seen["events"].append(event.type)
                if event.type == "media":
                    await call.send_audio(event.audio)
                    await call.mark("echoed")
                elif event.type == "mark":
                    seen["mark"] = event.name
                elif event.type == "dtmf":
                    await call.send_dtmf(event.digit + "#")
                elif event.type == "transfer.failed":
                    seen["transfer"] = event.data["transfer"]

        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0) as server:
                async with FakePhone(server, from_number="01055556666", custom_parameters={"k": "v"}) as phone:
                    started = time.monotonic()
                    await phone.send_audio(b"\x11" * 1600)  # 10 frames of 20 ms
                    took = time.monotonic() - started
                    first = await phone.wait_for("media")
                    await phone.wait_for_audio(0.2)
                    await phone.press("4")
                    await phone.wait_for(lambda m: m["event"] == "dtmf" and m["dtmf"]["digit"] == "#")
                    await phone.send_event("transfer.failed", {"reason": "NO_TARGET_ANSWERED"})
                    await asyncio.sleep(0.1)
                return phone, first, took

        phone, first, took = run(go())
        self.assertGreaterEqual(took, 0.17)  # paced like a real call
        self.assertEqual(voice.FRAME_BYTES, len(__import__("base64").b64decode(first["media"]["payload"])))
        self.assertEqual(phone.audio, b"\x11" * 1600)
        self.assertEqual(phone.dtmf, "4#")
        self.assertEqual(phone.close_code, 1000)
        call = seen["call"]
        self.assertEqual((call.from_number, call.custom_parameters, call.codec), ("01055556666", {"k": "v"}, "PCMU"))
        self.assertEqual(call.stream_id, phone.stream_id)
        self.assertEqual(seen["mark"], "echoed")  # answered as if played
        self.assertEqual(seen["transfer"], {"reason": "NO_TARGET_ANSWERED"})
        self.assertEqual(seen["events"][-1], "stop")

    def test_files_codecs_signature_and_handler_hangup(self):
        got = []

        async def handle(call):
            async for event in call:
                if event.type == "media":
                    got.append(event.audio)
                    if sum(map(len, got)) >= 320:
                        await call.send_pcm16(b"\0\0" * 160)
                        return  # the handler ends the call

        pcm16k = struct.pack("<h", 1000) * 640  # 40 ms at 16 kHz
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "hello.wav")
            with open(path, "wb") as f:
                f.write(wav(pcm16k, 16000))

            async def go():
                async with MediaStreamServer(handle, host="127.0.0.1", port=0, secret="whsec_t") as server:
                    with self.assertRaises(_ws.HandshakeError):
                        await FakePhone(server).connect()  # unsigned
                    async with FakePhone(server, codec="PCMA", secret="whsec_t") as phone:
                        await phone.send_file(path, realtime=False)
                        code = await phone.wait_closed()
                    return phone, code

            phone, code = run(go())
        self.assertEqual(code, 1000)
        self.assertTrue(phone.ended)
        self.assertEqual(b"".join(got), voice.pcm16_to_alaw(struct.pack("<h", 1000) * 320))
        self.assertEqual(phone.pcm16, voice.alaw_to_pcm16(b"\xd5" * 160))

    def test_manual_marks_and_timeouts(self):
        async def handle(call):
            await call.mark("m1")
            async for event in call:
                if event.type == "mark":
                    await call.send_audio(b"\x01" * 160)

        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0) as server:
                async with FakePhone("ws://127.0.0.1:%d/" % server.port, auto_mark=False) as phone:
                    mark = await phone.wait_for("mark")
                    with self.assertRaises(asyncio.TimeoutError):
                        await phone.wait_for("media", timeout=0.2)
                    await phone.ack_mark(mark["mark"]["name"])
                    await phone.wait_for("media")
                    return phone.events

        self.assertEqual(run(go()), ["mark", "media"])


if __name__ == "__main__":
    unittest.main()
