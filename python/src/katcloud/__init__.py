"""KAT Cloud (한국에이아이통신) Python SDK. Docs: https://katcloud.kr/docs/api"""

__version__ = "0.15.0"

from .aio import AsyncClient  # noqa: E402
from .client import DEFAULT_BASE_URL, Client, call_transcript, urllib_transport  # noqa: E402
from .errors import KatError, WebhookSignatureError  # noqa: E402
from .webhook import (  # noqa: E402
    INCOMING_CALL_TIMEOUT_SECONDS,
    IncomingCallAnswer,
    compute_signature,
    construct_event,
    verify_signature,
)

__all__ = [
    "AsyncClient",
    "Client",
    "DEFAULT_BASE_URL",
    "INCOMING_CALL_TIMEOUT_SECONDS",
    "IncomingCallAnswer",
    "KatError",
    "WebhookSignatureError",
    "call_transcript",
    "compute_signature",
    "construct_event",
    "urllib_transport",
    "verify_signature",
    "__version__",
]
