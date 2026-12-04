"""KAT Cloud error types."""

from typing import Any, List, Optional


class KatError(Exception):
    """An API error.

    The KAT Cloud docs describe the error body as
    ``{"status": 401, "code": "AU002", "message": "...", "errors": [...]}``.
    The older Studio API doc shows ``{"statusCode", "message", "error"}``; both
    shapes are accepted here.

    ``status`` is the HTTP status (0 for network failures), ``code`` the KAT
    error code such as ``AU017`` or ``AG011`` (may be None), ``message`` the
    human-readable text, ``errors`` the optional per-field reasons and ``body``
    the parsed response body (or raw text) for debugging.
    """

    def __init__(
        self,
        status: int,
        code: Optional[str],
        message: str,
        errors: Optional[List[Any]] = None,
        body: Any = None,
    ) -> None:
        super().__init__(f"[{status}{' ' + code if code else ''}] {message}")
        self.status = status
        self.code = code
        self.message = message
        self.errors = errors or []
        self.body = body

    @classmethod
    def from_response(cls, http_status: int, body: Any) -> "KatError":
        if isinstance(body, dict):
            status = body.get("status") or body.get("statusCode") or http_status
            try:
                status = int(status)
            except (TypeError, ValueError):
                status = http_status
            code = body.get("code")
            message = body.get("message") or body.get("error") or "Request failed"
            if isinstance(message, list):  # validation pipes sometimes return a list
                message = "; ".join(str(m) for m in message)
            errors = body.get("errors") if isinstance(body.get("errors"), list) else None
            return cls(status, str(code) if code is not None else None, str(message), errors, body)
        text = body if isinstance(body, str) and body else f"HTTP {http_status}"
        return cls(http_status, None, text, None, body)


class WebhookSignatureError(Exception):
    """Raised by :func:`katcloud.webhook.construct_event` when verification fails."""
