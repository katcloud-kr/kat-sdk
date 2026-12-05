"""typecast_tts(), against a fake HTTP server. Loopback only."""
import asyncio
import json
import os
import struct
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud import _voice_pipeline  # noqa: E402
from katcloud.voice import VoiceServiceError, pcm16_to_alaw, pcm16_to_ulaw, typecast_tts  # noqa: E402

SEEN = []


def wav_head(rate: int, size: int = 0xFFFFFFFF, channels: int = 1, bits: int = 16) -> bytes:
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * 2 * channels, 2 * channels, bits)
    return b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", size)


def tone(n: int, value: int = 1000) -> bytes:
    return struct.pack("<h", value) * n


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, dict(self.headers), body))
        if body["text"] == "denied":
            data = b'{"message":"bad key","error_code":"AUTH_TOKEN_INVALID"}'
            self.send_response(401)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/whole":  # one WAV file with a length, at 44.1 kHz
            data = wav_head(44100, 4410 * 2) + tone(4410)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            return
        data = wav_head(32000) + tone(3200)  # 100 ms, streamed in odd-sized pieces that split the header
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        pieces = [data[:7]] + [data[at : at + 999] for at in range(7, len(data), 999)]
        for piece in pieces:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")


async def collect(tts, text, codec="PCMU"):
    return [chunk async for chunk in tts.stream(text, NS(codec=codec))]


class TypecastTests(unittest.TestCase):
    def setUp(self):
        SEEN.clear()
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_stream_is_resampled_to_the_call_codec(self):
        tts = typecast_tts(
            api_key="tc-key",
            voice_id="tc_123",
            language="kor",
            prompt={"emotion_type": "preset", "emotion_preset": "happy"},
            output={"audio_tempo": 1.1, "audio_format": "mp3"},
            options={"output": {"audio_pitch": 2}},
            url=self.base + "/stream",
        )
        chunks = asyncio.run(collect(tts, "안녕하세요"))
        self.assertGreater(len(chunks), 1)  # sent on as it arrives
        self.assertEqual(b"".join(chunks), pcm16_to_ulaw(tone(800)))
        alaw = b"".join(asyncio.run(collect(tts, "네", "PCMA")))
        self.assertEqual(alaw, pcm16_to_alaw(tone(800)))
        path, headers, body = SEEN[0]
        self.assertEqual(path, "/stream")
        self.assertEqual(headers["X-API-KEY"], "tc-key")
        self.assertEqual(
            body,
            {
                "voice_id": "tc_123",
                "text": "안녕하세요",
                "model": "ssfm-v30",
                "language": "kor",
                "prompt": {"emotion_type": "preset", "emotion_preset": "happy"},
                "output": {"audio_tempo": 1.1, "audio_format": "wav", "audio_pitch": 2},
            },
        )

    def test_other_sample_rates_and_errors(self):
        tts = typecast_tts(api_key="k", voice_id="tc_1", model="ssfm-v21", url=self.base + "/whole")
        self.assertEqual(b"".join(asyncio.run(collect(tts, "하나"))), pcm16_to_ulaw(tone(800)))
        self.assertEqual(SEEN[0][2], {"voice_id": "tc_1", "text": "하나", "model": "ssfm-v21", "output": {"audio_format": "wav"}})
        with self.assertRaises(VoiceServiceError) as caught:
            asyncio.run(collect(tts, "denied"))
        self.assertEqual(caught.exception.status, 401)

    def test_wav_head(self):
        head = _voice_pipeline._wav_head
        self.assertIsNone(head(b"RIF", 32000))
        self.assertIsNone(head(wav_head(16000)[:30], 32000))
        self.assertEqual(head(wav_head(16000), 32000), (16000, 44))
        self.assertEqual(head(b"\x01\x02\x03\x04", 32000), (32000, 0))  # raw PCM
        self.assertEqual(head(b"\x00" * 40, 24000), (24000, 0))
        with self.assertRaises(VoiceServiceError):
            head(wav_head(32000, channels=2), 32000)


if __name__ == "__main__":
    unittest.main()
