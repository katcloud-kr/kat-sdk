import json
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud import Client, KatError  # noqa: E402


class FakeTransport:
    """Records requests and returns queued (status, body) responses. No network."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers, "body": body})
        status, payload = self.responses.pop(0) if self.responses else (200, None)
        if payload is None:
            raw = b""
        elif isinstance(payload, (bytes, str)):
            raw = payload if isinstance(payload, bytes) else payload.encode()
        else:
            raw = json.dumps(payload).encode()
        return status, {}, raw

    @property
    def last(self):
        return self.calls[-1]

    def last_json(self):
        return json.loads(self.last["body"].decode())

    def last_query(self):
        return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.last["url"]).query))


def make(*responses):
    t = FakeTransport(*responses)
    kat = Client(api_key="zpa.1.secret", base_url="https://api.test/", transport=t)
    kat._sleep = lambda seconds: None  # no real waiting in tests
    return kat, t


class ClientTests(unittest.TestCase):
    def test_requires_key(self):
        old = os.environ.pop("KATCLOUD_API_KEY", None)
        try:
            with self.assertRaises(ValueError):
                Client(api_key=None, transport=FakeTransport())
        finally:
            if old is not None:
                os.environ["KATCLOUD_API_KEY"] = old

    def test_auth_header_and_base_url(self):
        kat, t = make((200, {"apiKeyId": 1, "groupIdList": [1]}))
        self.assertEqual(kat.auth_check()["groupIdList"], [1])
        self.assertEqual(t.last["url"], "https://api.test/auth-check")
        self.assertEqual(t.last["headers"]["x-api-key"], "zpa.1.secret")
        self.assertEqual(t.last["method"], "GET")

    def test_unwraps_success_envelope(self):
        kat, _ = make((200, {"code": "0", "message": "Success", "result": [{"id": 1}]}))
        self.assertEqual(kat.list_groups(), [{"id": 1}])

    def test_plain_body_is_returned_as_is(self):
        kat, _ = make((200, [{"id": 2, "title": "매장A"}]))
        self.assertEqual(kat.list_groups()[0]["title"], "매장A")

    def test_create_group_omits_none(self):
        kat, t = make((200, 123))
        self.assertEqual(kat.create_group(group_title="신규 매장"), 123)
        self.assertEqual(t.last["method"], "POST")
        self.assertEqual(t.last_json(), {"groupTitle": "신규 매장"})

    def test_delete_group_204(self):
        kat, t = make((204, None))
        self.assertIsNone(kat.delete_group(5))
        self.assertEqual(t.last["url"], "https://api.test/group/5")
        self.assertEqual(t.last["method"], "DELETE")

    def test_send_message(self):
        kat, t = make((200, {"code": "0", "message": "Success", "result": "a" * 32}))
        chat_id = kat.send_message("01098765432", "안녕하세요", from_number="07012345678")
        self.assertEqual(chat_id, "a" * 32)
        self.assertEqual(
            t.last_json(),
            {"toPhoneNumber": "01098765432", "content": "안녕하세요", "fromPhoneNumber": "07012345678"},
        )
        self.assertEqual(t.last["headers"]["Content-Type"], "application/json")

    def test_call_history_query(self):
        kat, t = make((200, {"data": [], "total": 0, "offset": 0, "limit": 100}))
        kat.list_call_history(1, updated_after="2026-03-12T00:00:00.000Z", limit=100)
        self.assertEqual(
            t.last_query(), {"groupId": "1", "updatedAfter": "2026-03-12T00:00:00.000Z", "limit": "100"}
        )
        kat.get_call_history("abc-1", group_id=1)
        self.assertTrue(t.last["url"].startswith("https://api.test/call-history/abc-1?"))

    def test_agents_filter(self):
        kat, t = make((200, []))
        kat.list_agents(3, direction="OUTBOUND")
        self.assertEqual(t.last_query(), {"direction": "OUTBOUND"})
        self.assertIn("/group/3/agent?", t.last["url"])

    def test_ai_outbound(self):
        kat, t = make((200, {"requestId": "r1"}), (200, {"requestId": "r1", "status": "COMPLETED"}), (200, {}), (200, {}))
        kat.create_ai_outbound_call(1, {"agentId": 9}, idempotency_key="k-1")
        self.assertEqual(t.last["url"], "https://api.test/group/1/ai-outbound/calls")
        self.assertEqual(t.last["headers"]["Idempotency-Key"], "k-1")
        self.assertEqual(t.last_json(), {"agentId": 9})
        self.assertEqual(kat.get_ai_outbound_call(1, "r1")["status"], "COMPLETED")
        kat.list_ai_outbound_calls(1, cursor="c", limit=10)
        self.assertEqual(t.last_query(), {"cursor": "c", "limit": "10"})
        kat.terminate_ai_outbound_call(1, "r1")
        self.assertTrue(t.last["url"].endswith("/group/1/ai-outbound/calls/r1/termination"))
        self.assertEqual(t.last["method"], "POST")

    def test_generated_idempotency_key(self):
        kat, t = make((200, {}))
        kat.create_ai_outbound_call(1, {})
        self.assertTrue(len(t.last["headers"]["Idempotency-Key"]) >= 32)

    def test_path_segments_are_escaped(self):
        kat, t = make((200, {}))
        kat.get_message_result("../x")
        self.assertEqual(t.last["url"], "https://api.test/message/send-result/..%2Fx")

    def test_webhook_endpoints(self):
        kat, t = make((200, {"id": 1}), (200, {"secret": "whsec_x"}), (200, {"secret": "whsec_y"}))
        kat.create_webhook("CALL_COMPLETED", "https://example.com/hook")
        self.assertEqual(t.last_json(), {"eventType": "CALL_COMPLETED", "url": "https://example.com/hook"})
        self.assertEqual(kat.get_webhook_secret()["secret"], "whsec_x")
        self.assertEqual(kat.rotate_webhook_secret()["secret"], "whsec_y")
        self.assertTrue(t.last["url"].endswith("/webhook/secret/rotate"))


class ErrorTests(unittest.TestCase):
    def test_documented_error_shape(self):
        kat, _ = make((403, {"status": 403, "code": "AU017", "message": "BUSINESS 요금제만"}))
        with self.assertRaises(KatError) as cm:
            kat.list_groups()
        e = cm.exception
        self.assertEqual((e.status, e.code, e.message), (403, "AU017", "BUSINESS 요금제만"))

    def test_field_errors(self):
        body = {"status": 400, "code": "AG011", "message": "https 주소만", "errors": [{"field": "url", "reason": "https 주소만"}]}
        kat, _ = make((400, body))
        with self.assertRaises(KatError) as cm:
            kat.list_agents(1)
        self.assertEqual(cm.exception.errors[0]["field"], "url")

    def test_studio_error_shape(self):
        kat, _ = make((400, {"statusCode": 400, "message": ["content too long"], "error": "Bad Request"}))
        with self.assertRaises(KatError) as cm:
            kat.list_groups()
        self.assertEqual(cm.exception.status, 400)
        self.assertIsNone(cm.exception.code)
        self.assertEqual(cm.exception.message, "content too long")

    def test_non_json_error(self):
        kat, _ = make((502, "Bad Gateway"), (502, "Bad Gateway"), (502, "Bad Gateway"))
        with self.assertRaises(KatError) as cm:
            kat.list_groups()
        self.assertEqual((cm.exception.status, cm.exception.message), (502, "Bad Gateway"))


if __name__ == "__main__":
    unittest.main()
