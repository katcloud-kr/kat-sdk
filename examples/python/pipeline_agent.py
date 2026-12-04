"""음성 인식 + 글 모델 + 음성 합성을 이어 붙인 상담원(모두 OpenAI). 인사말은 쓴 그대로 읽습니다.

    set OPENAI_API_KEY=sk-...
    set KATCLOUD_WEBHOOK_SECRET=whsec_...
    python examples/python/pipeline_agent.py

dtmf=True 라서 발신 통화에서 ARS 메뉴 번호를 누를 수 있고, 발신자가 누른 키도 모델에 전달됩니다.
모델 사용료가 생깁니다.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud.voice import MediaStreamServer, openai_chat, openai_stt, openai_tts, pipeline  # noqa: E402

key = os.environ["OPENAI_API_KEY"]
handler = pipeline(
    stt=openai_stt(api_key=key, language="ko"),
    llm=openai_chat(api_key=key, model="gpt-4o-mini"),
    tts=openai_tts(api_key=key, voice="alloy"),
    instructions="당신은 병원 예약 상담원입니다. 한국어로 한두 문장씩 답하세요.",
    greeting="안녕하세요, 예약 상담입니다. 원하시는 날짜를 말씀해 주세요.",
    dtmf=True,
    on_event=lambda call, event: print(event["type"], event.get("text") or event.get("name") or event.get("digit") or ""),
)

if __name__ == "__main__":
    MediaStreamServer(handler, port=8080, secret=os.environ.get("KATCLOUD_WEBHOOK_SECRET") or None).run()
