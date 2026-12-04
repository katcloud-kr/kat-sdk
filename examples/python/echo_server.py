"""미디어 스트림 기본형: 발신자 목소리를 그대로 돌려주고, 키패드 1 을 누르면 통화를 끝냅니다.

    set KATCLOUD_WEBHOOK_SECRET=whsec_...   (없으면 서명 확인 없이 받음, 시험용)
    python examples/python/echo_server.py

KAT Cloud 는 공개 wss:// 주소에만 연결합니다. 이 서버(8080) 앞에 TLS 프록시나 터널을 두고
그 주소를 번호의 streamUrl 로 넣으세요. 로컬 시험은 test_echo.py(FakePhone) 로 합니다.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud.voice import MediaStreamServer  # noqa: E402


async def handle(call):
    print("통화 시작:", call.call_id, call.from_number, "->", call.to_number, call.codec)
    async for event in call:
        if event.type == "media":
            await call.send_audio(event.audio)  # 받은 20 ms 를 그대로 돌려줌
        elif event.type == "dtmf" and event.digit == "1":
            return  # 핸들러가 끝나면 통화가 끊김
    print("통화 끝:", call.call_id)


if __name__ == "__main__":
    MediaStreamServer(handle, port=8080, secret=os.environ.get("KATCLOUD_WEBHOOK_SECRET") or None).run()
