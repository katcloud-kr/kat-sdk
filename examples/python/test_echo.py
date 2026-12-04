"""FakePhone 으로 echo_server.handle 을 시험합니다. 공개 주소·터널·전화 없이 로컬에서 끝납니다.

    python -m unittest examples/python/test_echo.py
"""

import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from echo_server import handle  # noqa: E402
from katcloud.voice import FakePhone, MediaStreamServer  # noqa: E402


class EchoTest(unittest.TestCase):
    def test_echo_and_hang_up_with_key_1(self):
        async def go():
            async with MediaStreamServer(handle, host="127.0.0.1", port=0) as server:
                async with FakePhone(server, from_number="01012345678") as phone:
                    await phone.send_audio(b"\x11" * 800)  # 100 ms, 20 ms 씩 실제 통화 속도로
                    heard = await phone.wait_for_audio(0.1)
                    await phone.press("1")
                    code = await phone.wait_closed()
                    return heard, code

        heard, code = asyncio.run(go())
        self.assertEqual(heard, b"\x11" * 800)
        self.assertEqual(code, 1000)  # 서버가 정상 종료


if __name__ == "__main__":
    unittest.main()
