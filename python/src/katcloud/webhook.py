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
from typing import Any, Dict, Iterable, Optional, Union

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
