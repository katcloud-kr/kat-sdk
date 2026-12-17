# 변경 내역

Python `katcloud`, Node `@katcloud/sdk`, CLI `@katcloud/cli` 는 같은 버전 번호로 함께 나갑니다. 최신 버전이 위에 있습니다.

## 다음 버전

- 타입: 통화 기록 `CallHistory` 에 `channelDisplayName`(번호 별칭, 없으면 null) 을 더했습니다. `CALL_RECEIVED` · `CALL_COMPLETED` 웹훅 data 에도 같은 칸이 옵니다. `Channel.displayName` 은 콘솔 전화번호 표에서 붙인 별칭입니다.

## 0.16.0 (2026-12-06)

- 음성 모델 처리기도 안내 후 넘기기를 합니다: `openai_realtime`·`gemini_live`·`elevenlabs_agent`·`deepgram_agent(warm_transfer=True, bridge_timeout=30)` / `openaiRealtime`·`geminiLive`·`elevenlabsAgent`·`deepgramAgent({ warmTransfer: true, bridgeTimeoutSec: 30 })`. 직원이 받으면 모델이 요약을 직원에게만 말하고, 다 재생되면 손님과 연결합니다. 직원이 먼저 끊으면 모델에게 돌아옵니다. Deepgram 은 요약을 그대로 말하고, 나머지는 지시로 말하게 합니다. ElevenLabs 는 에이전트의 `transfer_call` 클라이언트 도구에 `summary` 인자를 추가해야 합니다.
- 안내 중 직원이 끊으면 아직 재생되지 않은 안내를 지웁니다(`clear`). 조립형 `pipeline` 도 같습니다.
- 바로 넘기기가 실패했을 때 OpenAI Realtime 은 진행 중인 응답이 끝난 뒤 실패를 알립니다.
- README: `503 KC160` 은 이제 점검 등으로 서버에서 번호별 받는 곳 저장을 잠시 꺼 둔 경우에만 나옵니다.
- Asterisk · FreeSWITCH 예제(`examples/pbx`): 내 교환기를 SIP 트렁크로 KAT 번호에 잇는 설정 파일과, 트렁크를 만들고 그 파일을 채워 주는 Python·Node 스크립트(`pbx_trunk.py` · `pbx-trunk.mjs`).

## 0.15.0 (2026-12-06)

KAT Cloud 서버의 안내 후 넘기기(warm transfer) 기능이 있어야 동작합니다.

- 안내 후 넘기기: `call.transfer(..., warm=True, bridge_timeout=30)` / `call.transfer(targets, { warm: true, bridgeTimeoutSec: 30 })`. 직원이 받으면 직원에게만 먼저 말하고(손님은 대기음), `bridge_transfer()` / `bridgeTransfer()` 로 연결, `cancel_transfer()` / `cancelTransfer()` 로 취소.
- 새 이벤트·속성: `transfer.bridged`(연결됨, `reason` 은 `request`·`timeout`), `event.track`(`inbound`·`agent`), `call.briefing`, `call.transfer_result` / `call.transferResult`(`bridged:request` 등, 통화 span 속성 `katcloud.transfer_result` 에도 남김).
- 조립형 `pipeline(warm_transfer=True)` / `pipeline({ warmTransfer: true })`: 모델이 쓴 요약을 직원에게 읽어 준 뒤 연결. 직원이 먼저 끊으면 모델에게 돌아옴.
- `call.audio()`·`call.pcm16()` 은 손님 소리만 줍니다(안내 중 직원 소리 제외).
- `FakePhone.answer_transfer()` / `answerTransfer()`, `bridged()`, 직원 목소리 보내기(`track="agent"`).
- LiveKit 예제: KAT 트렁크를 만들 때 허용 IP 를 넣지 않아 실패하던 문제를 고쳤습니다. LiveKit Cloud SIP 고정 IP 대역을 기본으로 넣고 `KAT_ALLOWED_CIDRS` 로 바꿀 수 있습니다. 실제 LiveKit Cloud 프로젝트로 받는 전화·거는 전화를 시험했습니다.
- Typecast 음성 합성을 실제 키로 시험했습니다(Python·Node, PCMU·PCMA).

## 0.14.0 (2026-12-05)

- 음성 합성 부품 `typecast_tts` / `typecastTts`: Typecast(한국어 목소리) 스트리밍 음성을 받는 대로 통화 코덱(G.711 8 kHz)으로 바꿔 보냅니다. 감정(`prompt`)·높낮이·빠르기(`output`) 지정.
- LiveKit 예제: KAT Cloud 번호를 SIP 트렁크로 LiveKit Agents 앱에 잇는 Python·Node 스크립트(받는 전화·거는 전화).
- Homebrew 로 CLI 설치: `brew install katcloud-kr/tap/kat`.

## 0.13.0 (2026-12-05)

- 통화 기록에 화자별 녹음(`include_tracks` / `includeTracks`): 손님·상담원 목소리를 따로 담은 파일 주소.
- 대화 내용·요약 도우미: `get_call_transcript` / `getCallTranscript`, `get_call_summary` / `getCallSummary`, `call_transcript` / `callTranscript`, AI 발신 결과 `get_ai_outbound_analysis` / `getAiOutboundAnalysis`.
- 녹음 내려받기 `download_recording` / `downloadRecording`: 섞인 녹음·손님·상담원 중 선택, 주소가 만료되면 다시 받아 옴.
- 목록 전부 돌기: `iter_call_history`·`iter_ai_outbound_calls`·`iter_kakao_messages` (Node `iterate…`, Python `AsyncClient` 는 `async for`).
- 통화 안내 음성 파일 올리기·내려받기, 지우기에 방향(`direction`) 지정. 지우기는 이제 바뀐 설정을 돌려줍니다.
- 채팅 이미지 올리기 `upload_chat_media` / `uploadChatMedia`.
- `CALL_INCOMING` 웹훅 응답 만들기 `IncomingCallAnswer` (5초 안에 답해야 함).
- AI 발신 목록에 `status` 필터. CLI `kat calls transcript`, `kat calls recording`, `kat calls get --tracks`.

## 0.12.2 (2026-12-05)

- Claude 글 모델 기본값을 Haiku 5.5 로 바꿈(첫 동작이 약 11초에서 4~6초로). Opus 는 `model` 로 지정.
- 고침: Google 음성 합성이 함수로 받은 토큰을 문장마다 새로 받던 문제. 5분 동안 다시 쓰고, 401 이면 새로 받아 한 번 더 시도.

## 0.12.1 (2026-12-05)

- 고침: `deepgram_agent` 가 끊어 달라는 말에 인사만 하고 끊지 않던 문제. 마지막 말을 한 뒤 실제로 끊습니다.
- Deepgram 음성 합성에는 한국어 목소리가 없다는 안내 추가.

## 0.12.0 (2026-12-05)

- AI 가 키패드 번호를 누르는 `send_dtmf` 도구(`dtmf=True`), 상대가 누른 번호를 모델에 전달.
- 전화 없이 시험하는 `FakePhone`, 예제 모음(`examples/`).

## 0.11.0 (2026-12-05)

- 음성 합성 부품 `deepgram_tts`, `google_tts`.
- 고침: pipeline 에서 Gemini 글 모델로 도구를 쓰면 다음 요청이 실패하던 문제.

## 0.10.0 (2026-12-05)

- 음성 통화 기록(Python logging `katcloud.voice`, Node `logger`·`KATCLOUD_DEBUG`).
- OpenTelemetry 추적(선택 설치).

## 0.9.0 (2026-12-05)

- pipeline 의 글 모델로 Claude(`anthropic_chat` / `anthropicChat`, 선택 설치).

## 0.8.0 (2026-12-04)

- `mcp_tools` / `mcpTools`: MCP 서버의 도구를 통화 중 도구로 씀.

## 0.7.0 (2026-12-04)

- 음성 인식·글 모델·음성 합성을 골라 조립하는 `pipeline`(부품 `openai_stt`, `deepgram_stt`, `openai_chat`, `openai_tts`, `elevenlabs_tts`).

## 0.6.0 (2026-12-04)

- 네 음성 모델 연결 모두에 내 함수 도구(`tools`), 끊기, 사람에게 넘기기.

## 0.5.1 (2026-12-04)

- OpenAI 연결에 끊기(`hang_up`)와 사람에게 넘기기(`transfer_call`) 도구.

## 0.5.0 (2026-12-04)

- 음성 모델 연결 Gemini Live, ElevenLabs, Deepgram.
- Node 음성 기능 `@katcloud/sdk/voice`.

## 0.4.0 (2026-12-04)

- Python `katcloud.voice`: 미디어 스트림 WebSocket 서버, 통화 객체, G.711 변환, OpenAI Realtime 연결.

## 0.3.0 (2026-12-04)

- Python 비동기 클라이언트 `AsyncClient`.

## 0.2.1 (2026-12-04)

- 번호 추가·미디어 스트림 발신에 `Idempotency-Key` 헤더. 채팅방 목록이 `groupId` 를 받음.

## 0.2.0 (2026-12-04)

- 공개 API 경로를 거의 모두 메서드로(Python·Node 각 77개 추가).
- 자동 재시도: 429 는 모든 요청, 네트워크 오류·502·503·504 는 조회만.

## 0.1.1 (2026-12-04)

- 기본 주소를 `https://api.katcloud.kr` 로. 환경 변수 `KAT_API_KEY` 도 읽음.
- Node SDK 와 CLI 를 npm 에 올림.

## 0.1.0 (2026-12-04)

- 첫 공개: Python SDK, Node SDK, `kat` CLI, 예제.
