import hashlib
import hmac
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud import WebhookSignatureError, compute_signature, construct_event, verify_signature  # noqa: E402

SECRET = "whsec_" + "3f" * 32
BODY = b'{"eventId":"6c1f","eventType":"INTAKE","timestamp":"2026-11-01T06:00:00.000Z","data":{}}'
TS = "1793512800"


class WebhookTests(unittest.TestCase):
    def test_matches_documented_algorithm(self):
        expected = "v1=" + hmac.new(SECRET.encode(), (TS + ".").encode() + BODY, hashlib.sha256).hexdigest()
        self.assertEqual(compute_signature(SECRET, TS, BODY), expected)

    def test_valid(self):
        sig = compute_signature(SECRET, TS, BODY)
        self.assertTrue(verify_signature(BODY, TS, sig, SECRET, now=int(TS) + 10))

    def test_tampered_body(self):
        sig = compute_signature(SECRET, TS, BODY)
        self.assertFalse(verify_signature(BODY + b" ", TS, sig, SECRET, now=int(TS)))

    def test_wrong_secret(self):
        sig = compute_signature(SECRET, TS, BODY)
        self.assertFalse(verify_signature(BODY, TS, sig, "whsec_other", now=int(TS)))

    def test_stale_timestamp(self):
        sig = compute_signature(SECRET, TS, BODY)
        self.assertFalse(verify_signature(BODY, TS, sig, SECRET, now=int(TS) + 301))
        self.assertTrue(verify_signature(BODY, TS, sig, SECRET, now=int(TS) + 300))

    def test_missing_or_bad_headers(self):
        self.assertFalse(verify_signature(BODY, None, "v1=x", SECRET))
        self.assertFalse(verify_signature(BODY, TS, None, SECRET))
        self.assertFalse(verify_signature(BODY, "abc", "v1=x", SECRET))

    def test_rotation_accepts_any_secret(self):
        sig = compute_signature(SECRET, TS, BODY)
        self.assertTrue(verify_signature(BODY, TS, sig, ["whsec_new", SECRET], now=int(TS)))

    def test_construct_event_case_insensitive_headers(self):
        sig = compute_signature(SECRET, TS, BODY)
        event = construct_event(
            BODY, {"x-webhook-timestamp": TS, "x-webhook-signature": sig}, SECRET, now=int(TS)
        )
        self.assertEqual(event["eventType"], "INTAKE")
        with self.assertRaises(WebhookSignatureError):
            construct_event(BODY, {"X-Webhook-Timestamp": TS, "X-Webhook-Signature": "v1=00"}, SECRET, now=int(TS))


if __name__ == "__main__":
    unittest.main()
