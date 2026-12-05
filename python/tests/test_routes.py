"""Route table test: every 0.2.0 method hits the documented method and path. No network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from test_client import make  # noqa: E402

# (method name, positional args, has body, has query, HTTP method, path)
ROUTES = [
    ('list_plans', [], False, False, 'GET', '/group/plans'),
    ('get_group', [7], False, False, 'GET', '/group/7'),
    ('update_group', [7], True, False, 'PATCH', '/group/7'),
    ('get_ai_usage', [7], False, True, 'GET', '/group/7/ai-usage'),
    ('get_call_forward', [7], False, False, 'GET', '/group/7/call-forward'),
    ('update_call_forward', [7], True, False, 'PATCH', '/group/7/call-forward'),
    ('add_member', [7], True, False, 'POST', '/group/7/member'),
    ('remove_member', [7, 8], False, False, 'DELETE', '/group/7/member/8'),
    ('update_member_call_receive', [7, 8], True, False, 'PATCH', '/group/7/member/8/call-receive'),
    ('get_budget', [7], False, False, 'GET', '/group/7/budget'),
    ('set_budget', [7], True, False, 'PUT', '/group/7/budget'),
    ('get_call_announcement', [7], False, False, 'GET', '/group/7/call-announcement'),
    ('set_call_announcement', [7], True, False, 'PUT', '/group/7/call-announcement'),
    ('delete_call_announcement_audio', [7], False, False, 'DELETE', '/group/7/call-announcement/audio'),
    ('get_number_quote', [7], False, True, 'GET', '/group/7/numbers/quote'),
    ('add_number', [7], True, False, 'POST', '/group/7/numbers'),
    ('release_number', [7, '07012345678'], False, False, 'DELETE', '/group/7/numbers/07012345678'),
    ('get_number_routing', [7, '07012345678'], False, False, 'GET', '/group/7/numbers/07012345678/routing'),
    ('set_number_routing', [7, '07012345678'], True, False, 'PUT', '/group/7/numbers/07012345678/routing'),
    ('test_number_routing', [7, '07012345678'], True, False, 'POST', '/group/7/numbers/07012345678/routing/test'),
    ('create_agent', [7], True, False, 'POST', '/group/7/agent'),
    ('update_agent', [7, 3], True, False, 'PATCH', '/group/7/agent/3'),
    ('delete_agent', [7, 3], False, False, 'DELETE', '/group/7/agent/3'),
    ('list_agent_revisions', [7, 3], False, True, 'GET', '/group/7/agent/3/revision'),
    ('list_voice_models', [7], False, False, 'GET', '/group/7/voice-model'),
    ('list_agent_channels', [7, 3], False, False, 'GET', '/group/7/agent/3/channel'),
    ('set_agent_channels', [7, 3], True, False, 'PUT', '/group/7/agent/3/channel'),
    ('list_agent_manuals', [7, 3], False, False, 'GET', '/group/7/agent/3/manual'),
    ('create_agent_manual', [7, 3], True, False, 'POST', '/group/7/agent/3/manual'),
    ('update_agent_manual', [7, 3, 4], True, False, 'PATCH', '/group/7/agent/3/manual/4'),
    ('delete_agent_manual', [7, 3, 4], False, False, 'DELETE', '/group/7/agent/3/manual/4'),
    ('list_agent_tools', [7, 3], False, False, 'GET', '/group/7/agent/3/tool'),
    ('create_agent_tool', [7, 3], True, False, 'POST', '/group/7/agent/3/tool'),
    ('update_agent_tool', [7, 3, 5], True, False, 'PATCH', '/group/7/agent/3/tool/5'),
    ('refresh_agent_tool', [7, 3, 5], False, False, 'POST', '/group/7/agent/3/tool/5/refresh'),
    ('test_agent_tool', [7, 3, 5], True, False, 'POST', '/group/7/agent/3/tool/5/test'),
    ('delete_agent_tool', [7, 3, 5], False, False, 'DELETE', '/group/7/agent/3/tool/5'),
    ('stop_ai_outbound_recording', [7, 'req-1'], False, False, 'POST', '/group/7/ai-outbound/calls/req-1/recording/stop'),
    ('list_call_events', [7, 'call-1'], False, True, 'GET', '/group/7/calls/call-1/events'),
    ('delete_call_history', [7, 'h-1'], False, False, 'DELETE', '/group/7/call-history/h-1'),
    ('erase_counterpart_records', [7], True, False, 'POST', '/group/7/call-history/counterpart-erasure'),
    ('get_call_record_privacy', [7], False, False, 'GET', '/group/7/call-record-privacy'),
    ('set_call_record_privacy', [7], True, False, 'PUT', '/group/7/call-record-privacy'),
    ('get_message_retention', [7], False, False, 'GET', '/group/7/message-retention'),
    ('set_message_retention', [7], True, False, 'PUT', '/group/7/message-retention'),
    ('create_media_stream_call', [7], True, False, 'POST', '/group/7/media-stream/calls'),
    ('get_media_stream_call', [7, 'call-1'], False, False, 'GET', '/group/7/media-stream/calls/call-1'),
    ('terminate_media_stream_call', [7, 'call-1'], False, False, 'POST', '/group/7/media-stream/calls/call-1/termination'),
    ('transfer_media_stream_call', [7, 'call-1'], True, False, 'POST', '/group/7/media-stream/calls/call-1/transfer'),
    ('list_media_stream_inbound', [7], False, False, 'GET', '/group/7/media-stream/inbound'),
    ('set_media_stream_inbound', [7, '07012345678'], True, False, 'PUT', '/group/7/media-stream/inbound/07012345678'),
    ('delete_media_stream_inbound', [7, '07012345678'], False, False, 'DELETE', '/group/7/media-stream/inbound/07012345678'),
    ('list_sip_trunks', [7], False, False, 'GET', '/group/7/sip-trunks'),
    ('create_sip_trunk', [7], True, False, 'POST', '/group/7/sip-trunks'),
    ('update_sip_trunk', [7, 6], True, False, 'PATCH', '/group/7/sip-trunks/6'),
    ('reissue_sip_trunk_credential', [7, 6], False, False, 'POST', '/group/7/sip-trunks/6/credential/reissue'),
    ('delete_sip_trunk', [7, 6], False, False, 'DELETE', '/group/7/sip-trunks/6'),
    ('list_group_webhooks', [7], False, False, 'GET', '/group/7/webhook'),
    ('set_group_webhook', [7], True, False, 'PUT', '/group/7/webhook'),
    ('delete_group_webhook', [7, 'CALL_COMPLETED'], False, False, 'DELETE', '/group/7/webhook/CALL_COMPLETED'),
    ('test_group_webhook', [7], True, False, 'POST', '/group/7/webhook/test'),
    ('get_group_webhook_secret', [7], False, False, 'GET', '/group/7/webhook/secret'),
    ('rotate_group_webhook_secret', [7], False, False, 'POST', '/group/7/webhook/secret/rotate'),
    ('list_kakao_templates', [], False, True, 'GET', '/message/kakao/templates'),
    ('send_kakao_message', [], True, False, 'POST', '/message/kakao/send'),
    ('get_kakao_message_result', ['c1'], False, True, 'GET', '/message/kakao/send-result/c1'),
    ('list_kakao_messages', [], False, True, 'GET', '/message/kakao/messages'),
    ('list_chats', [], False, True, 'GET', '/chat'),
    ('send_chat', [], True, False, 'POST', '/chat'),
    ('list_chat_rooms', [7], False, True, 'GET', '/chat-room'),
    ('get_chat_room', [9], False, True, 'GET', '/chat-room/9'),
    ('create_chat_room', [], True, False, 'POST', '/chat-room'),
    ('delete_chat_room', [9], False, False, 'DELETE', '/chat-room/9'),
    ('set_web_chat_suggestions', [], True, False, 'PUT', '/web-chat/suggestions'),
    ('get_credit_summary', [], False, False, 'GET', '/payment/credit/summary'),
    ('list_credit_history', [], False, True, 'GET', '/payment/credit/history'),
    ('get_group_usage', [7], False, True, 'GET', '/payment/group/7/usage'),
]


class RouteTests(unittest.TestCase):
    def test_every_route(self):
        for name, args, has_body, has_query, http, path in ROUTES:
            with self.subTest(name=name):
                kat, t = make((200, {"code": "0", "message": "Success", "result": {"ok": True}}))
                fn = getattr(kat, name)
                if has_body:
                    out = fn(*args, {"a": 1})
                elif has_query:
                    out = fn(*args, page=2)
                else:
                    out = fn(*args)
                self.assertEqual(t.last["method"], http)
                self.assertEqual(t.last["url"].split("?")[0], "https://api.test" + path)
                if has_body:
                    self.assertEqual(t.last_json(), {"a": 1})
                if has_query:
                    self.assertEqual(t.last_query().get("page"), "2")
                if name in ("add_number", "create_media_stream_call"):
                    self.assertTrue(t.last["headers"]["Idempotency-Key"])
                if name == "list_chat_rooms":
                    self.assertEqual(t.last_query()["groupId"], "7")
                if http == "DELETE" and name != "delete_call_announcement_audio":
                    self.assertIsNone(out)
                else:
                    self.assertEqual(out, {"ok": True})

    def test_route_count(self):
        self.assertEqual(len(ROUTES), 77)


class RetryTests(unittest.TestCase):
    def _kat(self, *responses):
        kat, t = make(*responses)
        waits = []
        kat._sleep = waits.append
        return kat, t, waits

    def test_get_retries_503_then_succeeds(self):
        kat, t, waits = self._kat((503, "busy"), (200, [{"id": 1}]))
        self.assertEqual(kat.list_groups(), [{"id": 1}])
        self.assertEqual(len(t.calls), 2)
        self.assertEqual(waits, [0.5])

    def test_post_is_not_retried_on_503(self):
        from katcloud import KatError

        kat, t, waits = self._kat((503, "busy"), (200, "c1"))
        with self.assertRaises(KatError):
            kat.send_message("01012345678", "hi", from_number="07012345678")
        self.assertEqual(len(t.calls), 1)
        self.assertEqual(waits, [])

    def test_post_is_retried_on_429(self):
        kat, t, waits = self._kat((429, {"message": "slow down"}), (200, "c1"))
        self.assertEqual(kat.send_message("01012345678", "hi", from_number="07012345678"), "c1")
        self.assertEqual(len(t.calls), 2)

    def test_gives_up_after_max_retries(self):
        from katcloud import KatError

        kat, t, waits = self._kat((503, "x"), (503, "x"), (503, "x"), (200, []))
        with self.assertRaises(KatError) as cm:
            kat.list_groups()
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(len(t.calls), 3)
        self.assertEqual(waits, [0.5, 1.0])

    def test_max_retries_zero(self):
        from katcloud import Client, KatError
        from test_client import FakeTransport

        t = FakeTransport((503, "x"), (200, []))
        kat = Client(api_key="zpa.1.secret", base_url="https://api.test", transport=t, max_retries=0)
        with self.assertRaises(KatError):
            kat.list_groups()
        self.assertEqual(len(t.calls), 1)


if __name__ == "__main__":
    unittest.main()
