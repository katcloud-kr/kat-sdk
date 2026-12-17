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
    """A presigned recording URL. It expires at ``expiresAt``; fetch the call again for a new one."""

    url: str
    expiresAt: str
    contentLength: int
    contentType: str


class Recording(RecordingFile, total=False):
    """``url`` is both speakers mixed. ``customer`` / ``agent`` only with ``includeTracks=true``."""

    customer: RecordingFile
    agent: RecordingFile  # the AI on AI calls


class TranscriptLine(TypedDict, total=False):
    """One line of :func:`katcloud.call_transcript`."""

    source: str  # AI | DIRECT
    role: Optional[str]  # agent | customer
    text: Optional[str]
    timestamp: Optional[float]  # seconds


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
    recordingAI: Recording
    recordingDirect: Recording
    isRecorded: bool
    callPhase: str
    connection: str  # STREAM for media stream calls
    channelId: int
    channelDisplayName: Optional[str]  # 번호 별칭 (콘솔 전화번호 표). 없으면 None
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


class AiOutboundAnalysis(TypedDict, total=False):
    """``Client.get_ai_outbound_analysis``."""

    requestId: str
    status: Optional[str]
    analysisStatus: Optional[str]  # NOT_APPLICABLE | PENDING | READY | PARTIAL | FAILED
    callHistoryId: Optional[str]
    summary: Optional[str]
    transcript: List[TranscriptLine]
    call: Optional[CallHistory]


# ``data`` of a ``CALL_INCOMING`` webhook (``data.type == "call.incoming"``). Functional form
# because of the ``from`` key. ``decide`` True: answer within ``timeoutMs`` with where the call
# goes (see ``katcloud.IncomingCallAnswer``). ``callId`` = callHistoryId, ``projectId`` = groupId,
# ``diversion`` = the original number when a representative number forwarded the call.
IncomingCallData = TypedDict(
    "IncomingCallData",
    {
        "type": str,
        "schemaVersion": int,
        "occurredAt": str,
        "callId": str,
        "projectId": int,
        "number": str,
        "from": str,
        "to": str,
        "diversion": str,
        "mode": str,
        "fallbackMode": Optional[str],
        "decide": bool,
        "timeoutMs": Optional[int],
    },
    total=False,
)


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
    "CALL_INCOMING",
]


class WebhookEvent(TypedDict, total=False):
    eventId: str
    eventType: str
    timestamp: str
    data: Dict[str, Any]
    isTest: bool
