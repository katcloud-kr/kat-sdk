"""문자 보내기 + 결과 조회.

    set KATCLOUD_API_KEY=zpa...
    python examples/python/send_sms.py 07012345678 01098765432 "예약이 확정되었습니다."
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud import Client, KatError  # noqa: E402

if len(sys.argv) != 4:
    sys.exit("사용법: python send_sms.py <발신번호> <수신번호> <내용>")
from_number, to, text = sys.argv[1:]

kat = Client()  # KATCLOUD_API_KEY 사용
try:
    sent = kat.send_message(to, text, from_number=from_number)
    chat_id = sent.get("chatId") if isinstance(sent, dict) else sent
    print("chatId", chat_id)
    # 최종 결과는 SEND_RESULT 웹훅이 권장. 직접 확인하려면:
    print(kat.get_message_result(chat_id))
except KatError as e:
    sys.exit(f"{e.status} {e.code}: {e.message}")
