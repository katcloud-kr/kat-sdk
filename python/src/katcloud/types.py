"""Response shapes, taken from the examples in the KAT Cloud / Studio API docs.

All TypedDicts are ``total=False``: the docs show examples, not guarantees, so
any field may be missing. Unknown fields are passed through untouched.
"""

from typing import Any, Dict, List, Literal, Optional, TypedDict


class AuthCheck(TypedDict, total=False):
    apiKeyId: int
    userId: int
    name: str
    groupIdList: List[int]


class Group(TypedDict, total=False):
    id: int
    title: str
    phoneNumber: str
    channelId: int
    status: str  # ACTIVE | INACTIVE | PENDING
    recordingEnabled: bool
    createdAt: str


class AvailableNumber(TypedDict, total=False):
    isAvailable: bool
    phoneNumber: str


class Channel(TypedDict, total=False):
    id: int
    phoneNumber: str
    displayName: str
    isPrimary: bool


class MessageSendResult(TypedDict, total=False):
    """``GET /message/send-result/{chatId}``."""

    id: str
    content: str
    subject: str
    imageList: List[str]
    externalMessageId: str
    fromPhoneNumber: str
    toPhoneNumber: str
    sendStatus: str  # SUCCESS | FAILED
    chatType: str  # SMS | LMS | MMS | RCS | KAKAO
    resultStatus: str  # success when 4100, 6600 or 7000
    resultMessage: str
    createdAt: str


class SttLine(TypedDict, total=False):
    role: str
    text: str
    timestamp: float


class RecordingFile(TypedDict, total=False):
    url: str
    expiresAt: str
    contentLength: int
    contentType: str


class CallHistory(TypedDict, total=False):
    callHistoryId: str
    fromNumber: str
    toNumber: str
    isInbound: bool
    status: str  # ANSWERED | MISSED | REJECTED | UNKNOWN
    tag: str  # AI | DIRECT | AI_TO_DIRECT | UNKNOWN
    duration: int
    summary: str
    sttAI: List[SttLine]
    sttDirect: List[SttLine]
    recordingAI: RecordingFile
    recordingDirect: RecordingFile
    isRecorded: bool
    channelId: int
    groupId: int
    createdAt: str
    updatedAt: str


class CallHistoryPage(TypedDict, total=False):
    data: List[CallHistory]
    total: int
    offset: int
    limit: int


class Agent(TypedDict, total=False):
    id: int
    groupId: int
    name: str
    direction: str  # INBOUND | OUTBOUND
    prompt: str
    status: str  # ACTIVE | DISABLED
    context: Optional[str]
    greeting: Optional[str]
    voice: Optional[str]
    language: Optional[str]
    liveModel: Optional[str]
    maxCallSeconds: Optional[int]
    aiInterruptionEnabled: Optional[bool]
    version: int
    createdAt: str
    updatedAt: str


class AiOutboundCall(TypedDict, total=False):
    """AI outbound call status.

    TODO: the REST response of ``GET /group/{groupId}/ai-outbound/calls/{requestId}``
    is not documented field-by-field. These keys come from the ``AI_OUTBOUND``
    webhook payload and may differ from the REST response.
    """

    requestId: str
    callHistoryId: str
    status: str  # COMPLETED | NO_ANSWER | BUSY | REJECTED | CANCELED | FAILED
    endReason: str
    answered: bool
    answeredAt: str
    endedAt: str
    durationSeconds: int
    analysisStatus: str  # NOT_APPLICABLE | PENDING | READY | PARTIAL | FAILED
    settlementStatus: str  # PENDING | SETTLED | WAIVED


class Webhook(TypedDict, total=False):
    id: int
    eventType: str
    url: str
    createdAt: str
    updatedAt: str


class WebhookTestResult(TypedDict, total=False):
    success: bool
    statusCode: int
    responseTime: int
    error: Optional[str]


class WebhookSecret(TypedDict, total=False):
    secret: str


WebhookEventType = Literal[
    "MESSAGE_RECEIVED",
    "SEND_RESULT",
    "CALL_RECEIVED",
    "CALL_COMPLETED",
    "INTAKE",
    "AI_OUTBOUND",
]


class WebhookEvent(TypedDict, total=False):
    eventId: str
    eventType: str
    timestamp: str
    data: Dict[str, Any]
    isTest: bool
