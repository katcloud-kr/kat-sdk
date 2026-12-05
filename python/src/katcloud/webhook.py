"""Webhook signature verification.

Per the KAT Cloud docs every webhook carries two headers:

* ``X-Webhook-Timestamp``: send time in unix seconds
* ``X-Webhook-Signature``: ``"v1=" + hex(HMAC-SHA256(secret, "<timestamp>.<raw body>"))``

The secret is the full ``whsec_...`` string (including the prefix), from
``GET /webhook/secret``. Verify against the raw bytes, never re-serialised JSON,
compare in constant time and reject timestamps more than 5 minutes off.
"""

import hashlib
import hmac
import json
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .errors import WebhookSignatureError

TIMESTAMP_HEADER = "X-Webhook-Timestamp"
SIGNATURE_HEADER = "X-Webhook-Signature"
DEFAULT_TOLERANCE_SECONDS = 300

SecretArg = Union[str, Iterable[str]]


def compute_signature(secret: str, timestamp: Union[str, int], raw_body: bytes) -> str:
    """Return the ``v1=<hex>`` signature KAT Cloud would send for this body."""
    if isinstance(raw_body, str):
        raw_body = raw_body.encode("utf-8")
    digest = hmac.new(
        secret.encode("utf-8"),
        str(timestamp).encode("utf-8") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return "v1=" + digest


def verify_signature(
    raw_body: bytes,
    timestamp: Optional[str],
    signature: Optional[str],
    secret: SecretArg,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    now: Optional[float] = None,
) -> bool:
    """Return True if the signature is valid and the timestamp is fresh.

    ``secret`` may be a single secret or several (e.g. new and previous while
    rotating with ``POST /webhook/secret/rotate``, as the docs suggest).
    """
    if not timestamp or not signature:
        return False
    try:
        ts = int(str(timestamp).strip())
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > tolerance_seconds:
        return False
    secrets = [secret] if isinstance(secret, str) else list(secret)
    sig = signature.strip().encode("utf-8")
    ok = False
    for s in secrets:
        if not s:
            continue
        expected = compute_signature(s, str(timestamp).strip(), raw_body).encode("utf-8")
        # evaluate every secret so timing does not reveal which one matched
        ok = hmac.compare_digest(expected, sig) or ok
    return ok


def _header(headers: Any, name: str) -> Optional[str]:
    if headers is None:
        return None
    value = headers.get(name)
    if value is None and isinstance(headers, dict):
        lower = name.lower()
        for k, v in headers.items():
            if k.lower() == lower:
                return v
    return value


def construct_event(
    raw_body: bytes,
    headers: Any,
    secret: SecretArg,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Verify then parse a webhook. Raises :class:`WebhookSignatureError`.

    ``headers`` is any mapping with ``.get`` (``http.server`` headers, Flask
    ``request.headers``, or a plain dict).
    """
    ok = verify_signature(
        raw_body,
        _header(headers, TIMESTAMP_HEADER),
        _header(headers, SIGNATURE_HEADER),
        secret,
        tolerance_seconds=tolerance_seconds,
        now=now,
    )
    if not ok:
        raise WebhookSignatureError("invalid or expired webhook signature")
    return json.loads(raw_body.decode("utf-8") if isinstance(raw_body, bytes) else raw_body)


# ---------------------------------------------------------------------- CALL_INCOMING answers

#: How long KAT Cloud waits for the answer to a ``CALL_INCOMING`` webhook with ``decide: true``.
INCOMING_CALL_TIMEOUT_SECONDS = 5.0

_FORWARD_MAX_TARGETS = 5
_FORWARD_MIN_TIMEOUT = 5
_FORWARD_MAX_TIMEOUT = 60
_FORWARD_MAX_TOTAL = 180
_METADATA_MAX_BYTES = 4096


def _positive_id(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _common(answer: Dict[str, Any], status_callback_url: Optional[str], metadata: Optional[Dict[str, Any]]) -> None:
    if status_callback_url is not None:
        answer["statusCallbackUrl"] = status_callback_url
    if metadata is not None:
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be a dict")
        if len(json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > _METADATA_MAX_BYTES:
            raise ValueError("metadata must be at most 4 KB as JSON")
        answer["metadata"] = metadata


class IncomingCallAnswer:
    """Bodies to answer a ``CALL_INCOMING`` webhook whose ``data.decide`` is true.

    Reply with HTTP 2xx and one of these as JSON **within 5 seconds**
    (``INCOMING_CALL_TIMEOUT_SECONDS``). A late, failed or malformed answer, or one that
    cannot be used right now (agent not active, no trunk, ...), sends the call to the
    number's fallback mode. The caller hears ringing meanwhile; the webhook is not resent.
    With ``decide`` false the event is a notice only and the answer is ignored.

    >>> IncomingCallAnswer.ai_agent(12)
    {'action': 'ai_agent', 'agentId': 12}

    Each method checks what it can locally and raises ``ValueError``; the server still
    checks the rest (public ``wss://`` address, which numbers may be dialled, ...).
    """

    @staticmethod
    def ai_agent(agent_id: int) -> Dict[str, Any]:
        """An active inbound AI agent of this project (it need not be linked to the number)."""
        return {"action": "ai_agent", "agentId": _positive_id(agent_id, "agent_id")}

    @staticmethod
    def sip(trunk_id: Optional[int] = None) -> Dict[str, Any]:
        """The project's SIP trunk, or the given one."""
        answer: Dict[str, Any] = {"action": "sip"}
        if trunk_id is not None:
            answer["trunkId"] = _positive_id(trunk_id, "trunk_id")
        return answer

    @staticmethod
    def stream(
        stream_url: str,
        codec: Optional[str] = None,
        status_callback_url: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Your WebSocket (``wss://``, public). ``codec``: ``PCMU`` (default) or ``PCMA``.

        ``metadata`` (at most 4 KB as JSON) arrives in the stream's ``start`` message. Needs the
        project's media stream feature. If the connection fails, the fallback mode answers.
        """
        if not isinstance(stream_url, str) or not stream_url.startswith("wss://"):
            raise ValueError("stream_url must be a wss:// URL")
        answer: Dict[str, Any] = {"action": "stream", "streamUrl": stream_url}
        if codec is not None:
            if codec not in ("PCMU", "PCMA"):
                raise ValueError('codec must be "PCMU" or "PCMA"')
            answer["codec"] = codec
        _common(answer, status_callback_url, metadata)
        return answer

    @staticmethod
    def forward(
        targets: Sequence[Union[str, Tuple[str, int], Dict[str, Any]]],
        status_callback_url: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Ring numbers in order without answering; the first to pick up gets the call.

        ``targets``: up to 5 of ``"01012345678"``, ``("01012345678", 20)`` or
        ``{"number": ..., "timeoutSec": ...}``. ``timeoutSec`` 5-60 (server default 30), at
        most 180 in total. Domestic mobile, area code and 070 numbers (representative
        numbers and 080 on paid plans). Needs the project's media stream feature.
        """
        if isinstance(targets, (str, bytes)) or not targets:
            raise ValueError("targets must be a non-empty list")
        if len(targets) > _FORWARD_MAX_TARGETS:
            raise ValueError(f"at most {_FORWARD_MAX_TARGETS} targets")
        out: List[Dict[str, Any]] = []
        total = 0
        for t in targets:
            if isinstance(t, str):
                item: Dict[str, Any] = {"number": t}
            elif isinstance(t, tuple):
                item = {"number": t[0], "timeoutSec": t[1]}
            elif isinstance(t, dict):
                item = dict(t)
            else:
                raise ValueError("each target is a number, (number, timeout_sec) or a dict")
            if not isinstance(item.get("number"), str) or not item["number"].strip():
                raise ValueError("each target needs a number")
            sec = item.get("timeoutSec")
            if sec is not None:
                if isinstance(sec, bool) or not isinstance(sec, int) or not _FORWARD_MIN_TIMEOUT <= sec <= _FORWARD_MAX_TIMEOUT:
                    raise ValueError(f"timeoutSec must be an integer {_FORWARD_MIN_TIMEOUT}-{_FORWARD_MAX_TIMEOUT}")
            total += sec if sec is not None else 30
            out.append(item)
        if total > _FORWARD_MAX_TOTAL:
            raise ValueError(f"timeoutSec adds up to at most {_FORWARD_MAX_TOTAL}")
        answer: Dict[str, Any] = {"action": "forward", "targets": out}
        _common(answer, status_callback_url, metadata)
        return answer

    @staticmethod
    def human() -> Dict[str, Any]:
        """People: the number's direct line, staff distribution or ARS (one must be set up)."""
        return {"action": "human"}

    @staticmethod
    def reject(busy: bool = False) -> Dict[str, Any]:
        """Hang up without answering. ``busy=True`` sends a busy signal instead of a rejection."""
        return {"action": "reject", "reason": "busy"} if busy else {"action": "reject"}
