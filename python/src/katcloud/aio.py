"""Async client for KAT Cloud (standard library only).

``AsyncClient`` has the same methods as :class:`katcloud.Client`; each one is a
coroutine. Requests run on worker threads, so many calls can be in flight at
once without blocking the event loop::

    import asyncio
    from katcloud import AsyncClient

    async def main():
        async with AsyncClient(api_key="zpa...") as kat:
            groups, credit = await asyncio.gather(kat.list_groups(), kat.get_credit_summary())

    asyncio.run(main())
"""

import asyncio
import functools
import inspect
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

from .client import Client


class AsyncClient:
    """Async version of :class:`katcloud.Client`. Takes the same arguments.

    ``max_concurrency`` limits how many requests run at the same time (default 10).
    """

    def __init__(self, *args: Any, max_concurrency: int = 10, **kwargs: Any) -> None:
        self._client = Client(*args, **kwargs)
        self._executor: Optional[ThreadPoolExecutor] = ThreadPoolExecutor(
            max_workers=max(1, int(max_concurrency)), thread_name_prefix="katcloud"
        )

    @property
    def sync(self) -> Client:
        """The underlying synchronous client."""
        return self._client

    @property
    def base_url(self) -> str:
        return self._client.base_url

    async def _run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if self._executor is None:
            raise RuntimeError("AsyncClient is closed")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, functools.partial(fn, *args, **kwargs))

    async def aclose(self) -> None:
        """Stop the worker threads. Requests already running are allowed to finish."""
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False)

    async def __aenter__(self) -> "AsyncClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()


def _make(name: str, sync_fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(sync_fn)
    async def method(self: AsyncClient, *args: Any, **kwargs: Any) -> Any:
        return await self._run(getattr(self._client, name), *args, **kwargs)

    return method


for _name, _fn in inspect.getmembers(Client, predicate=inspect.isfunction):
    if not _name.startswith("_"):
        setattr(AsyncClient, _name, _make(_name, _fn))
del _name, _fn
