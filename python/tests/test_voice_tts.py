"""deepgram_tts() and google_tts(), against a fake HTTP server. Loopback only."""
import asyncio
import base64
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
from katcloud.voice import VoiceServiceError, deepgram_tts, google_tts  # noqa: E402

SEEN = []


def wav(samples: bytes) -> bytes:
    fmt = struct.pack("<HHIIHH", 7, 1, 8000, 8000, 1, 8)  # 7 = mu-law
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"LIST" + struct.pack("<I", 3) + b"abc\x00"
    chunks += b"data" + struct.pack("<I", len(samples)) + samples
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, dict(self.headers), body))
        if self.path.startswith("/speak"):
            data = b"\x55" * 320
        elif body["input"]["text"] == "bad":
            data = b"not json"
        else:
            data = json.dumps({"audioContent": base64.b64encode(wav(b"\x66" * 160)).decode()}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


async def collect(tts, text, codec="PCMU"):
    return b"".join([chunk async for chunk in tts.stream(text, NS(codec=codec))])


class TtsTests(unittest.TestCase):
    def test_deepgram_and_google(self):
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d" % server.server_address[1]
        dg = deepgram_tts(api_key="dg", base_url=base + "/speak", options={"model": "aura-2-x"})
        google = google_tts(api_key="gk", voice="ko-KR-Test", url=base + "/synth", options={"audioConfig": {"speakingRate": 1.2}})

        async def token():
            return "tok"

        by_token = google_tts(access_token=token, project="p1", url=base + "/synth")

        async def go():
            return (
                await collect(dg, "안녕하세요", "PCMA"),
                await collect(google, "안녕하세요"),
                await collect(by_token, "네"),
            )

        try:
            spoken, google_audio, _ = asyncio.run(go())
            with self.assertRaises(VoiceServiceError):
                asyncio.run(collect(google, "bad"))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((spoken, google_audio), (b"\x55" * 320, b"\x66" * 160))
        path, headers, body = SEEN[0]
        self.assertEqual(path, "/speak?model=aura-2-x&encoding=alaw&sample_rate=8000&container=none")
        self.assertEqual((headers["Authorization"], body), ("Token dg", {"text": "안녕하세요"}))
        path, headers, body = SEEN[1]
        self.assertEqual((path, headers["X-Goog-Api-Key"]), ("/synth", "gk"))
        self.assertEqual(
            body,
            {
                "input": {"text": "안녕하세요"},
                "voice": {"languageCode": "ko-KR", "name": "ko-KR-Test"},
                "audioConfig": {"audioEncoding": "MULAW", "sampleRateHertz": 8000, "speakingRate": 1.2},
            },
        )

        self.assertEqual((SEEN[2][1]["Authorization"], SEEN[2][1]["x-goog-user-project"]), ("Bearer tok", "p1"))
        self.assertNotIn("X-Goog-Api-Key", SEEN[2][1])
        with self.assertRaises(ValueError):
            google_tts()

    def test_google_token_reuse(self):
        valid = {"tok1", "tok2", "tok3"}
        seen = []

        class TokenHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                seen.append(self.headers["Authorization"])
                if self.headers["Authorization"][7:] in valid:
                    status, data = 200, json.dumps({"audioContent": base64.b64encode(b"\x66" * 80).decode()}).encode()
                else:
                    status, data = 401, b"expired"
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = HTTPServer(("127.0.0.1", 0), TokenHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/synth" % server.server_address[1]
        made = []

        def token():  # a plain function, like one that shells out to gcloud
            made.append(threading.get_ident())
            return "tok%d" % len(made)

        google = google_tts(access_token=token, url=url)
        counts = []

        async def go():
            counts.append(len(await collect(google, "하나")))
            counts.append(len(await collect(google, "둘")))
            self.assertEqual(len(made), 1)  # the same token for both sentences
            valid.discard("tok1")  # it expires on the server
            counts.append(len(await collect(google, "셋")))
            self.assertEqual(len(made), 2)
            reuse = _voice_pipeline.GOOGLE_TOKEN_REUSE_SECONDS
            _voice_pipeline.GOOGLE_TOKEN_REUSE_SECONDS = 0  # five minutes have passed
            try:
                await collect(google, "넷")
            finally:
                _voice_pipeline.GOOGLE_TOKEN_REUSE_SECONDS = reuse
            self.assertEqual(len(made), 3)
            valid.clear()  # a fresh token that is refused too is not retried again
            with self.assertRaises(VoiceServiceError) as caught:
                await collect(google, "다섯")
            self.assertEqual(caught.exception.status, 401)
            self.assertEqual(len(made), 4)
            with self.assertRaises(VoiceServiceError):
                await collect(google_tts(access_token="plain", url=url), "여섯")

        try:
            asyncio.run(go())
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(counts, [80, 80, 80])
        self.assertNotIn(threading.get_ident(), made)  # never on the event loop's thread
        self.assertEqual(
            seen,
            ["Bearer tok1", "Bearer tok1", "Bearer tok1", "Bearer tok2", "Bearer tok3", "Bearer tok3", "Bearer tok4", "Bearer plain"],
        )

    def test_strip_wav(self):
        strip = _voice_pipeline._strip_wav
        self.assertEqual(strip(b"\x11\x22"), b"\x11\x22")
        self.assertEqual(strip(wav(b"\x01\x02\x03")), b"\x01\x02\x03")
        self.assertEqual(strip(b"RIFF\x00\x00\x00\x00WAVE"), b"")


if __name__ == "__main__":
    unittest.main()
