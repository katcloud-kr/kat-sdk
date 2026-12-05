"""anthropic_chat(): Claude as the pipeline's text model, against a fake client. No network."""
import asyncio
import copy
import os
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from katcloud.voice import anthropic_chat  # noqa: E402


class FakeStream:
    def __init__(self, final):
        self.final = final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def __aiter__(self):
        for block in self.final.content:
            if block.type == "text":
                yield NS(type="text", text=block.text)
            else:
                yield NS(type="content_block_delta")

    async def get_final_message(self):
        return self.final


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []
        self.messages = self

    def stream(self, **body):
        self.seen.append(copy.deepcopy(body))
        return FakeStream(self.replies.pop(0))


async def collect(stream):
    return [item async for item in stream]


TOOLS = [{"name": "check_order", "description": "Look up an order.", "parameters": {"type": "object", "properties": {"id": {"type": "string"}}}}]


class AnthropicChatTests(unittest.TestCase):
    def test_text_tools_and_history(self):
        thinking = NS(type="thinking", thinking="", signature="sig")
        said = NS(type="text", text="확인해 보겠습니다.")
        use = NS(type="tool_use", id="tu_1", name="check_order", input={"id": "A1"})
        client = FakeClient(
            [
                NS(stop_reason="tool_use", content=[thinking, said, use]),
                NS(stop_reason="end_turn", content=[NS(type="text", text="배송 완료입니다.")]),
            ]
        )
        llm = anthropic_chat(client=client)
        history = [
            {"role": "system", "content": "가게 상담원입니다."},
            {"role": "assistant", "content": "안녕하세요."},
            {"role": "user", "content": "주문 A1 어디쯤이에요?"},
        ]
        first = asyncio.run(collect(llm.stream(history, TOOLS)))
        self.assertEqual(first, [("text", "확인해 보겠습니다."), ("tool_calls", [{"id": "tu_1", "name": "check_order", "arguments": '{"id": "A1"}'}])])
        sent = client.seen[0]
        self.assertEqual((sent["model"], sent["system"], sent["output_config"]), ("claude-haiku-5-5", "가게 상담원입니다.", {"effort": "low"}))
        self.assertEqual(sent["tools"], [{"name": "check_order", "description": "Look up an order.", "input_schema": TOOLS[0]["parameters"]}])
        self.assertEqual([m["role"] for m in sent["messages"]], ["user", "assistant", "user"])

        history.append(
            {
                "role": "assistant",
                "content": "확인해 보겠습니다.",
                "tool_calls": [{"id": "tu_1", "type": "function", "function": {"name": "check_order", "arguments": '{"id": "A1"}'}}],
            }
        )
        history.append({"role": "tool", "tool_call_id": "tu_1", "content": "배송 완료"})
        self.assertEqual(asyncio.run(collect(llm.stream(history, TOOLS))), [("text", "배송 완료입니다.")])
        turns = client.seen[1]["messages"]
        self.assertEqual([b.type for b in turns[3]["content"]], ["thinking", "text", "tool_use"])
        self.assertEqual(turns[3]["content"][0].signature, "sig")
        self.assertEqual(turns[4], {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "배송 완료"}]})

    def test_rebuilt_turn_refusal_and_cut_off(self):
        client = FakeClient(
            [
                NS(stop_reason="end_turn", content=[NS(type="text", text="네.")]),
                NS(stop_reason="refusal", content=[]),
                NS(stop_reason="max_tokens", content=[NS(type="tool_use", id="tu_9", name="check_order", input={})]),
            ]
        )
        llm = anthropic_chat(client=client, model="claude-haiku-5-5", effort=None, max_tokens=500, options={"temperature": 0})
        history = [
            {"role": "user", "content": "주문 확인"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "old", "type": "function", "function": {"name": "check_order", "arguments": "not json"}}]},
            {"role": "tool", "tool_call_id": "old", "content": ""},
            {"role": "user", "content": "여보세요?"},
        ]
        self.assertEqual(asyncio.run(collect(llm.stream(history, []))), [("text", "네.")])
        sent = client.seen[0]
        self.assertEqual((sent["model"], sent["max_tokens"], sent["temperature"]), ("claude-haiku-5-5", 500, 0))
        self.assertTrue("output_config" not in sent and "tools" not in sent and "system" not in sent)
        self.assertEqual(
            sent["messages"],
            [
                {"role": "user", "content": [{"type": "text", "text": "주문 확인"}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "old", "name": "check_order", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "old", "content": "ok"}, {"type": "text", "text": "여보세요?"}]},
            ],
        )
        with self.assertRaises(RuntimeError):
            asyncio.run(collect(llm.stream(history, [])))
        self.assertEqual(asyncio.run(collect(llm.stream(history, TOOLS))), [])


if __name__ == "__main__":
    unittest.main()
