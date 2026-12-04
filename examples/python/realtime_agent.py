"""OpenAI Realtime 상담원 + 도구 하나(주문 조회). 상담원이 통화를 끝내거나 직원에게 넘길 수 있습니다.

    set OPENAI_API_KEY=sk-...
    set KATCLOUD_WEBHOOK_SECRET=whsec_...
    set TRANSFER_TO=01012345678            (선택: 넘겨받을 직원 번호)
    python examples/python/realtime_agent.py

모델 사용료가 생깁니다. 서버 주소(wss://)를 번호의 streamUrl 로 넣으세요.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud.voice import MediaStreamServer, openai_realtime  # noqa: E402


async def check_order(order_id: str) -> dict:
    """Look up an order by its number and return its delivery status."""
    return {"order_id": order_id, "status": "배송 중", "eta": "내일 오전"}  # 실제로는 DB·API 조회


handler = openai_realtime(
    api_key=os.environ["OPENAI_API_KEY"],
    instructions="당신은 온라인 쇼핑몰 상담원입니다. 한국어로 짧게 답하세요. 주문 문의는 check_order 로 확인하세요.",
    greeting="안녕하세요, 쇼핑몰 고객센터입니다. 무엇을 도와드릴까요?",
    tools=[check_order],
    transfer_to=[os.environ["TRANSFER_TO"]] if os.environ.get("TRANSFER_TO") else None,
)

if __name__ == "__main__":
    MediaStreamServer(handler, port=8080, secret=os.environ.get("KATCLOUD_WEBHOOK_SECRET") or None).run()
