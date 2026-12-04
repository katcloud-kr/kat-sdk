"""KAT Cloud API client (stdlib only).

Endpoints come from https://katcloud.kr/docs/api and the Studio API doc
(``apps/studio-api/API_DOCUMENTATION.md``). Nothing here is guessed: where the
docs do not spell out a request body, the method takes a plain ``dict`` and
passes it through (marked TODO).
"""

import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union, cast

from . import __version__
from .errors import KatError
from .types import (
    Agent,
    AiOutboundCall,
    AuthCheck,
    AvailableNumber,
    CallHistory,
    CallHistoryPage,
    Channel,
    Group,
    MessageSendResult,
    Webhook,
    WebhookSecret,
    WebhookTestResult,
)

DEFAULT_BASE_URL = "https://api.katcloud.kr"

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
    ) -> None:
        api_key = api_key or os.environ.get("KATCLOUD_API_KEY") or os.environ.get("KAT_API_KEY")
        if not api_key:
            raise ValueError("api_key is required (or set KATCLOUD_API_KEY or KAT_API_KEY)")
        self.api_key = api_key
        self.base_url = (base_url or os.environ.get("KATCLOUD_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._transport: Transport = transport or urllib_transport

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

        status, _resp_headers, content = self._transport(method, url, h, data, self.timeout)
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
        boundary = "----katcloud" + uuid.uuid4().hex
        parts: List[bytes] = []
        for p in paths:
            name = os.path.basename(p)
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            with open(p, "rb") as f:
                content = f.read()
            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="files"; filename="{name}"\r\n'
                    f"Content-Type: {ctype}\r\n\r\n"
                ).encode("utf-8")
                + content
                + b"\r\n"
            )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        return self.request(
            "POST",
            "/message/media/upload",
            raw_body=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )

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
    ) -> CallHistoryPage:
        """``GET /call-history``. ``limit`` max 100.

        For polling, pass ``updated_after`` (ISO 8601) and feed the last item's
        ``updatedAt`` back in; do not combine with ``offset``.
        """
        q = {
            "groupId": group_id,
            "channelId": channel_id,
            "phoneNumber": phone_number,
            "keyword": keyword,
            "updatedAfter": updated_after,
            "offset": offset,
            "limit": limit,
        }
        return cast(CallHistoryPage, self.request("GET", "/call-history", query=q))

    def get_call_history(self, call_history_id: str, group_id: int) -> CallHistory:
        """``GET /call-history/{callHistoryId}?groupId=``."""
        return cast(
            CallHistory,
            self.request("GET", f"/call-history/{self._seg(call_history_id)}", query={"groupId": group_id}),
        )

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
        self, group_id: int, cursor: Optional[str] = None, limit: Optional[int] = None
    ) -> Any:
        """``GET /group/{groupId}/ai-outbound/calls?cursor=&limit=``.

        TODO: response shape (items / next cursor key) is not documented; raw JSON is returned.
        """
        return self.request(
            "GET", f"/group/{self._seg(group_id)}/ai-outbound/calls", query={"cursor": cursor, "limit": limit}
        )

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
