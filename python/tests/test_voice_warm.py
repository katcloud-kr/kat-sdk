"""Warm transfer: brief the staff member before the caller is connected. Loopback only, driven by FakePhone."""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import _voice_tools  # noqa: E402
from katcloud._voice_trace import CallTrace  # noqa: E402
from katcloud.voice import (  # noqa: E402
    FakePhone,
    MediaStreamServer,
    StreamEvent,
    openai_chat,
    openai_stt,
    openai_tts,
    pipeline,
)
from katcloud import voice  # noqa: E402
from katcloud.voice import check_bridge_timeout  # noqa: E402
from test_voice import run  # noqa: E402
from test_voice_pipeline import Services, tool_call  # noqa: E402

STAFF = "01012345678"
SUMMARY = "김민수 고객님이 주문 A1 환불을 요청하십니다."


class LowLevelTests(unittest.TestCase):
    def test_messages_tracks_and_briefing(self):
        seen = {}

        async def handler(call):
            await call.transfer(STAFF, on_fail="resume")  # a direct transfer stays as it was
            await call.transfer(STAFF, {"number": "0212345678", "timeoutSec": 15}, on_fail="resume", warm=True, bridge_timeout=20)
            await call.transfer(STAFF, warm=True)
            async for event in call:
                if event.type == "transfer.answered":
                    seen["briefing"] = call.briefing
                    await call.send_audio(b"\x01" * 160)  # reaches only the staff member
                elif event.type == "media":
                    seen.setdefault("tracks", []).append(event.track)
                    if event.track == "agent":
                        await call.cancel_transfer()
                elif event.type == "transfer.failed":
                    seen["after_failed"] = (call.briefing, call.transfer_result)
                    await call.bridge_transfer()
                    return

        async def go():
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                async with FakePhone(server) as phone:
                    await phone.wait_for(lambda m: m["event"] == "transfer" and m["transfer"].get("mode") is None)
                    await phone.wait_for("transfer")
                    await phone.wait_for("transfer")
                    await phone.answer_transfer(STAFF, warm=True, bridge_timeout=20)
                    await phone.wait_for("media")
                    await phone.send_audio(b"\x02" * 160, track="agent")
                    await phone.wait_for("transfer.cancel")
                    await phone.send_event("transfer.failed", {"reason": "CANCELLED", "mode": "warm", "resumed": True})
                    await phone.wait_for("transfer.bridge")
                    await phone.wait_closed()
                    return phone.messages

        messages = run(go())
        transfers = [m["transfer"] for m in messages if m["event"] == "transfer"]
        self.assertEqual(transfers[0], {"targets": [{"number": STAFF}], "onFail": "resume"})
        self.assertEqual(
            transfers[1],
            {
                "targets": [{"number": STAFF}, {"number": "0212345678", "timeoutSec": 15}],
                "onFail": "resume",
                "mode": "warm",
                "bridgeTimeoutSec": 20,
            },
        )
        self.assertEqual(transfers[2], {"targets": [{"number": STAFF}], "onFail": "hangup", "mode": "warm"})
        self.assertEqual([m["event"] for m in messages if m["event"].startswith("transfer.")], ["transfer.cancel", "transfer.bridge"])
        self.assertTrue(all(set(m) == {"event", "streamSid"} for m in messages if m["event"].startswith("transfer.")))
        self.assertEqual(seen, {"briefing": True, "tracks": ["agent"], "after_failed": (False, "failed:CANCELLED")})

    def test_bridged_event_and_result(self):
        seen = []

        async def handler(call):
            seen.append(call.transfer_result)
            await call.transfer(STAFF, warm=True)
            async for event in call:
                if event.type.startswith("transfer.") or event.type == "stop":
                    seen.append((event.type, call.briefing, call.transfer_result))

        async def go():
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                async with FakePhone(server) as phone:
                    await phone.wait_for("transfer")
                    await phone.answer_transfer(STAFF, warm=True)
                    await asyncio.sleep(0.05)
                    await phone.bridged("timeout")

        run(go())
        self.assertEqual(
            seen,
            [
                None,
                ("transfer.answered", True, "briefing"),
                ("transfer.bridged", False, "bridged:timeout"),
                ("stop", False, "bridged:timeout"),
            ],
        )

    def test_result_on_the_call_span(self):
        class Span:
            def __init__(self):
                self.attributes, self.events = {}, []

            def set_attribute(self, key, value):
                self.attributes[key] = value

            def add_event(self, name, attributes):
                self.events.append((name, attributes))

            def end(self):
                pass

        class FakeCall:
            call_id, stream_id, transfer_result = "c1", "s1", None

        call = FakeCall()
        trace = call._trace = CallTrace(call)
        trace._span = span = Span()
        voice.Call._transfer_event(call, StreamEvent("transfer.bridged", {"transfer": {"mode": "warm", "reason": "request"}}))
        trace.finish()
        self.assertEqual(span.attributes, {"katcloud.transfer_result": "bridged:request"})
        self.assertEqual(span.events, [("transfer bridged", {"katcloud.reason": "request"})])

    def test_audio_leaves_out_the_staff_member(self):
        heard = []

        async def handler(call):
            async for chunk in call.audio():
                heard.append(chunk[:1])

        async def go():
            async with MediaStreamServer(handler, host="127.0.0.1", port=0) as server:
                async with FakePhone(server) as phone:
                    await phone.send_audio(b"\x03" * 160, realtime=False)
                    await phone.send_audio(b"\x04" * 160, realtime=False, track="agent")
                    await phone.send_audio(b"\x05" * 160, realtime=False)
                    await asyncio.sleep(0.2)

        run(go())
        self.assertEqual(heard, [b"\x03", b"\x05"])

    def test_event_track(self):
        self.assertEqual(StreamEvent("media", {"media": {"payload": ""}}).track, "inbound")
        self.assertEqual(StreamEvent("media", {"media": {"track": "agent"}}).track, "agent")
        self.assertIsNone(StreamEvent("dtmf", {"dtmf": {"digit": "1"}}).track)

    def test_bridge_timeout_range(self):
        self.assertEqual(check_bridge_timeout(1), 1)
        self.assertEqual(check_bridge_timeout(120.0), 120)
        for bad in (0, 121, 2.5, True, "30", None):
            with self.assertRaises(ValueError):
                check_bridge_timeout(bad)
        with self.assertRaises(ValueError):
            pipeline(stt=None, llm=None, tts=None, instructions="x", transfer_to=[STAFF], warm_transfer=True, bridge_timeout=0)

    def test_failure_notes(self):
        note = _voice_tools.transfer_failed_note
        self.assertEqual(note(StreamEvent("transfer.failed", {"transfer": {"reason": "NO_TARGET_ANSWERED"}})), _voice_tools.TRANSFER_FAILED)
        self.assertEqual(
            note(StreamEvent("transfer.failed", {"transfer": {"reason": "AGENT_HANGUP", "mode": "warm"}})),
            _voice_tools.WARM_AGENT_HANGUP,
        )
        self.assertEqual(
            note(StreamEvent("transfer.failed", {"transfer": {"reason": "WARM_FAILED", "mode": "warm"}})),
            _voice_tools.WARM_TRANSFER_FAILED,
        )


async def pipeline_call(replies, drive, auto_mark=True, **options):
    services = Services(replies)
    await services.start()
    events = []
    errors = []
    handler = pipeline(
        stt=openai_stt(api_key="k", url=services.stt_url),
        llm=openai_chat(api_key="k", base_url=services.http_url),
        tts=openai_tts(api_key="k", base_url=services.http_url),
        instructions="x",
        hangup=False,
        transfer_to=[STAFF],
        on_event=lambda call, event: events.append(event),
        **options,
    )
    async with MediaStreamServer(handler, host="127.0.0.1", port=0, on_error=errors.append) as server:
        async with FakePhone(server, auto_mark=auto_mark) as phone:
            await phone.silence(0.04, realtime=False)
            for _ in range(100):
                if services.stt_ws is not None:
                    break
                await asyncio.sleep(0.02)
            await services.heard("상담원 연결해 주세요")
            out = await drive(phone, services)
    await services.close()
    assert not errors, errors
    return services, events, out


def appended(services):
    return sum(1 for m in services.stt_messages if isinstance(m, dict) and m.get("type") == "input_audio_buffer.append")


class PipelineTests(unittest.TestCase):
    def test_brief_then_bridge(self):
        args = '{"message":"담당자에게 연결해 드릴게요.","summary":"%s"}' % SUMMARY
        replies = [[tool_call("transfer_call", args)]]

        async def drive(phone, services):
            transfer = await phone.wait_for("transfer")
            before = appended(services)
            await phone.answer_transfer(STAFF, warm=True, bridge_timeout=40)
            await phone.send_audio(b"\x02" * 320, realtime=False, track="agent")  # "네, 말씀하세요"
            bridge = await phone.wait_for("transfer.bridge")
            await asyncio.sleep(0.1)
            staff_frames = appended(services) - before
            await phone.bridged()  # KAT reports the bridge, then ends the stream
            return transfer, bridge, staff_frames, phone.messages

        services, events, (transfer, bridge, staff_frames, messages) = run(
            pipeline_call(replies, drive, warm_transfer=True, bridge_timeout=40)
        )
        spec = services.chat[0]["tools"][0]["function"]
        self.assertEqual(spec["name"], "transfer_call")
        self.assertEqual(spec["parameters"]["required"], ["message", "summary"])
        self.assertEqual(
            transfer["transfer"],
            {"targets": [{"number": STAFF}], "onFail": "resume", "mode": "warm", "bridgeTimeoutSec": 40},
        )
        self.assertEqual(bridge, {"event": "transfer.bridge", "streamSid": bridge["streamSid"]})
        # the caller hears the last words, the staff member the summary, then the bridge mark
        self.assertEqual([body["input"] for _, _, body in services.speech], ["담당자에게 연결해 드릴게요.", SUMMARY])
        marks = [m["mark"]["name"] for m in messages if m["event"] == "mark"]
        self.assertEqual(marks, ["katcloud:transfer_call", "katcloud:bridge"])
        events_after = messages[messages.index(transfer) + 1 :]
        self.assertIn("media", [m["event"] for m in events_after])
        self.assertEqual(staff_frames, 0)  # the staff member's voice does not reach the model
        self.assertIn({"type": "briefing", "text": SUMMARY}, events)
        self.assertEqual(events[-1], {"type": "transfer.bridged", "reason": "request"})
        self.assertEqual(len(services.chat), 1)

    def test_staff_hangs_up_before_bridge(self):
        args = '{"message":"연결해 드릴게요.","summary":"환불 문의입니다."}'
        replies = [[tool_call("transfer_call", args)], [{"content": "담당자가 받지 못했어요. 제가 도와드릴게요."}]]

        async def drive(phone, services):
            mark = await phone.wait_for("mark")
            await phone.ack_mark(mark["mark"]["name"])
            await phone.wait_for("transfer")
            await phone.answer_transfer(STAFF, warm=True)
            bridge_mark = await phone.wait_for(lambda m: m["event"] == "mark" and m["mark"]["name"] == "katcloud:bridge")
            await phone.send_event("transfer.failed", {"reason": "AGENT_HANGUP", "mode": "warm", "resumed": True})
            for _ in range(100):
                if len(services.chat) == 2:
                    break
                await asyncio.sleep(0.02)
            await phone.ack_mark(bridge_mark["mark"]["name"])  # played after all: too late to bridge
            await asyncio.sleep(0.2)
            return phone.events

        services, events, sent = run(pipeline_call(replies, drive, auto_mark=False, warm_transfer=True))
        self.assertEqual(services.chat[1]["messages"][-1], {"role": "user", "content": _voice_tools.WARM_AGENT_HANGUP})
        self.assertNotIn("transfer.bridge", sent)

    def test_no_summary_is_a_direct_transfer(self):
        replies = [[tool_call("transfer_call", '{"message":"연결해 드릴게요."}')]]

        async def drive(phone, services):
            return await phone.wait_for("transfer")

        _, _, transfer = run(pipeline_call(replies, drive, warm_transfer=True))
        self.assertEqual(transfer["transfer"], {"targets": [{"number": STAFF}], "onFail": "resume"})

    def test_off_by_default(self):
        replies = [[tool_call("transfer_call", '{"message":"연결해 드릴게요.","summary":"요약"}')]]

        async def drive(phone, services):
            transfer = await phone.wait_for("transfer")
            await phone.answer_transfer(STAFF, warm=True)  # even if KAT said warm, nothing is briefed
            await asyncio.sleep(0.2)
            return transfer, phone.events

        services, _, (transfer, sent) = run(pipeline_call(replies, drive))
        self.assertEqual(services.chat[0]["tools"][0]["function"]["parameters"]["required"], ["message"])
        self.assertEqual(transfer["transfer"], {"targets": [{"number": STAFF}], "onFail": "resume"})
        self.assertNotIn("transfer.bridge", sent)
        self.assertEqual(len(services.speech), 1)


if __name__ == "__main__":
    unittest.main()
