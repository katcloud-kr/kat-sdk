"""0.13.0: per-speaker recordings, transcript helpers, recording download, iterators,
call announcement audio, chat media upload, CALL_INCOMING answers. No network."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud import (  # noqa: E402
    INCOMING_CALL_TIMEOUT_SECONDS,
    AsyncClient,
    Client,
    IncomingCallAnswer,
    KatError,
    call_transcript,
)


class Router:
    """Fake transport: ``handler(method, path, query, headers, body) -> (status, body)``."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        u = urllib.parse.urlparse(url)
        query = dict(urllib.parse.parse_qsl(u.query))
        self.calls.append({"method": method, "url": url, "path": u.path, "query": query, "headers": headers, "body": body})
        status, payload = self.handler(method, u.netloc, u.path, query, headers, body)
        if payload is None:
            raw = b""
        elif isinstance(payload, bytes):
            raw = payload
        elif isinstance(payload, str):
            raw = payload.encode()
        else:
            raw = json.dumps(payload).encode()
        return status, {}, raw


def make(handler):
    r = Router(handler)
    kat = Client(api_key="zpa.1.secret", base_url="https://api.test", transport=r)
    kat._sleep = lambda s: None
    return kat, r


def rec(url, **tracks):
    out = {"url": url, "expiresAt": "2026-12-05T02:00:00.000Z", "contentLength": 10, "contentType": "audio/wav"}
    for k, v in tracks.items():
        out[k] = {"url": v, "expiresAt": "2026-12-05T02:00:00.000Z", "contentLength": 5, "contentType": "audio/wav"}
    return out


CALL = {
    "callHistoryId": "c1",
    "summary": "예약 문의",
    "sttAI": [{"role": "agent", "text": "안녕하세요", "timestamp": 0.5}, {"role": "customer", "text": "예약요"}],
    "sttDirect": [{"role": "agent", "text": "상담원입니다", "timestamp": 3}],
    "isRecorded": True,
}


class CallHistoryTests(unittest.TestCase):
    def test_include_tracks_query(self):
        kat, r = make(lambda *a: (200, {"data": [], "total": 0}))
        kat.list_call_history(1, include_tracks=True)
        self.assertEqual(r.calls[-1]["query"]["includeTracks"], "true")
        kat.list_call_history(1)
        self.assertNotIn("includeTracks", r.calls[-1]["query"])
        kat.get_call_history("c1", 1, include_tracks=True)
        self.assertEqual(r.calls[-1]["path"], "/call-history/c1")
        self.assertEqual(r.calls[-1]["query"], {"groupId": "1", "includeTracks": "true"})

    def test_transcript_and_summary(self):
        kat, r = make(lambda *a: (200, CALL))
        lines = kat.get_call_transcript("c1", 1)
        self.assertEqual([l["source"] for l in lines], ["AI", "AI", "DIRECT"])
        self.assertEqual(lines[0], {"source": "AI", "role": "agent", "text": "안녕하세요", "timestamp": 0.5})
        self.assertIsNone(lines[1]["timestamp"])
        self.assertEqual(kat.get_call_summary("c1", 1), "예약 문의")
        self.assertEqual(call_transcript({"isRecorded": False}), [])
        kat2, _ = make(lambda *a: (200, {"callHistoryId": "c1", "isRecorded": False}))
        self.assertIsNone(kat2.get_call_summary("c1", 1))

    def test_ai_outbound_analysis(self):
        def handler(method, host, path, q, h, b):
            if path == "/group/1/ai-outbound/calls/r1":
                return 200, {"requestId": "r1", "status": "COMPLETED", "analysisStatus": "READY", "callHistoryId": "c1"}
            if path == "/call-history/c1":
                self.assertEqual(q["groupId"], "1")
                return 200, CALL
            return 404, {"message": "no"}

        kat, r = make(handler)
        out = kat.get_ai_outbound_analysis(1, "r1")
        self.assertEqual(out["analysisStatus"], "READY")
        self.assertEqual(out["summary"], "예약 문의")
        self.assertEqual(len(out["transcript"]), 3)
        self.assertEqual(out["call"]["callHistoryId"], "c1")

    def test_ai_outbound_analysis_not_recorded(self):
        kat, r = make(lambda *a: (200, {"requestId": "r1", "status": "COMPLETED", "analysisStatus": "NOT_APPLICABLE", "callHistoryId": "c1"}))
        out = kat.get_ai_outbound_analysis(1, "r1")
        self.assertEqual(len(r.calls), 1)
        self.assertEqual(out["transcript"], [])
        self.assertIsNone(out["summary"])
        self.assertIsNone(out["call"])


class DownloadTests(unittest.TestCase):
    def test_download_mixed_without_api_key(self):
        def handler(method, host, path, q, h, b):
            if host == "api.test":
                self.assertNotIn("includeTracks", q)
                return 200, {"callHistoryId": "c1", "recordingDirect": rec("https://store.test/mix.wav?sig=1")}
            self.assertNotIn("x-api-key", h)
            return 200, b"RIFFmix"

        kat, r = make(handler)
        self.assertEqual(kat.download_recording("c1", 1), b"RIFFmix")
        self.assertEqual(r.calls[-1]["url"], "https://store.test/mix.wav?sig=1")

    def test_download_track_to_path(self):
        def handler(method, host, path, q, h, b):
            if host == "api.test":
                self.assertEqual(q.get("includeTracks"), "true")
                return 200, {"recordingAI": rec("https://store.test/a.wav", customer="https://store.test/c.wav", agent="https://store.test/g.wav")}
            return 200, {"/c.wav": b"CUST", "/g.wav": b"AGNT"}[path]

        kat, r = make(handler)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.wav")
            self.assertEqual(kat.download_recording("c1", 1, source="ai", track="customer", path=p), p)
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"CUST")
        self.assertEqual(kat.download_recording("c1", 1, track="agent"), b"AGNT")

    def test_expired_url_refetches_once(self):
        state = {"n": 0}

        def handler(method, host, path, q, h, b):
            if host == "api.test":
                state["n"] += 1
                return 200, {"recordingAI": rec(f"https://store.test/{state['n']}.wav")}
            return (403, "<Error>Request has expired</Error>") if path == "/1.wav" else (200, b"FRESH")

        kat, r = make(handler)
        self.assertEqual(kat.download_recording("c1", 1), b"FRESH")
        self.assertEqual(state["n"], 2)

    def test_still_failing_raises(self):
        def handler(method, host, path, q, h, b):
            if host == "api.test":
                return 200, {"recordingAI": rec("https://store.test/x.wav")}
            return 403, "denied"

        kat, _ = make(handler)
        with self.assertRaises(KatError) as cm:
            kat.download_recording("c1", 1)
        self.assertEqual(cm.exception.status, 403)

    def test_no_recording(self):
        kat, _ = make(lambda *a: (200, {"callHistoryId": "c1", "recordingAI": rec("https://store.test/a.wav")}))
        with self.assertRaises(KatError) as cm:
            kat.download_recording("c1", 1, source="direct")
        self.assertEqual(cm.exception.code, "NO_RECORDING")
        with self.assertRaises(KatError):
            kat.download_recording("c1", 1, track="customer")  # tracks not in the response
        with self.assertRaises(ValueError):
            kat.download_recording("c1", 1, track="left")


def call(i, updated="2026-12-05T01:00:00.000Z"):
    return {"callHistoryId": f"c{i}", "updatedAt": updated}


class IteratorTests(unittest.TestCase):
    def test_call_history_offset_pages(self):
        rows = [call(i) for i in range(5)]

        def handler(method, host, path, q, h, b):
            off, lim = int(q["offset"]), int(q["limit"])
            return 200, {"data": rows[off : off + lim], "total": 5, "offset": off, "limit": lim}

        kat, r = make(handler)
        got = [c["callHistoryId"] for c in kat.iter_call_history(1, page_size=2, include_tracks=True)]
        self.assertEqual(got, ["c0", "c1", "c2", "c3", "c4"])
        self.assertEqual([c["query"]["offset"] for c in r.calls], ["0", "2", "4"])
        self.assertEqual(r.calls[0]["query"]["includeTracks"], "true")

    def test_call_history_offset_skips_repeats(self):
        pages = [[call(1), call(2)], [call(2), call(3)], [call(4)]]

        def handler(method, host, path, q, h, b):
            return 200, {"data": pages.pop(0), "total": 9}

        kat, _ = make(handler)
        self.assertEqual([c["callHistoryId"] for c in kat.iter_call_history(1, page_size=2)], ["c1", "c2", "c3", "c4"])

    def test_call_history_updated_after_keeps_same_second(self):
        # server: updatedAt > after, ascending, second precision; three calls share 01:00:05
        rows = [
            call(1, "2026-12-05T01:00:01.000Z"),
            call(2, "2026-12-05T01:00:05.000Z"),
            call(3, "2026-12-05T01:00:05.000Z"),
            call(4, "2026-12-05T01:00:05.000Z"),
            call(5, "2026-12-05T01:00:09.000Z"),
        ]

        def handler(method, host, path, q, h, b):
            after = q["updatedAfter"]
            match = [r for r in rows if r["updatedAt"] > after]
            off, lim = int(q.get("offset", 0)), int(q["limit"])
            return 200, {"data": match[off : off + lim], "total": len(match)}

        kat, r = make(handler)
        got = [c["callHistoryId"] for c in kat.iter_call_history(1, updated_after="2026-12-05T00:00:00.000Z", page_size=2)]
        self.assertEqual(got, ["c1", "c2", "c3", "c4", "c5"])
        self.assertEqual(r.calls[1]["query"]["updatedAfter"], "2026-12-05T01:00:04.000Z")
        self.assertNotIn("offset", r.calls[0]["query"])

    def test_call_history_updated_after_whole_page_in_one_second(self):
        rows = [call(i, "2026-12-05T01:00:05.000Z") for i in range(5)] + [call(9, "2026-12-05T01:00:06.000Z")]

        def handler(method, host, path, q, h, b):
            match = [r for r in rows if r["updatedAt"] > q["updatedAfter"]]
            off, lim = int(q.get("offset", 0)), int(q["limit"])
            return 200, {"data": match[off : off + lim], "total": len(match)}

        kat, r = make(handler)
        got = [c["callHistoryId"] for c in kat.iter_call_history(1, updated_after="2026-12-05T00:00:00Z", page_size=2)]
        self.assertEqual(got, ["c0", "c1", "c2", "c3", "c4", "c9"])
        self.assertLess(len(r.calls), 10)

    def test_ai_outbound_cursor(self):
        pages = {None: ({"items": [{"requestId": "a"}, {"requestId": "b"}], "nextCursor": "k2", "queuedCount": 0}),
                 "k2": ({"items": [{"requestId": "c"}], "nextCursor": None, "queuedCount": 0})}

        def handler(method, host, path, q, h, b):
            self.assertEqual(path, "/group/7/ai-outbound/calls")
            self.assertEqual(q["status"], "QUEUED")
            return 200, pages[q.get("cursor")]

        kat, r = make(handler)
        self.assertEqual([c["requestId"] for c in kat.iter_ai_outbound_calls(7, status="QUEUED", page_size=2)], ["a", "b", "c"])
        self.assertEqual(r.calls[0]["query"]["limit"], "2")
        kat.list_ai_outbound_calls(7, status="QUEUED")
        self.assertEqual(r.calls[-1]["query"], {"status": "QUEUED"})

    def test_kakao_offset(self):
        rows = [{"chatId": str(i)} for i in range(3)]

        def handler(method, host, path, q, h, b):
            self.assertEqual(path, "/message/kakao/messages")
            self.assertEqual((q["groupId"], q["resultStatus"], q["from"]), ("4", "FAILED", "2026-12-01T00:00:00Z"))
            off, lim = int(q["offset"]), int(q["limit"])
            return 200, {"total": 3, "items": rows[off : off + lim]}

        kat, r = make(handler)
        got = list(kat.iter_kakao_messages(group_id=4, result_status="FAILED", sent_from="2026-12-01T00:00:00Z", page_size=2))
        self.assertEqual([m["chatId"] for m in got], ["0", "1", "2"])
        self.assertEqual(len(r.calls), 2)

    def test_async_iterators(self):
        rows = [call(i) for i in range(3)]

        def handler(method, host, path, q, h, b):
            if path == "/call-history":
                off, lim = int(q["offset"]), int(q["limit"])
                return 200, {"data": rows[off : off + lim], "total": 3}
            if path.endswith("/ai-outbound/calls"):
                return 200, {"items": [{"requestId": "a"}], "nextCursor": None}
            return 200, {"total": 1, "items": [{"chatId": "k"}]}

        async def go():
            async with AsyncClient(api_key="k", base_url="https://api.test", transport=Router(handler)) as kat:
                a = [c["callHistoryId"] async for c in kat.iter_call_history(1, page_size=2)]
                b = [c["requestId"] async for c in kat.iter_ai_outbound_calls(1)]
                c = [m["chatId"] async for m in kat.iter_kakao_messages()]
                d = await kat.get_call_transcript("c1", 1)
            return a, b, c, d

        a, b, c, d = asyncio.run(go())
        self.assertEqual(a, ["c0", "c1", "c2"])
        self.assertEqual(b, ["a"])
        self.assertEqual(c, ["k"])
        self.assertEqual(d, [])


def multipart_parts(body, content_type):
    boundary = content_type.split("boundary=")[1].encode()
    out = []
    for chunk in body.split(b"--" + boundary)[1:-1]:
        head, _, data = chunk.partition(b"\r\n\r\n")
        out.append((head.decode(), data[:-2]))
    return out


class UploadTests(unittest.TestCase):
    def test_announcement_upload_bytes(self):
        kat, r = make(lambda *a: (200, {"inbound": {"messageType": "CUSTOM_AUDIO"}}))
        out = kat.upload_call_announcement_audio(3, b"RIFF....WAVE", direction="INBOUND")
        self.assertEqual(out["inbound"]["messageType"], "CUSTOM_AUDIO")
        c = r.calls[-1]
        self.assertEqual((c["method"], c["path"], c["query"]), ("PUT", "/group/3/call-announcement/audio", {"direction": "INBOUND"}))
        parts = multipart_parts(c["body"], c["headers"]["Content-Type"])
        self.assertEqual(len(parts), 1)
        self.assertIn('name="file"; filename="announcement.wav"', parts[0][0])
        self.assertIn("Content-Type: audio/", parts[0][0])
        self.assertEqual(parts[0][1], b"RIFF....WAVE")

    def test_announcement_upload_path(self):
        kat, r = make(lambda *a: (200, {}))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "hello.mp3")
            with open(p, "wb") as f:
                f.write(b"ID3mp3")
            kat.upload_call_announcement_audio(3, p)
        c = r.calls[-1]
        self.assertEqual(c["query"], {})
        parts = multipart_parts(c["body"], c["headers"]["Content-Type"])
        self.assertIn('filename="hello.mp3"', parts[0][0])
        self.assertEqual(parts[0][1], b"ID3mp3")

    def test_announcement_download_and_delete(self):
        def handler(method, host, path, q, h, b):
            if method == "GET":
                self.assertEqual(h["x-api-key"], "zpa.1.secret")
                return 200, b"RIFF\x00\x01binary"
            return 200, {"code": "0", "message": "ok", "result": {"inbound": {}}}

        kat, r = make(handler)
        self.assertEqual(kat.download_call_announcement_audio(3, direction="OUTBOUND"), b"RIFF\x00\x01binary")
        self.assertEqual(r.calls[-1]["query"], {"direction": "OUTBOUND"})
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.wav")
            kat.download_call_announcement_audio(3, path=p)
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"RIFF\x00\x01binary")
        self.assertEqual(kat.delete_call_announcement_audio(3, direction="BOTH"), {"inbound": {}})
        self.assertEqual((r.calls[-1]["method"], r.calls[-1]["query"]), ("DELETE", {"direction": "BOTH"}))

    def test_announcement_download_error(self):
        kat, _ = make(lambda *a: (404, {"status": 404, "code": "KC030", "message": "not KAT"}))
        with self.assertRaises(KatError) as cm:
            kat.download_call_announcement_audio(3)
        self.assertEqual(cm.exception.code, "KC030")

    def test_chat_media_upload(self):
        kat, r = make(lambda *a: (200, {"urls": ["chat/1/a.jpg", "chat/1/b.jpg"]}))
        out = kat.upload_chat_media([b"\xff\xd8jpeg", ("photo.png", b"\x89PNG")])
        self.assertEqual(out["urls"], ["chat/1/a.jpg", "chat/1/b.jpg"])
        c = r.calls[-1]
        self.assertEqual((c["method"], c["path"]), ("POST", "/chat/media/upload"))
        parts = multipart_parts(c["body"], c["headers"]["Content-Type"])
        self.assertIn('name="files"; filename="image1.jpg"', parts[0][0])
        self.assertIn('filename="photo.png"', parts[1][0])
        self.assertEqual(parts[1][1], b"\x89PNG")
        with self.assertRaises(ValueError):
            kat.upload_chat_media([b"1", b"2", b"3", b"4"])


class IncomingCallAnswerTests(unittest.TestCase):
    def test_bodies(self):
        A = IncomingCallAnswer
        self.assertEqual(INCOMING_CALL_TIMEOUT_SECONDS, 5.0)
        self.assertEqual(A.ai_agent(12), {"action": "ai_agent", "agentId": 12})
        self.assertEqual(A.sip(), {"action": "sip"})
        self.assertEqual(A.sip(3), {"action": "sip", "trunkId": 3})
        self.assertEqual(A.human(), {"action": "human"})
        self.assertEqual(A.reject(), {"action": "reject"})
        self.assertEqual(A.reject(busy=True), {"action": "reject", "reason": "busy"})
        self.assertEqual(
            A.stream("wss://ai.example.com/ws", codec="PCMA", status_callback_url="https://ex.com/s", metadata={"k": 1}),
            {"action": "stream", "streamUrl": "wss://ai.example.com/ws", "codec": "PCMA", "statusCallbackUrl": "https://ex.com/s", "metadata": {"k": 1}},
        )
        self.assertEqual(
            A.forward(["01011112222", ("0212345678", 20), {"number": "07012345678", "timeoutSec": 10}]),
            {"action": "forward", "targets": [{"number": "01011112222"}, {"number": "0212345678", "timeoutSec": 20}, {"number": "07012345678", "timeoutSec": 10}]},
        )
        json.dumps(A.forward(["01011112222"]))

    def test_rejects_bad_input(self):
        A = IncomingCallAnswer
        for bad in (lambda: A.ai_agent(0), lambda: A.ai_agent("12"), lambda: A.sip(-1),
                    lambda: A.stream("https://x"), lambda: A.stream("wss://x", codec="opus"),
                    lambda: A.stream("wss://x", metadata={"k": "x" * 5000}),
                    lambda: A.forward([]), lambda: A.forward(["010"] * 6),
                    lambda: A.forward([("01011112222", 4)]), lambda: A.forward([("01011112222", 61)]),
                    lambda: A.forward([("01011112222", 60)] * 4)):
            with self.assertRaises(ValueError):
                bad()


if __name__ == "__main__":
    unittest.main()
