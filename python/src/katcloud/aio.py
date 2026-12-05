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
from typing import Any, AsyncIterator, Callable, Dict, Optional

from .client import Client, _Pager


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

    # Iterators are async generators: each page is fetched on a worker thread.

    async def _pages(self, pager: _Pager, path: str) -> AsyncIterator[Any]:
        q = pager.next_query()
        while q is not None:
            page = await self._run(self._client.request, "GET", path, query=q)
            for item in pager.take(page):
                yield item
            q = pager.next_query()

    async def iter_call_history(
        self,
        group_id: int,
        channel_id: Optional[int] = None,
        phone_number: Optional[str] = None,
        keyword: Optional[str] = None,
        updated_after: Optional[str] = None,
        include_tracks: Optional[bool] = None,
        page_size: int = 100,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Async version of :meth:`katcloud.Client.iter_call_history`: ``async for call in ...``."""
        query = {
            "groupId": group_id,
            "channelId": channel_id,
            "phoneNumber": phone_number,
            "keyword": keyword,
            "updatedAfter": updated_after,
            "includeTracks": True if include_tracks else None,
        }
        async for item in self._pages(_Pager("call_history", query, page_size), "/call-history"):
            yield item

    async def iter_ai_outbound_calls(
        self, group_id: int, status: Optional[str] = None, page_size: int = 100
    ) -> AsyncIterator[Dict[str, Any]]:
        """Async version of :meth:`katcloud.Client.iter_ai_outbound_calls`."""
        path = f"/group/{Client._seg(group_id)}/ai-outbound/calls"
        async for item in self._pages(_Pager("ai_outbound", {"status": status}, page_size), path):
            yield item

    async def iter_kakao_messages(
        self,
        group_id: Optional[int] = None,
        result_status: Optional[str] = None,
        sent_from: Optional[str] = None,
        sent_to: Optional[str] = None,
        page_size: int = 100,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Async version of :meth:`katcloud.Client.iter_kakao_messages`."""
        query = {"groupId": group_id, "resultStatus": result_status, "from": sent_from, "to": sent_to}
        async for item in self._pages(_Pager("kakao", query, page_size), "/message/kakao/messages"):
            yield item


def _make(name: str, sync_fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(sync_fn)
    async def method(self: AsyncClient, *args: Any, **kwargs: Any) -> Any:
        return await self._run(getattr(self._client, name), *args, **kwargs)

    return method


for _name, _fn in inspect.getmembers(Client, predicate=inspect.isfunction):
    # generators (iter_*) have hand-written async generator versions above
    if not _name.startswith("_") and not inspect.isgeneratorfunction(_fn):
        setattr(AsyncClient, _name, _make(_name, _fn))
del _name, _fn
