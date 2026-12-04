"""Logs and OpenTelemetry spans of a pipeline call, against fake services. Loopback only."""
import json
import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from test_voice import media, recv_json, run  # noqa: E402
from test_voice_pipeline import check_order, scenario, tool_call, until_closed  # noqa: E402

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    EXPORTER = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
    trace.set_tracer_provider(provider)
except ImportError:  # the logs are still checked
    EXPORTER = None


def failing_tool(code: str) -> str:
    """Always fails."""
    raise ValueError("no such code")


REPLIES = [
    [tool_call("check_order", '{"order_id":"A1"}')],
    [tool_call("failing_tool", '{"code":"X"}', "tc3")],
    [{"content": "주문하신 상품은 배송 완료입니다."}],
    [tool_call("hang_up", '{"message":"감사합니다. 안녕히 계세요."}', "tc2")],
]


async def drive(ws, services):
    await recv_json(ws)  # greeting
    await ws.send(json.dumps(media(b"\x11" * 160)))
    await services.heard("주문 A1 어디쯤이에요?")
    await recv_json(ws)
    await services.heard("끊어 주세요")
    await recv_json(ws)
    mark = await recv_json(ws)
    await ws.send(json.dumps({"event": "mark", "streamSid": "MZ1", "mark": mark["mark"]}))
    return await until_closed(ws)


class TraceTests(unittest.TestCase):
    def test_logs_and_spans(self):
        if EXPORTER is not None:
            EXPORTER.clear()
        with self.assertLogs("katcloud.voice", level=logging.DEBUG) as logs:
            _, events, code = run(scenario(REPLIES, drive, greeting="안녕하세요.", tools=[check_order, failing_tool]))
        self.assertEqual(code, 1000)
        text = "\n".join(logs.output)
        for expected in ("started", "tool tool=check_order", "tool failed tool=failing_tool", "first audio ms=",
                         "hang_up requested", "hanging up", "ended after", "heard '주문 A1 어디쯤이에요?'"):
            self.assertIn(expected, text)
        if EXPORTER is None:
            return
        spans = EXPORTER.get_finished_spans()
        by_name = {}
        for span in spans:
            by_name.setdefault(span.name, []).append(span)
        (call,) = by_name["katcloud.call"]
        self.assertEqual(call.attributes["katcloud.direction"], "inbound")
        self.assertEqual(call.attributes["katcloud.codec"], "PCMU")
        self.assertNotIn("from", " ".join(call.attributes))  # no phone numbers
        tools = {s.attributes["katcloud.tool"]: s for s in by_name["katcloud.tool"]}
        self.assertEqual(set(tools), {"check_order", "failing_tool"})
        self.assertEqual(tools["failing_tool"].status.status_code.name, "ERROR")
        self.assertEqual(tools["check_order"].status.status_code.name, "UNSET")
        turns = by_name["katcloud.turn"]
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0].attributes["katcloud.model_requests"], 3)
        self.assertIn("katcloud.first_audio_ms", turns[0].attributes)
        for span in tools.values():
            self.assertIn(span.parent.span_id, {t.context.span_id for t in turns})
        for turn in turns:
            self.assertEqual(turn.parent.span_id, call.context.span_id)
        self.assertEqual([e.name for e in call.events][-2:], ["hang_up requested", "hanging up"])


if __name__ == "__main__":
    unittest.main()
