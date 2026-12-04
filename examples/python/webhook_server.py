"""KAT Cloud 웹훅 수신 예제 (표준 라이브러리 http.server).

    set PYTHONPATH=python/src
    set KATCLOUD_WEBHOOK_SECRET=whsec_...
    python examples/python/webhook_server.py

비밀값은 GET /webhook/secret (또는 `kat webhook secret`) 으로 받습니다.
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud import WebhookSignatureError, construct_event  # noqa: E402

SECRET = os.environ["KATCLOUD_WEBHOOK_SECRET"]
PORT = int(os.environ.get("PORT", "3000"))
MAX_BODY = 5 * 1024 * 1024
processed = set()  # 데모용. 운영에서는 eventId 를 DB 고유 키로 저장하세요.


def handle(event):
    t = event.get("eventType")
    data = event.get("data") or {}
    if t == "CALL_COMPLETED":
        print("통화 완료", data.get("callHistoryId"), data.get("summary"))
    elif t == "AI_OUTBOUND":
        print("AI 발신", data.get("type"), data.get("requestId"), data.get("status") or data.get("analysisStatus"))
    else:
        print(t, "(test)" if event.get("isTest") else "", json.dumps(data, ensure_ascii=False))


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/webhook":
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self.send_response(413)
            self.end_headers()
            return
        raw = self.rfile.read(length)  # 파싱 전 원문 그대로 검증한다
        try:
            event = construct_event(raw, self.headers, SECRET)
        except WebhookSignatureError:
            self.send_response(401)
            self.end_headers()
            return
        except ValueError:
            self.send_response(400)
            self.end_headers()
            return
        if event.get("eventId") not in processed:
            try:
                handle(event)
                processed.add(event.get("eventId"))
            except Exception as e:  # 2xx 가 아니면 KAT 가 다시 보낸다 (최대 3번)
                print("처리 실패", e)
                self.send_response(500)
                self.end_headers()
                return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")


if __name__ == "__main__":
    print(f"listening on http://localhost:{PORT}/webhook")
    HTTPServer(("", PORT), Handler).serve_forever()
