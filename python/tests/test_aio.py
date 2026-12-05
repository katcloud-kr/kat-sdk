"""AsyncClient: same methods as Client, real concurrency, errors pass through. No network."""
import asyncio
import inspect
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from katcloud import AsyncClient, Client, KatError  # noqa: E402
from test_client import FakeTransport  # noqa: E402


def make(*responses, **kw):
    t = FakeTransport(*responses)
    return AsyncClient(api_key="zpa.1.secret", base_url="https://api.test/", transport=t, **kw), t


def slow_transport(seconds, active, lock):
    def slow(method, url, headers, body, timeout):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(seconds)
        with lock:
            active["now"] -= 1
        return 200, {}, b"[]"

    return slow


class AsyncTests(unittest.TestCase):
    def test_has_every_public_method(self):
        sync_names = {n for n, f in inspect.getmembers(Client, inspect.isfunction) if not n.startswith("_")}
        self.assertGreater(len(sync_names), 90)
        for name in sync_names:
            if inspect.isgeneratorfunction(getattr(Client, name)):
                self.assertTrue(inspect.isasyncgenfunction(getattr(AsyncClient, name)), name)
            else:
                self.assertTrue(inspect.iscoroutinefunction(getattr(AsyncClient, name)), name)

    def test_call_and_unwrap(self):
        async def go():
            kat, t = make((200, {"code": "0", "message": "Success", "result": [{"id": 1}]}))
            async with kat:
                out = await kat.list_groups()
            return out, t

        out, t = asyncio.run(go())
        self.assertEqual(out, [{"id": 1}])
        self.assertEqual(t.last["url"], "https://api.test/group")
        self.assertEqual(t.last["headers"]["x-api-key"], "zpa.1.secret")

    def test_arguments_pass_through(self):
        async def go():
            kat, t = make((200, "c1"))
            async with kat:
                out = await kat.send_message("01012345678", "hi", from_number="07012345678")
            return out, t

        out, t = asyncio.run(go())
        self.assertEqual(out, "c1")
        self.assertIn("01012345678", t.last_json().values())

    def test_error_passes_through(self):
        async def go():
            kat, _ = make((403, {"status": 403, "code": "AU017", "message": "no"}))
            async with kat:
                await kat.get_group(1)

        with self.assertRaises(KatError) as cm:
            asyncio.run(go())
        self.assertEqual(cm.exception.code, "AU017")

    def test_requests_run_concurrently(self):
        active = {"now": 0, "max": 0}
        slow = slow_transport(0.15, active, threading.Lock())

        async def go():
            async with AsyncClient(api_key="zpa.1.secret", base_url="https://api.test", transport=slow) as kat:
                started = time.monotonic()
                await asyncio.gather(*[kat.list_groups() for _ in range(5)])
                return time.monotonic() - started

        elapsed = asyncio.run(go())
        self.assertGreaterEqual(active["max"], 3)
        self.assertLess(elapsed, 0.6)  # 5 x 0.15s in sequence would be 0.75s

    def test_max_concurrency(self):
        active = {"now": 0, "max": 0}
        slow = slow_transport(0.05, active, threading.Lock())

        async def go():
            async with AsyncClient(
                api_key="zpa.1.secret", base_url="https://api.test", transport=slow, max_concurrency=2
            ) as kat:
                await asyncio.gather(*[kat.list_groups() for _ in range(6)])

        asyncio.run(go())
        self.assertEqual(active["max"], 2)

    def test_closed_client_refuses(self):
        async def go():
            kat, _ = make((200, []))
            await kat.aclose()
            await kat.list_groups()

        with self.assertRaises(RuntimeError):
            asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
