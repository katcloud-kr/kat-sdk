"""KAT Cloud API client (stdlib only).

Endpoints come from https://katcloud.kr/docs/api and the Studio API doc
(``apps/studio-api/API_DOCUMENTATION.md``). Nothing here is guessed: where the
docs do not spell out a request body, the method takes a plain ``dict`` and
passes it through (marked TODO).
"""

import datetime
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import time
import urllib.request
import uuid
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple, Union, cast

from . import __version__
from .errors import KatError
from .types import (
    Agent,
    AiOutboundAnalysis,
    AiOutboundCall,
    AuthCheck,
    AvailableNumber,
    CallHistory,
    CallHistoryPage,
    Channel,
    Group,
    MessageSendResult,
    TranscriptLine,
    Webhook,
    WebhookSecret,
    WebhookTestResult,
)

DEFAULT_BASE_URL = "https://api.katcloud.kr"

# A file to upload: a path, raw bytes, an open binary file, or ``(filename, bytes)``.
FileInput = Union[str, "os.PathLike[str]", bytes, bytearray, Any, Tuple[str, bytes]]

# (method, url, headers, body, timeout) -> (status, headers, body)
Transport = Callable[[str, str, Dict[str, str], Optional[bytes], float], Tuple[int, Mapping[str, str], bytes]]


def urllib_transport(
    method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float
) -> Tuple[int, Mapping[str, str], bytes]:
    """Default transport using ``urllib.request``."""
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()) if e.headers else {}, e.read() or b""
    except (urllib.error.URLError, OSError) as e:
        raise KatError(0, "NETWORK_ERROR", f"{method} {url} failed: {e}") from e


def _clean(params: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in params.items() if v is not None}


def _unwrap(body: Any) -> Any:
    """Strip the documented success envelope ``{"code": "0", "message", "result"}``.

    The docs say examples "may show only result", so some endpoints may answer
    without the envelope; in that case the body is returned as is.
    """
    if isinstance(body, dict) and "result" in body and "code" in body:
        return body["result"]
    return body


def _parse_error(content: bytes) -> Any:
    if not content:
        return None
    text = content.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


def _read_file(file: Any, default_name: str) -> Tuple[str, bytes]:
    """``FileInput`` -> ``(filename, bytes)``."""
    if isinstance(file, tuple) and len(file) == 2:
        return str(file[0]), bytes(file[1])
    if isinstance(file, (bytes, bytearray)):
        return default_name, bytes(file)
    if isinstance(file, (str, os.PathLike)):
        with open(file, "rb") as f:
            return os.path.basename(os.fspath(file)), f.read()
    if hasattr(file, "read"):
        data = file.read()
        name = os.path.basename(str(getattr(file, "name", "") or "")) or default_name
        return name, data if isinstance(data, bytes) else str(data).encode("utf-8")
    raise TypeError("file must be a path, bytes, a binary file object or (filename, bytes)")


def _multipart(field: str, files: Sequence[Tuple[str, bytes]]) -> Tuple[bytes, str]:
    """Build a ``multipart/form-data`` body by hand (no dependencies). Returns (body, content type)."""
    boundary = "----katcloud" + uuid.uuid4().hex
    parts: List[bytes] = []
    for name, content in files:
        safe = name.replace('"', "").replace("\r", "").replace("\n", "")
        ctype = mimetypes.guess_type(safe)[0] or "application/octet-stream"
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field}"; filename="{safe}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _write_or_return(data: bytes, path: Optional[Union[str, "os.PathLike[str]"]]) -> Union[bytes, str]:
    if path is None:
        return data
    with open(path, "wb") as f:
        f.write(data)
    return os.fspath(path)


def call_transcript(call: Mapping[str, Any]) -> List[TranscriptLine]:
    """Flatten a call history record's ``sttAI`` and ``sttDirect`` into one list.

    Each line is ``{"source": "AI" | "DIRECT", "role", "text", "timestamp"}``. AI lines come
    first, then the human part (a call handed from the AI to a person has both). ``timestamp``
    is seconds as the server sent it, or None. Empty when the call was not recorded.
    """
    out: List[TranscriptLine] = []
    for source, key in (("AI", "sttAI"), ("DIRECT", "sttDirect")):
        for line in call.get(key) or []:
            out.append(
                {
                    "source": source,
                    "role": line.get("role"),
                    "text": line.get("text"),
                    "timestamp": line.get("timestamp"),
                }
            )
    return out


def _pick_recording(call: Mapping[str, Any], source: str, track: str) -> Optional[Mapping[str, Any]]:
    if source not in ("auto", "ai", "direct"):
        raise ValueError('source must be "auto", "ai" or "direct"')
    if track not in ("mixed", "customer", "agent"):
        raise ValueError('track must be "mixed", "customer" or "agent"')
    keys = {"ai": ["recordingAI"], "direct": ["recordingDirect"], "auto": ["recordingAI", "recordingDirect"]}[source]
    for key in keys:
        rec = call.get(key)
        if not rec:
            continue
        found = rec if track == "mixed" else rec.get(track)
        if found and found.get("url"):
            return cast(Mapping[str, Any], found)
    return None


def _shift_iso(value: str, seconds: int) -> str:
    """ISO 8601 time ``seconds`` earlier/later, written the way the server writes it."""
    dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    dt = (dt + datetime.timedelta(seconds=seconds)).astimezone(datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class _Pager:
    """Pagination state shared by the sync and async iterators.

    ``next_query()`` gives the query of the next page (None = done), ``take(page)`` returns
    the new items of a page and moves the state forward.
    """

    def __init__(self, kind: str, query: Dict[str, Any], page_size: int) -> None:
        self.kind = kind
        self.page_size = max(1, min(100, int(page_size)))
        self.query = _clean(query)
        self.done = False
        self.offset = 0
        self.cursor: Optional[str] = None
        # call history: ids already given, so new calls arriving mid-way do not repeat
        self.seen: Set[Any] = set()
        self.after: Optional[str] = self.query.get("updatedAfter")

    def next_query(self) -> Optional[Dict[str, Any]]:
        if self.done:
            return None
        q = dict(self.query, limit=self.page_size)
        if self.kind == "ai_outbound":
            if self.cursor:
                q["cursor"] = self.cursor
        elif self.kind == "call_history" and self.after is not None:
            q["updatedAfter"] = self.after
            if self.offset:
                q["offset"] = self.offset
        else:
            q["offset"] = self.offset
        return q

    def take(self, page: Any) -> List[Any]:
        page = page or {}
        if self.kind == "ai_outbound":
            items = list(page.get("items") or [])
            self.cursor = page.get("nextCursor")
            self.done = not self.cursor or not items
            return items
        if self.kind == "kakao":
            items = list(page.get("items") or [])
            self.offset += len(items)
            total = page.get("total")
            self.done = not items or (isinstance(total, int) and self.offset >= total)
            return items
        # call history
        items = list(page.get("data") or [])
        full = len(items) >= self.page_size
        if self.after is None:
            self.offset += len(items)
            total = page.get("total")
            self.done = not full or (isinstance(total, int) and self.offset >= total)
            new = [c for c in items if c.get("callHistoryId") not in self.seen]
            self.seen.update(c.get("callHistoryId") for c in items)
            return new
        # updatedAfter mode: the server returns updatedAt > after, oldest first, and times are
        # stored to the second. Restart one second before the last time so calls sharing that
        # second are not skipped, and drop the ones already given.
        new = []
        for c in items:
            key = (c.get("callHistoryId"), c.get("updatedAt"))
            if key not in self.seen:
                self.seen.add(key)
                new.append(c)
        last = items[-1].get("updatedAt") if items else None
        if not full or not last:
            self.done = True
            return new
        restart = _shift_iso(last, -1)
        if new and restart != self.after:
            self.after = restart
            self.offset = 0
            self.seen = {k for k in self.seen if (k[1] or "") >= restart}
        else:
            # the page did not move past one second: step through that second with offset
            self.offset += len(items)
        return new


class Client:
    """KAT Cloud API client.

    >>> kat = Client(api_key="zpa.123.secret")
    >>> kat.list_groups()
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: float = 30.0,
        transport: Optional[Transport] = None,
        max_retries: int = 2,
    ) -> None:
        api_key = api_key or os.environ.get("KATCLOUD_API_KEY") or os.environ.get("KAT_API_KEY")
        if not api_key:
            raise ValueError("api_key is required (or set KATCLOUD_API_KEY or KAT_API_KEY)")
        self.api_key = api_key
        self.base_url = (base_url or os.environ.get("KATCLOUD_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self._transport: Transport = transport or urllib_transport
        self._sleep: Callable[[float], None] = time.sleep

    # ------------------------------------------------------------------ core

    def request(
        self,
        method: str,
        path: str,
        query: Optional[Mapping[str, Any]] = None,
        body: Any = None,
        headers: Optional[Mapping[str, str]] = None,
        raw_body: Optional[bytes] = None,
    ) -> Any:
        """Send a request and return the parsed (unwrapped) JSON, or None for 204.

        Use this for documented endpoints that have no dedicated method yet
        (chat rooms, agent manuals/tools, payments, ...).
        """
        url = self.base_url + path
        if query:
            q = {k: ("true" if v is True else "false" if v is False else v) for k, v in _clean(query).items()}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        h = {
            "x-api-key": self.api_key,
            "Accept": "application/json",
            "User-Agent": f"katcloud-python/{__version__}",
        }
        data: Optional[bytes] = raw_body
        if body is not None and raw_body is None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        if headers:
            h.update(headers)

        status, _resp_headers, content = self._send(method, url, h, data)
        parsed: Any = None
        if content:
            text = content.decode("utf-8", errors="replace")
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = text
        if status < 200 or status >= 300:
            raise KatError.from_response(status, parsed)
        return _unwrap(parsed)

    def _send(
        self, method: str, url: str, headers: Dict[str, str], data: Optional[bytes]
    ) -> Tuple[int, Mapping[str, str], bytes]:
        """Call the transport, retrying only what is safe to retry.

        - 429 (rate limit): retried for every method. The server refused the
          request, so nothing ran.
        - network errors and 502/503/504: retried for GET only. A POST may have
          run, so it is never repeated automatically.

        Waits ``Retry-After`` seconds when the server sends it, otherwise
        0.5s, 1s, 2s ... (capped at 8s). ``max_retries=0`` turns this off.
        """
        attempt = 0
        while True:
            try:
                status, resp_headers, content = self._transport(method, url, headers, data, self.timeout)
            except KatError as e:
                if e.status != 0 or method != "GET" or attempt >= self.max_retries:
                    raise
                self._sleep(min(8.0, 0.5 * (2**attempt)))
                attempt += 1
                continue
            retryable = status == 429 or (method == "GET" and status in (502, 503, 504))
            if not retryable or attempt >= self.max_retries:
                return status, resp_headers, content
            delay = min(8.0, 0.5 * (2**attempt))
            for k, v in resp_headers.items():
                if k.lower() == "retry-after":
                    try:
                        delay = min(30.0, max(0.0, float(v)))
                    except ValueError:
                        pass
            self._sleep(delay)
            attempt += 1

    def _request_bytes(self, method: str, path: str, query: Optional[Mapping[str, Any]] = None) -> bytes:
        """Like ``request`` but returns the raw response bytes (audio files)."""
        url = self.base_url + path
        q = _clean(query or {})
        if q:
            url += "?" + urllib.parse.urlencode(q)
        h = {"x-api-key": self.api_key, "Accept": "*/*", "User-Agent": f"katcloud-python/{__version__}"}
        status, _headers, content = self._send(method, url, h, None)
        if status < 200 or status >= 300:
            raise KatError.from_response(status, _parse_error(content))
        return content

    def _download(self, url: str) -> Tuple[int, bytes]:
        """GET a presigned storage URL. The API key is not sent there."""
        status, _headers, content = self._send("GET", url, {"User-Agent": f"katcloud-python/{__version__}"}, None)
        return status, content

    @staticmethod
    def _seg(value: Union[int, str]) -> str:
        return urllib.parse.quote(str(value), safe="")

    # ------------------------------------------------------------------ auth

    def auth_check(self) -> AuthCheck:
        """``GET /auth-check``: validate the API key and list its groups."""
        return cast(AuthCheck, self.request("GET", "/auth-check"))

    # ------------------------------------------------------------- groups / numbers

    def list_groups(self) -> List[Group]:
        """``GET /group``: groups (each with its phone number) this key can access."""
        return cast(List[Group], self.request("GET", "/group"))

    def create_group(
        self,
        group_title: Optional[str] = None,
        phone_number: Optional[str] = None,
        plan: Optional[str] = None,
    ) -> Any:
        """``POST /group``: create a group and issue a phone number.

        ``plan`` is one of ECHO, BASIC (default), BUSINESS, PRO.
        Returns the new group id as a bare number (``123``), as the server does
        (studio-api ``group.controller.ts`` ``issue(): Promise<number>``).
        403 ``GR047`` means the key owner has not completed identity verification.
        """
        body = _clean({"groupTitle": group_title, "phoneNumber": phone_number, "plan": plan})
        return self.request("POST", "/group", body=body)

    def delete_group(self, group_id: int) -> None:
        """``DELETE /group/{groupId}``: delete the group and release its number."""
        self.request("DELETE", f"/group/{self._seg(group_id)}")

    def check_available_number(self) -> AvailableNumber:
        """``GET /phone-number-pool/available``."""
        return cast(AvailableNumber, self.request("GET", "/phone-number-pool/available"))

    def list_channels(self, group_id: int) -> List[Channel]:
        """``GET /group/{groupId}/channel``: the group's phone numbers (primary first).

        Documented under AI agents; may require the AI agent feature (403 AG002).
        """
        return cast(List[Channel], self.request("GET", f"/group/{self._seg(group_id)}/channel"))

    # ------------------------------------------------------------- messages

    def send_message(
        self,
        to: str,
        content: str,
        from_number: str,
        subject: Optional[str] = None,
        image_list: Optional[Sequence[str]] = None,
    ) -> Any:
        """``POST /message/send``: SMS/LMS/MMS (type decided by the server).

        ``from_number`` is required per the KAT doc (400 if missing).
        Returns the 32-char ``chatId`` as a bare string, as the server does
        (studio-api ``message.controller.ts`` returns ``chat.id``).
        Note: KAT doc marks this API "Deprecated" in favour of the chat API.
        """
        body = _clean(
            {
                "toPhoneNumber": to,
                "content": content,
                "fromPhoneNumber": from_number,
                "subject": subject,
                "imageList": list(image_list) if image_list else None,
            }
        )
        return self.request("POST", "/message/send", body=body)

    def get_message_result(self, chat_id: str) -> MessageSendResult:
        """``GET /message/send-result/{chatId}``."""
        return cast(MessageSendResult, self.request("GET", f"/message/send-result/{self._seg(chat_id)}"))

    def upload_media(self, paths: Sequence[str]) -> Any:
        """``POST /message/media/upload`` (multipart, field ``files``, up to 3).

        Returns ``{"urls": [...]}``; pass the urls as ``image_list`` to send MMS.
        """
        if not 1 <= len(paths) <= 3:
            raise ValueError("upload 1 to 3 files")
        body, ctype = _multipart("files", [_read_file(p, "file") for p in paths])
        return self.request("POST", "/message/media/upload", raw_body=body, headers={"Content-Type": ctype})

    # ------------------------------------------------------------- call history

    def list_call_history(
        self,
        group_id: int,
        channel_id: Optional[int] = None,
        phone_number: Optional[str] = None,
        keyword: Optional[str] = None,
        updated_after: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
        include_tracks: Optional[bool] = None,
    ) -> CallHistoryPage:
        """``GET /call-history``. ``limit`` max 100.

        For polling, pass ``updated_after`` (ISO 8601) and feed the last item's
        ``updatedAt`` back in; do not combine with ``offset``. ``iter_call_history``
        does the paging for you.

        ``include_tracks=True`` adds per-speaker recordings: ``recordingAI.customer`` /
        ``recordingAI.agent`` (same for ``recordingDirect``), each with ``url``,
        ``expiresAt``, ``contentLength``, ``contentType``.
        """
        q = {
            "groupId": group_id,
            "channelId": channel_id,
            "phoneNumber": phone_number,
            "keyword": keyword,
            "updatedAfter": updated_after,
            "offset": offset,
            "limit": limit,
            "includeTracks": True if include_tracks else None,
        }
        return cast(CallHistoryPage, self.request("GET", "/call-history", query=q))

    def get_call_history(
        self, call_history_id: str, group_id: int, include_tracks: Optional[bool] = None
    ) -> CallHistory:
        """``GET /call-history/{callHistoryId}?groupId=``.

        ``include_tracks=True`` adds per-speaker recordings (see ``list_call_history``).
        """
        return cast(
            CallHistory,
            self.request(
                "GET",
                f"/call-history/{self._seg(call_history_id)}",
                query={"groupId": group_id, "includeTracks": True if include_tracks else None},
            ),
        )

    def iter_call_history(
        self,
        group_id: int,
        channel_id: Optional[int] = None,
        phone_number: Optional[str] = None,
        keyword: Optional[str] = None,
        updated_after: Optional[str] = None,
        include_tracks: Optional[bool] = None,
        page_size: int = 100,
    ) -> Iterator[CallHistory]:
        """Every call history record, fetching pages of ``page_size`` (max 100) as you go.

        Without ``updated_after``: newest first, by offset. With ``updated_after``: records
        changed after that time, oldest change first, following ``updatedAt`` (the server's
        polling order). A record is given once per change; keep the last ``updatedAt`` you
        saw and pass it next time.
        """
        pager = _Pager(
            "call_history",
            {
                "groupId": group_id,
                "channelId": channel_id,
                "phoneNumber": phone_number,
                "keyword": keyword,
                "updatedAfter": updated_after,
                "includeTracks": True if include_tracks else None,
            },
            page_size,
        )
        q = pager.next_query()
        while q is not None:
            yield from pager.take(self.request("GET", "/call-history", query=q))
            q = pager.next_query()

    def get_call_transcript(self, call_history_id: str, group_id: int) -> List[TranscriptLine]:
        """The call's transcript as one list (see :func:`katcloud.call_transcript`).

        AI part first, then the human part. Empty when the call was not recorded or the
        transcript is not ready yet (it is saved shortly after the call ends).
        """
        return call_transcript(self.get_call_history(call_history_id, group_id))

    def get_call_summary(self, call_history_id: str, group_id: int) -> Optional[str]:
        """The call's summary text, or None (not recorded, or not ready yet)."""
        return self.get_call_history(call_history_id, group_id).get("summary") or None

    def download_recording(
        self,
        call_history_id: str,
        group_id: int,
        source: str = "auto",
        track: str = "mixed",
        path: Optional[Union[str, "os.PathLike[str]"]] = None,
    ) -> Union[bytes, str]:
        """Download a call recording (WAV). Returns the bytes, or writes ``path`` and returns it.

        - ``source``: ``"ai"`` (AI part), ``"direct"`` (human part) or ``"auto"`` (AI, else human)
        - ``track``: ``"mixed"`` (both speakers), ``"customer"`` or ``"agent"`` (the AI on AI calls)

        Fetches the call for a fresh presigned URL. If the URL has expired by the time it
        is used (403), the call is fetched again once. Raises ``KatError`` with code
        ``NO_RECORDING`` when the call has no such file.
        """
        for attempt in range(2):
            call = self.get_call_history(call_history_id, group_id, include_tracks=track != "mixed")
            rec = _pick_recording(call, source, track)
            if rec is None:
                raise KatError(404, "NO_RECORDING", f"call {call_history_id} has no {source}/{track} recording")
            status, content = self._download(str(rec["url"]))
            if 200 <= status < 300:
                return _write_or_return(content, path)
            if status not in (400, 403) or attempt == 1:
                raise KatError.from_response(status, _parse_error(content))
        raise AssertionError("unreachable")

    # ------------------------------------------------------------- agents

    def list_agents(
        self, group_id: int, direction: Optional[str] = None, status: Optional[str] = None
    ) -> List[Agent]:
        """``GET /group/{groupId}/agent?direction=&status=``.

        ``direction``: INBOUND | OUTBOUND, ``status``: ACTIVE | DISABLED.
        """
        return cast(
            List[Agent],
            self.request(
                "GET", f"/group/{self._seg(group_id)}/agent", query={"direction": direction, "status": status}
            ),
        )

    def get_agent(self, group_id: int, agent_id: int) -> Agent:
        """``GET /group/{groupId}/agent/{agentId}``."""
        return cast(Agent, self.request("GET", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}"))

    # ------------------------------------------------------------- AI outbound

    def create_ai_outbound_call(
        self, group_id: int, body: Mapping[str, Any], idempotency_key: Optional[str] = None
    ) -> Any:
        """``POST /group/{groupId}/ai-outbound/calls`` with ``Idempotency-Key``.

        Places a real phone call (may be billed). Returns ``requestId`` and the
        accepted status; results arrive via ``get_ai_outbound_call`` or the
        ``AI_OUTBOUND`` webhook. Reuse the same ``idempotency_key`` on retry
        (a random UUID is generated if omitted).

        ``body`` fields (server ``CreateAiOutboundCallRequest``): ``agentId`` (int),
        ``callerChannelId`` (int), ``destination`` (str), ``inputs`` (dict, ``{}`` when
        the agent has no input fields), optional ``timeLimit``, ``queueWhenBusy``,
        ``queueTimeout``, ``record``. ``body`` is passed through unchanged.
        """
        key = idempotency_key or str(uuid.uuid4())
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/ai-outbound/calls",
            body=dict(body),
            headers={"Idempotency-Key": key},
        )

    def get_ai_outbound_call(self, group_id: int, request_id: str) -> AiOutboundCall:
        """``GET /group/{groupId}/ai-outbound/calls/{requestId}``: call/analysis/settlement status."""
        return cast(
            AiOutboundCall,
            self.request("GET", f"/group/{self._seg(group_id)}/ai-outbound/calls/{self._seg(request_id)}"),
        )

    def list_ai_outbound_calls(
        self,
        group_id: int,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
        status: Optional[str] = None,
    ) -> Any:
        """``GET /group/{groupId}/ai-outbound/calls?cursor=&limit=&status=``.

        Newest first: ``{"items": [...], "nextCursor": str | None, "queuedCount": int}``.
        Pass ``nextCursor`` back as ``cursor`` for the next page. ``limit`` 1-100 (default 20).
        ``status="QUEUED"`` lists only calls waiting for a free line; ``queuedCount`` is
        the number waiting in the whole project. Media stream calls are listed too, with
        ``agentId`` 0.
        """
        return self.request(
            "GET",
            f"/group/{self._seg(group_id)}/ai-outbound/calls",
            query={"cursor": cursor, "limit": limit, "status": status},
        )

    def iter_ai_outbound_calls(
        self, group_id: int, status: Optional[str] = None, page_size: int = 100
    ) -> Iterator[AiOutboundCall]:
        """Every AI outbound call of the group, newest first, following ``nextCursor``."""
        pager = _Pager("ai_outbound", {"status": status}, page_size)
        path = f"/group/{self._seg(group_id)}/ai-outbound/calls"
        q = pager.next_query()
        while q is not None:
            yield from pager.take(self.request("GET", path, query=q))
            q = pager.next_query()

    def get_ai_outbound_analysis(self, group_id: int, request_id: str) -> AiOutboundAnalysis:
        """Status, summary and transcript of one AI outbound call.

        Reads ``GET /group/{groupId}/ai-outbound/calls/{requestId}`` and, when it has a
        ``callHistoryId``, that call's history. Returns ``{"requestId", "status",
        "analysisStatus", "callHistoryId", "summary", "transcript", "call"}``.
        ``analysisStatus``: ``PENDING`` (not ready yet), ``READY``, ``PARTIAL``, ``FAILED``,
        ``NOT_APPLICABLE`` (not recorded: no summary or transcript).
        """
        outbound = self.get_ai_outbound_call(group_id, request_id)
        history_id = outbound.get("callHistoryId")
        call: Optional[CallHistory] = None
        if history_id and outbound.get("analysisStatus") != "NOT_APPLICABLE":
            call = self.get_call_history(str(history_id), group_id)
        return {
            "requestId": outbound.get("requestId", request_id),
            "status": outbound.get("status"),
            "analysisStatus": outbound.get("analysisStatus"),
            "callHistoryId": history_id,
            "summary": (call or {}).get("summary") or None,
            "transcript": call_transcript(call) if call else [],
            "call": call,
        }

    def terminate_ai_outbound_call(
        self, group_id: int, request_id: str, body: Optional[Mapping[str, Any]] = None
    ) -> Any:
        """``POST /group/{groupId}/ai-outbound/calls/{requestId}/termination``.

        Cancels a call not yet placed, or asks to end one in progress.
        TODO: request body (e.g. a reason) is not documented; ``body`` is passed through.
        """
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/ai-outbound/calls/{self._seg(request_id)}/termination",
            body=dict(body) if body is not None else {},
        )

    # ------------------------------------------------------------- webhooks

    def list_webhooks(self) -> List[Webhook]:
        """``GET /webhook``."""
        return cast(List[Webhook], self.request("GET", "/webhook"))

    def create_webhook(self, event_type: str, url: str) -> Webhook:
        """``POST /webhook``: one URL per event type per account."""
        return cast(Webhook, self.request("POST", "/webhook", body={"eventType": event_type, "url": url}))

    def update_webhook(self, webhook_id: int, url: str) -> Any:
        """``PATCH /webhook/{webhookId}``."""
        return self.request("PATCH", f"/webhook/{self._seg(webhook_id)}", body={"url": url})

    def delete_webhook(self, webhook_id: int) -> None:
        """``DELETE /webhook/{webhookId}``."""
        self.request("DELETE", f"/webhook/{self._seg(webhook_id)}")

    def test_webhook(self, webhook_id: int) -> WebhookTestResult:
        """``POST /webhook/{webhookId}/test``: sends a signed payload with ``isTest: true``."""
        return cast(WebhookTestResult, self.request("POST", f"/webhook/{self._seg(webhook_id)}/test"))

    def get_webhook_secret(self) -> WebhookSecret:
        """``GET /webhook/secret`` (created on first call)."""
        return cast(WebhookSecret, self.request("GET", "/webhook/secret"))

    def rotate_webhook_secret(self) -> WebhookSecret:
        """``POST /webhook/secret/rotate``: later deliveries are signed with the new secret."""
        return cast(WebhookSecret, self.request("POST", "/webhook/secret/rotate"))

    # ================================================================= 0.2.0
    # One method per Studio API route. Request bodies are plain dicts with the
    # field names of the API docs, so a new server field needs no SDK release.

    # ------------------------------------------------------------ groups

    def list_plans(self) -> Any:
        """``GET /group/plans``: plans and prices."""
        return self.request("GET", "/group/plans")

    def get_group(self, group_id: int) -> Any:
        """``GET /group/{groupId}``."""
        return self.request("GET", f"/group/{self._seg(group_id)}")

    def update_group(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}``."""
        return self.request("PATCH", f"/group/{self._seg(group_id)}", body=dict(body))

    def get_ai_usage(self, group_id: int, **query: Any) -> Any:
        """``GET /group/{groupId}/ai-usage``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/ai-usage", query=query)

    def get_call_forward(self, group_id: int) -> Any:
        """``GET /group/{groupId}/call-forward``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/call-forward")

    def update_call_forward(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}/call-forward``."""
        return self.request("PATCH", f"/group/{self._seg(group_id)}/call-forward", body=dict(body))

    def add_member(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/member``."""
        return self.request("POST", f"/group/{self._seg(group_id)}/member", body=dict(body))

    def remove_member(self, group_id: int, group_member_id: int) -> None:
        """``DELETE /group/{groupId}/member/{groupMemberId}``."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/member/{self._seg(group_member_id)}")

    def update_member_call_receive(self, group_id: int, group_member_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}/member/{groupMemberId}/call-receive``."""
        return self.request(
            "PATCH",
            f"/group/{self._seg(group_id)}/member/{self._seg(group_member_id)}/call-receive",
            body=dict(body),
        )

    def get_budget(self, group_id: int) -> Any:
        """``GET /group/{groupId}/budget``: monthly spending limit."""
        return self.request("GET", f"/group/{self._seg(group_id)}/budget")

    def set_budget(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/budget``."""
        return self.request("PUT", f"/group/{self._seg(group_id)}/budget", body=dict(body))

    def get_call_announcement(self, group_id: int) -> Any:
        """``GET /group/{groupId}/call-announcement``: recording notice settings."""
        return self.request("GET", f"/group/{self._seg(group_id)}/call-announcement")

    def set_call_announcement(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/call-announcement``."""
        return self.request("PUT", f"/group/{self._seg(group_id)}/call-announcement", body=dict(body))

    def delete_call_announcement_audio(self, group_id: int, direction: Optional[str] = None) -> Any:
        """``DELETE /group/{groupId}/call-announcement/audio?direction=``.

        Removes the uploaded audio; a direction that was using it goes back to the default
        text. ``direction``: ``INBOUND``, ``OUTBOUND`` or ``BOTH`` (None = both).
        Returns the announcement settings.
        """
        return self.request(
            "DELETE",
            f"/group/{self._seg(group_id)}/call-announcement/audio",
            query={"direction": direction},
        )

    def upload_call_announcement_audio(
        self,
        group_id: int,
        file: FileInput,
        direction: Optional[str] = None,
        filename: Optional[str] = None,
    ) -> Any:
        """``PUT /group/{groupId}/call-announcement/audio?direction=`` (multipart field ``file``).

        Uploads or replaces the announcement played when a call starts. WAV (16-bit PCM or
        u-law) or MP3, up to 5 MB and 20 seconds; the server tells the format from the file's
        first bytes. The uploaded audio is used right away for that direction.
        ``direction``: ``INBOUND``, ``OUTBOUND`` or ``BOTH`` (None = both). ``file``: a path,
        bytes, a binary file object or ``(filename, bytes)``. Returns the announcement settings.
        Changes reach the phone system within about 5 minutes.
        """
        name, data = _read_file(file, filename or "announcement.wav")
        if filename:
            name = filename
        body, ctype = _multipart("file", [(name, data)])
        return self.request(
            "PUT",
            f"/group/{self._seg(group_id)}/call-announcement/audio",
            query={"direction": direction},
            raw_body=body,
            headers={"Content-Type": ctype},
        )

    def download_call_announcement_audio(
        self,
        group_id: int,
        direction: Optional[str] = None,
        path: Optional[Union[str, "os.PathLike[str]"]] = None,
    ) -> Union[bytes, str]:
        """``GET /group/{groupId}/call-announcement/audio?direction=``: the audio that plays now.

        8 kHz 16-bit PCM WAV. ``direction``: ``INBOUND`` or ``OUTBOUND`` (None = the one that is
        on). Returns the bytes, or writes ``path`` and returns it.
        """
        data = self._request_bytes(
            "GET", f"/group/{self._seg(group_id)}/call-announcement/audio", query={"direction": direction}
        )
        return _write_or_return(data, path)

    # ------------------------------------------------------------ numbers

    def get_number_quote(self, group_id: int, **query: Any) -> Any:
        """``GET /group/{groupId}/numbers/quote``: price of one more number."""
        return self.request("GET", f"/group/{self._seg(group_id)}/numbers/quote", query=query)

    def add_number(
        self, group_id: int, body: Optional[Mapping[str, Any]] = None, idempotency_key: Optional[str] = None
    ) -> Any:
        """``POST /group/{groupId}/numbers`` with ``Idempotency-Key``: add a number to the group (paid).

        The server requires the header; a random key is used when none is given.
        Reuse the same ``idempotency_key`` on retry to get the same number back.
        Send ``{"confirmMonthlyFee": True}`` after checking ``get_number_quote``.
        """
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/numbers",
            body=dict(body or {}),
            headers={"Idempotency-Key": idempotency_key or str(uuid.uuid4())},
        )

    def release_number(self, group_id: int, number: str) -> None:
        """``DELETE /group/{groupId}/numbers/{number}``: give a number back. Cannot be undone."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/numbers/{self._seg(number)}")

    def get_number_routing(self, group_id: int, number: str) -> Any:
        """``GET /group/{groupId}/numbers/{number}/routing``: where inbound calls go."""
        return self.request("GET", f"/group/{self._seg(group_id)}/numbers/{self._seg(number)}/routing")

    def set_number_routing(self, group_id: int, number: str, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/numbers/{number}/routing``."""
        return self.request(
            "PUT",
            f"/group/{self._seg(group_id)}/numbers/{self._seg(number)}/routing",
            body=dict(body),
        )

    def test_number_routing(self, group_id: int, number: str, body: Optional[Mapping[str, Any]] = None) -> Any:
        """``POST /group/{groupId}/numbers/{number}/routing/test``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/numbers/{self._seg(number)}/routing/test",
            body=dict(body or {}),
        )

    # ------------------------------------------------------------ agents

    def create_agent(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/agent``."""
        return self.request("POST", f"/group/{self._seg(group_id)}/agent", body=dict(body))

    def update_agent(self, group_id: int, agent_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}/agent/{agentId}``."""
        return self.request("PATCH", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}", body=dict(body))

    def delete_agent(self, group_id: int, agent_id: int) -> None:
        """``DELETE /group/{groupId}/agent/{agentId}``."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}")

    def list_agent_revisions(self, group_id: int, agent_id: int, **query: Any) -> Any:
        """``GET /group/{groupId}/agent/{agentId}/revision``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/revision", query=query)

    def list_voice_models(self, group_id: int) -> Any:
        """``GET /group/{groupId}/voice-model``: voices an agent can use."""
        return self.request("GET", f"/group/{self._seg(group_id)}/voice-model")

    def list_agent_channels(self, group_id: int, agent_id: int) -> Any:
        """``GET /group/{groupId}/agent/{agentId}/channel``: numbers this agent answers."""
        return self.request("GET", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/channel")

    def set_agent_channels(self, group_id: int, agent_id: int, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/agent/{agentId}/channel``."""
        return self.request(
            "PUT",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/channel",
            body=dict(body),
        )

    def list_agent_manuals(self, group_id: int, agent_id: int) -> Any:
        """``GET /group/{groupId}/agent/{agentId}/manual``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/manual")

    def create_agent_manual(self, group_id: int, agent_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/agent/{agentId}/manual``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/manual",
            body=dict(body),
        )

    def update_agent_manual(self, group_id: int, agent_id: int, manual_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}/agent/{agentId}/manual/{manualId}``."""
        return self.request(
            "PATCH",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/manual/{self._seg(manual_id)}",
            body=dict(body),
        )

    def delete_agent_manual(self, group_id: int, agent_id: int, manual_id: int) -> None:
        """``DELETE /group/{groupId}/agent/{agentId}/manual/{manualId}``."""
        self.request(
            "DELETE",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/manual/{self._seg(manual_id)}",
        )

    def list_agent_tools(self, group_id: int, agent_id: int) -> Any:
        """``GET /group/{groupId}/agent/{agentId}/tool``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/tool")

    def create_agent_tool(self, group_id: int, agent_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/agent/{agentId}/tool``."""
        return self.request("POST", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/tool", body=dict(body))

    def update_agent_tool(self, group_id: int, agent_id: int, tool_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}/agent/{agentId}/tool/{toolId}``."""
        return self.request(
            "PATCH",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/tool/{self._seg(tool_id)}",
            body=dict(body),
        )

    def refresh_agent_tool(self, group_id: int, agent_id: int, tool_id: int) -> Any:
        """``POST /group/{groupId}/agent/{agentId}/tool/{toolId}/refresh``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/tool/{self._seg(tool_id)}/refresh",
        )

    def test_agent_tool(
        self, group_id: int, agent_id: int, tool_id: int, body: Optional[Mapping[str, Any]] = None
    ) -> Any:
        """``POST /group/{groupId}/agent/{agentId}/tool/{toolId}/test``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/tool/{self._seg(tool_id)}/test",
            body=dict(body or {}),
        )

    def delete_agent_tool(self, group_id: int, agent_id: int, tool_id: int) -> None:
        """``DELETE /group/{groupId}/agent/{agentId}/tool/{toolId}``."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/agent/{self._seg(agent_id)}/tool/{self._seg(tool_id)}")

    # ------------------------------------------------------------ calls

    def stop_ai_outbound_recording(self, group_id: int, request_id: str) -> Any:
        """``POST /group/{groupId}/ai-outbound/calls/{requestId}/recording/stop``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/ai-outbound/calls/{self._seg(request_id)}/recording/stop",
        )

    def list_call_events(self, group_id: int, call_id: str, **query: Any) -> Any:
        """``GET /group/{groupId}/calls/{callId}/events``: timeline of one call."""
        return self.request("GET", f"/group/{self._seg(group_id)}/calls/{self._seg(call_id)}/events", query=query)

    def delete_call_history(self, group_id: int, call_history_id: str) -> None:
        """``DELETE /group/{groupId}/call-history/{callHistoryId}``: cannot be undone."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/call-history/{self._seg(call_history_id)}")

    def erase_counterpart_records(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/call-history/counterpart-erasure``: erase one caller's records."""
        return self.request("POST", f"/group/{self._seg(group_id)}/call-history/counterpart-erasure", body=dict(body))

    def get_call_record_privacy(self, group_id: int) -> Any:
        """``GET /group/{groupId}/call-record-privacy``: recording, masking and retention settings."""
        return self.request("GET", f"/group/{self._seg(group_id)}/call-record-privacy")

    def set_call_record_privacy(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/call-record-privacy``."""
        return self.request("PUT", f"/group/{self._seg(group_id)}/call-record-privacy", body=dict(body))

    def get_message_retention(self, group_id: int) -> Any:
        """``GET /group/{groupId}/message-retention``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/message-retention")

    def set_message_retention(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/message-retention``."""
        return self.request("PUT", f"/group/{self._seg(group_id)}/message-retention", body=dict(body))

    # ------------------------------------------------------------ media stream

    def create_media_stream_call(
        self, group_id: int, body: Mapping[str, Any], idempotency_key: Optional[str] = None
    ) -> Any:
        """``POST /group/{groupId}/media-stream/calls`` with ``Idempotency-Key``.

        Outbound call whose audio goes to your WebSocket. A random key is used
        when none is given; reuse the same key on retry so the call is not placed twice.
        """
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/media-stream/calls",
            body=dict(body),
            headers={"Idempotency-Key": idempotency_key or str(uuid.uuid4())},
        )

    def get_media_stream_call(self, group_id: int, call_id: str) -> Any:
        """``GET /group/{groupId}/media-stream/calls/{callId}``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/media-stream/calls/{self._seg(call_id)}")

    def terminate_media_stream_call(self, group_id: int, call_id: str) -> Any:
        """``POST /group/{groupId}/media-stream/calls/{callId}/termination``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/media-stream/calls/{self._seg(call_id)}/termination",
        )

    def transfer_media_stream_call(self, group_id: int, call_id: str, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/media-stream/calls/{callId}/transfer``."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/media-stream/calls/{self._seg(call_id)}/transfer",
            body=dict(body),
        )

    def list_media_stream_inbound(self, group_id: int) -> Any:
        """``GET /group/{groupId}/media-stream/inbound``: numbers whose inbound audio is streamed."""
        return self.request("GET", f"/group/{self._seg(group_id)}/media-stream/inbound")

    def set_media_stream_inbound(self, group_id: int, number: str, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/media-stream/inbound/{number}``."""
        return self.request(
            "PUT",
            f"/group/{self._seg(group_id)}/media-stream/inbound/{self._seg(number)}",
            body=dict(body),
        )

    def delete_media_stream_inbound(self, group_id: int, number: str) -> None:
        """``DELETE /group/{groupId}/media-stream/inbound/{number}``."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/media-stream/inbound/{self._seg(number)}")

    # ------------------------------------------------------------ SIP trunks

    def list_sip_trunks(self, group_id: int) -> Any:
        """``GET /group/{groupId}/sip-trunks``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/sip-trunks")

    def create_sip_trunk(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/sip-trunks``: the password is shown only in this response."""
        return self.request("POST", f"/group/{self._seg(group_id)}/sip-trunks", body=dict(body))

    def update_sip_trunk(self, group_id: int, trunk_id: int, body: Mapping[str, Any]) -> Any:
        """``PATCH /group/{groupId}/sip-trunks/{trunkId}``."""
        return self.request(
            "PATCH",
            f"/group/{self._seg(group_id)}/sip-trunks/{self._seg(trunk_id)}",
            body=dict(body),
        )

    def reissue_sip_trunk_credential(self, group_id: int, trunk_id: int) -> Any:
        """``POST /group/{groupId}/sip-trunks/{trunkId}/credential/reissue``: the old password stops working."""
        return self.request(
            "POST",
            f"/group/{self._seg(group_id)}/sip-trunks/{self._seg(trunk_id)}/credential/reissue",
        )

    def delete_sip_trunk(self, group_id: int, trunk_id: int) -> None:
        """``DELETE /group/{groupId}/sip-trunks/{trunkId}``."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/sip-trunks/{self._seg(trunk_id)}")

    # ------------------------------------------------------------ group webhooks

    def list_group_webhooks(self, group_id: int) -> Any:
        """``GET /group/{groupId}/webhook``: webhooks of one group (project)."""
        return self.request("GET", f"/group/{self._seg(group_id)}/webhook")

    def set_group_webhook(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``PUT /group/{groupId}/webhook``: create or replace the URL of one event type."""
        return self.request("PUT", f"/group/{self._seg(group_id)}/webhook", body=dict(body))

    def delete_group_webhook(self, group_id: int, event_type: str) -> None:
        """``DELETE /group/{groupId}/webhook/{eventType}``."""
        self.request("DELETE", f"/group/{self._seg(group_id)}/webhook/{self._seg(event_type)}")

    def test_group_webhook(self, group_id: int, body: Mapping[str, Any]) -> Any:
        """``POST /group/{groupId}/webhook/test``."""
        return self.request("POST", f"/group/{self._seg(group_id)}/webhook/test", body=dict(body))

    def get_group_webhook_secret(self, group_id: int) -> Any:
        """``GET /group/{groupId}/webhook/secret``."""
        return self.request("GET", f"/group/{self._seg(group_id)}/webhook/secret")

    def rotate_group_webhook_secret(self, group_id: int) -> Any:
        """``POST /group/{groupId}/webhook/secret/rotate``."""
        return self.request("POST", f"/group/{self._seg(group_id)}/webhook/secret/rotate")

    # ------------------------------------------------------------ Kakao

    def list_kakao_templates(self, **query: Any) -> Any:
        """``GET /message/kakao/templates``: AlimTalk templates you can send."""
        return self.request("GET", "/message/kakao/templates", query=query)

    def send_kakao_message(self, body: Mapping[str, Any]) -> Any:
        """``POST /message/kakao/send``: send an AlimTalk (paid)."""
        return self.request("POST", "/message/kakao/send", body=dict(body))

    def get_kakao_message_result(self, chat_id: str, **query: Any) -> Any:
        """``GET /message/kakao/send-result/{chatId}``."""
        return self.request("GET", f"/message/kakao/send-result/{self._seg(chat_id)}", query=query)

    def list_kakao_messages(self, **query: Any) -> Any:
        """``GET /message/kakao/messages``: ``{"total", "items"}``, newest first.

        Query names as in the API: ``groupId``, ``resultStatus`` (PENDING | SUCCESS | FAILED),
        ``from`` / ``to`` (ISO 8601), ``offset``, ``limit`` (default 50, max 100).
        """
        return self.request("GET", "/message/kakao/messages", query=query)

    def iter_kakao_messages(
        self,
        group_id: Optional[int] = None,
        result_status: Optional[str] = None,
        sent_from: Optional[str] = None,
        sent_to: Optional[str] = None,
        page_size: int = 100,
    ) -> Iterator[Dict[str, Any]]:
        """Every AlimTalk send record, newest first, by offset.

        ``sent_from`` / ``sent_to`` (ISO 8601) are the API's ``from`` / ``to``. Without
        ``group_id`` every group of the key is listed.
        """
        pager = _Pager(
            "kakao",
            {"groupId": group_id, "resultStatus": result_status, "from": sent_from, "to": sent_to},
            page_size,
        )
        q = pager.next_query()
        while q is not None:
            yield from pager.take(self.request("GET", "/message/kakao/messages", query=q))
            q = pager.next_query()

    # ------------------------------------------------------------ chat

    def list_chats(self, **query: Any) -> Any:
        """``GET /chat``: messages of a chat room."""
        return self.request("GET", "/chat", query=query)

    def send_chat(self, body: Mapping[str, Any]) -> Any:
        """``POST /chat``."""
        return self.request("POST", "/chat", body=dict(body))

    def upload_chat_media(self, files: Sequence[FileInput]) -> Any:
        """``POST /chat/media/upload`` (multipart field ``files``, 1 to 3 images, 10 MB each).

        Images only; the server re-encodes them as JPEG. Returns ``{"urls": [...]}`` (storage
        keys) to put in the chat message's ``imageList``. Each file is a path, bytes, a binary
        file object or ``(filename, bytes)``.
        """
        if not 1 <= len(files) <= 3:
            raise ValueError("upload 1 to 3 files")
        body, ctype = _multipart("files", [_read_file(f, f"image{i + 1}.jpg") for i, f in enumerate(files)])
        return self.request("POST", "/chat/media/upload", raw_body=body, headers={"Content-Type": ctype})

    def list_chat_rooms(self, group_id: int, **query: Any) -> Any:
        """``GET /chat-room``: chat rooms of one group (``groupId`` is required by the server)."""
        return self.request("GET", "/chat-room", query={"groupId": group_id, **query})

    def get_chat_room(self, chat_room_id: Union[int, str], **query: Any) -> Any:
        """``GET /chat-room/{chatRoomId}``."""
        return self.request("GET", f"/chat-room/{self._seg(chat_room_id)}", query=query)

    def create_chat_room(self, body: Mapping[str, Any]) -> Any:
        """``POST /chat-room``."""
        return self.request("POST", "/chat-room", body=dict(body))

    def delete_chat_room(self, chat_room_id: Union[int, str]) -> None:
        """``DELETE /chat-room/{chatRoomId}``."""
        self.request("DELETE", f"/chat-room/{self._seg(chat_room_id)}")

    def set_web_chat_suggestions(self, body: Mapping[str, Any]) -> Any:
        """``PUT /web-chat/suggestions``."""
        return self.request("PUT", "/web-chat/suggestions", body=dict(body))

    # ------------------------------------------------------------ billing

    def get_credit_summary(self) -> Any:
        """``GET /payment/credit/summary``: remaining credit."""
        return self.request("GET", "/payment/credit/summary")

    def list_credit_history(self, **query: Any) -> Any:
        """``GET /payment/credit/history``."""
        return self.request("GET", "/payment/credit/history", query=query)

    def get_group_usage(self, group_id: int, **query: Any) -> Any:
        """``GET /payment/group/{groupId}/usage``: calls, messages and AI usage of one group."""
        return self.request("GET", f"/payment/group/{self._seg(group_id)}/usage", query=query)
