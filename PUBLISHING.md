# 공개 절차 (개발자용 체크리스트)

Python SDK 는 PyPI(`katcloud`)에 Release 로 게시한다. npm(`@katcloud/sdk`, `@katcloud/cli`)은 조직·토큰 준비 뒤 저장소 변수 `PUBLISH_NPM=true` 로 켠다.

## 1. 공개 전 확인
- [ ] 운영 API 로 한 번씩 호출해 응답 모양 확인: 그룹 생성(`POST /group` 응답이 숫자인지 `{groupId}`인지), 문자 발송 응답(`chatId` 형태), AI 발신 생성 요청 본문 필드.
- [ ] `python/src/katcloud/client.py`, `node/index.js` 의 `TODO` 주석 해결.
- [ ] 기본 주소(`studio-gateway.zerocall.kr`)를 그대로 쓸지, `api.katcloud.kr` 같은 전용 주소로 바꿀지 결정.
- [ ] 테스트: `cd python && python -m unittest discover -s tests`, `cd node && node --test test/sdk.test.js`.

## 2. 패키지 이름 확보 (한 번만)
- [ ] npm: 조직 `katcloud` 만들기 → `@katcloud/sdk`, `@katcloud/cli` 이름 사용 가능 확인.
- [ ] PyPI: 프로젝트 이름 `katcloud` 확인. PyPI 에서 이 저장소를 Trusted Publisher 로 등록(워크플로 `publish.yml`, 환경 없음).
- [ ] GitHub 저장소 Settings → Secrets → `NPM_TOKEN` (npm Automation 토큰) 추가.

## 3. 공개
- [ ] 각 package.json 의 `"private": true` 줄 삭제, 버전 `0.1.0` 확인.
- [ ] GitHub 저장소 Settings → Danger Zone → **Change visibility → Public**.
- [ ] Releases → `v0.1.0` 태그로 Release 생성 → `publish` 워크플로가 npm·PyPI 에 올린다.

## 4. 공개 후
- [ ] katcloud.kr 개발자 메뉴(`src/data/nav.ts`)에 GitHub · npm · PyPI 링크 추가, `/docs/quickstart` 에 설치 한 줄(`npm i @katcloud/sdk`, `pip install katcloud`) 추가.
- [ ] CLI 의 SDK 가져오기를 상대 경로에서 `@katcloud/sdk` 로 바꾸기(`cli/bin/kat.js` TODO).

## 5. 새 버전을 낼 때마다
- [ ] `publish` 워크플로가 npm 에 `@katcloud/cli` 새 버전을 올린 뒤 Homebrew 탭(`katcloud-kr/homebrew-tap`)의 `Formula/kat.rb` 를 고친다: `url` 을 `https://registry.npmjs.org/@katcloud/cli/-/cli-<버전>.tgz` 로, `sha256` 을 그 파일의 값으로(`curl -sL <url> | sha256sum`, `npm view @katcloud/cli@<버전> dist.integrity` 의 sha512 와도 맞는지 확인). 탭 커밋도 회사 이름(KAT Cloud, official@katel.kr)으로.

## 0.1.1 (2026-12-04) 메모

- 기본 주소를 `https://api.katcloud.kr` 로 바꿨다. 환경 변수는 `KATCLOUD_API_KEY` 가 먼저이고 `KAT_API_KEY` 도 읽는다.
- npm: 각 package.json 의 `private` 을 지웠고, CLI 는 `@katcloud/sdk` 를 의존성으로 쓴다(저장소 안에서는 루트 워크스페이스가 `node/` 로 잇는다).
- npm 에 올리려면 npmjs.com 의 `katcloud` 조직, 저장소 비밀값 `NPM_TOKEN`, 저장소 변수 `PUBLISH_NPM=true` 가 있어야 한다. 셋이 갖춰지기 전에 Release 를 만들면 PyPI 에만 올라간다.

## 0.2.0 (2026-12-04) 메모

- 공개 API(studio-api, main a82415e03 기준) 컨트롤러 경로를 메서드로 채웠다. Python·Node 각각 77개 추가.
- 뺀 것: 파일 올리기(multipart)인 채팅 미디어 업로드와 안내멘트 오디오 올리기·내려받기.
- 요청 본문은 객체 그대로 넘긴다. 필드 이름을 타입으로 굳히지 않았다.
- 자동 재시도: 429 는 전부, 네트워크 오류·502·503·504 는 GET 만.

## 0.3.0 (2026-12-04) 메모

- Python `AsyncClient` 추가. `Client` 의 공개 메서드를 그대로 코루틴으로 내보내고, 요청은 작업 스레드에서 돈다(의존성 없음).
- Node 는 원래 Promise 라 바뀐 것이 없고 버전만 맞췄다.

## 0.4.0 (2026-12-04) 메모

- Python `katcloud.voice` 추가: 미디어 스트림 WebSocket 서버(`MediaStreamServer`), 통화 객체(`Call`), G.711 변환, OpenAI Realtime 연결 처리기(`openai_realtime`). 의존성 없음(WebSocket 은 `katcloud/_ws.py` 에 직접 구현).
- 시험: 가짜 통화·가짜 모델 서버를 붙인 단위 테스트. 실제 통화와 실제 OpenAI 키로는 아직 시험하지 않았다.
- Node 는 버전만 맞췄다.

## 0.5.0 (2026-12-04) 메모

- 음성 모델 연결 추가: `gemini_live`, `elevenlabs_agent`, `deepgram_agent` (Python `katcloud/_voice_models.py`).
- Node 음성 기능 추가: `@katcloud/sdk/voice` (`node/voice.js`). 서버·통화 객체·G.711 변환·모델 연결 네 가지가 Python 과 같다. WebSocket 은 직접 구현(의존성 없음).
- 시험: 가짜 통화·가짜 모델 서버를 붙인 단위 테스트. 실제 통화와 각 회사의 실제 키로는 아직 시험하지 않았다.

## 0.5.1 (2026-12-04) 메모

- `openai_realtime` / `openaiRealtime` 에 끊기(`hang_up`)와 사람에게 넘기기(`transfer_call`) 도구 추가. 모델의 말이 다 재생된 뒤(mark) 실행한다.
- 12/4 실통화 시험: OpenAI gpt-realtime-2.1 로 Python·Node 각 한 통(대화·끼어들기 정상). 끊기는 실제 모델 + 가짜 전화로 확인, 넘기기는 단위 테스트만. Gemini·ElevenLabs·Deepgram 은 실제 키로 아직 시험하지 않았다.

## 0.6.0 (2026-12-04) 메모

- 네 모델 연결 모두에 `tools`(내 함수), 끊기(`hang_up`), 넘기기(`transfer_call`). Python 은 함수 서명에서 도구 정의를 만든다(`katcloud/_voice_tools.py`), Node 는 `{ name, description, parameters, handler }`.
- 실제 모델 + 가짜 전화 시험(12/4): OpenAI·Gemini 에서 내 함수 호출 → 결과로 답변 → 끊기까지 확인. Deepgram·ElevenLabs 의 도구 메시지 형식은 문서 기준이고 실제 키로는 시험하지 않았다.

## 0.7.0 (2026-12-05) 메모

- `pipeline`: 음성 인식 + 글 모델 + 음성 합성 조립. 부품은 `openai_stt`·`deepgram_stt`, `openai_chat`(OpenAI 호환 주소면 어디든), `openai_tts`·`elevenlabs_tts`. Python `katcloud/_voice_pipeline.py`(의존성 없이 HTTP 스트리밍 직접 구현), Node `node/voice-pipeline.js`(fetch).
- 끊기·넘기기는 글 모델이 말과 도구 호출을 한 답에 같이 내지 않는 경우가 많아, 마지막 말을 도구 인자 `message` 로 받아 SDK 가 말한 뒤 실행한다.
- 시험: 실제 OpenAI 세 부품 + 가짜 전화로 Python 에서 인식 → 도구 → 답변 → 끊기 확인(12/5). Node 와 Deepgram·ElevenLabs 부품은 가짜 서버 단위 테스트만.
- Anthropic 글 모델 부품은 아직 없다(공식 SDK 를 선택 의존성으로 쓰는 방식으로 추가 예정).

## 0.8.0 (2026-12-05) 메모

- `mcp_tools` / `mcpTools`: MCP 서버(streamable HTTP)의 도구 목록을 불러와 통화 중 도구로 쓴다. Python `katcloud/_voice_mcp.py`, Node `node/voice-mcp.js`. 운영 KAT MCP 서버(api.katcloud.kr/mcp)의 읽기 도구로 확인.
- 0.7.0 메모 보충: Node `pipeline` 도 실제 OpenAI 세 부품 + 가짜 전화로 끝까지 확인했다(12/5).

## 0.9.0 (2026-12-05) 메모

- `anthropic_chat` / `anthropicChat`: pipeline 의 글 모델로 Claude. Anthropic 공식 SDK 를 선택 의존성으로 쓴다(Python extra `katcloud[anthropic]`, Node 는 선택 peer 의존성 `@anthropic-ai/sdk`). 패키지가 없으면 쓸 때 설치 안내 오류가 난다. 나머지는 여전히 의존성 0.
- 기본 모델 `claude-opus-5-5`, `effort` 기본 `low`(전화는 첫마디가 빨라야 해서). 도구를 부른 답은 Claude 가 쓴 그대로(생각 블록 포함) 보관했다가 다음 요청에 돌려준다. 거절(`refusal`)은 오류로 알리고, `max_tokens` 로 잘린 답의 도구 호출은 실행하지 않는다.
- 시험: 가짜 클라이언트 단위 테스트(Python·Node). 실제 Claude 키 시험은 이 메모 작성 시점에 하지 않았다.

## 0.10.0 (2026-12-05) 메모

- 통화 기록: Python 은 표준 logging `katcloud.voice`, Node 는 `MediaStreamServer({ logger })` 또는 `KATCLOUD_DEBUG`. INFO 에 통화 시작·끝, 도구(ms·실패), 끊기·넘기기, 첫 응답 ms. 들은 말·한 말은 DEBUG 만.
- OpenTelemetry: 선택 의존성(Python extra `katcloud[otel]`, Node 선택 peer `@opentelemetry/api`). 깔려 있으면 `katcloud.call` > `katcloud.turn` > `katcloud.tool` span. 전화번호·도구 인자·대화 내용은 span 에 넣지 않는다. 처리기는 통화 span 을 현재 span 으로 두고 돈다.
- 코드: `katcloud/_voice_trace.py`, `node/voice-trace.js`. 도구 기록은 Toolbox 에 있어서 네 음성 모델 연결과 pipeline 모두에 적용된다. 차례 span·첫 응답 시간은 pipeline 만.
- 시험: 가짜 부품으로 로그·span 구조 확인(Python 은 OpenTelemetry 있을 때와 없을 때, Node 는 임시 폴더에 OpenTelemetry 를 깔아 확인). CI 는 Python 만 opentelemetry-sdk 를 깔아 span 까지 본다.

## 0.15.0 (2026-12-05) 메모

- **서버의 안내 후 넘기기(warm transfer) 기능이 운영에 배포된 뒤에만 공개한다.** 그 전에 공개하면 서버가 `mode: "warm"` 을 모르거나 무시해 직원이 받자마자 손님과 이어진다(요약을 읽을 틈이 없다). 공개 전 운영 서버로 실통화 한 번: 안내가 직원에게만 들리는지, 손님 대기음, 직원 목소리 `track: "agent"`, `transfer.bridged` → `stop` 순서.
- 메시지: 보냄 `transfer`(`mode: "warm"`, `bridgeTimeoutSec` 1~120, 기본 30)·`transfer.bridge`·`transfer.cancel`. 받음 `transfer.answered`(`mode: "warm"`), `media.track: "agent"`, `transfer.bridged`(`mode`, `reason: request|timeout`, `stop` 앞), `transfer.failed`(`CANCELLED`·`AGENT_HANGUP`·`WARM_FAILED`, `resumed: true`).
- 바로 넘기기 메시지는 그대로(`mode` 를 보내지 않음). 음성 모델 처리기(OpenAI Realtime·Gemini·ElevenLabs·Deepgram)는 안내 후 넘기기를 하지 않는다. pipeline 과 직접 다루는 API 만.
- `call.transfer_result` 는 `answered`(바로)·`briefing`·`bridged:request|timeout`·`failed:<reason>`. 통화 span 속성 `katcloud.transfer_result` 로 남긴다(번호는 남기지 않음).
- 공개할 때 "5. 새 버전을 낼 때마다" 대로 Homebrew 탭의 `Formula/kat.rb` 를 0.15.0 의 npm tarball 주소·sha256 으로 고친다.

## 0.14.0 (2026-12-05) 메모

- `typecast_tts` / `typecastTts`: Typecast 공개 API 문서(typecast.ai/docs, 2026-12 기준)대로 `POST https://api.typecast.ai/v1/text-to-speech/stream`, 머리글 `X-API-KEY`, 본문 `voice_id`·`text`·`model`(ssfm-v30 기본, v31·v21)·`language`(ISO 639-3)·`prompt`·`output`. 스트리밍 WAV 는 16비트 모노 32 kHz 이고 첫 조각의 WAV 머리글 길이가 0xFFFFFFFF 라서, 머리글의 fmt 에서 주파수를 읽고 data 크기는 무시한다. 8 kHz 로 나누어떨어지는 묶음(32 kHz 는 4샘플, 44.1 kHz 는 441샘플)씩 바꿔 바로 보낸다. MP3 는 의존성 없이 풀 수 없어 `audio_format` 은 늘 wav 로 덮어쓴다. 실제 Typecast 키가 없어 가짜 서버 시험만 했다(실서버 미시험).
- LiveKit 예제(`examples/python/livekit_sip.py`, `examples/node/livekit-sip.mjs`): KAT 쪽 값은 공개 문서(SIP 트렁크 API·콘솔 사용법·방화벽 안내)에서, LiveKit 쪽 API 이름은 LiveKit 문서와 공개 SDK 소스(livekit-api 2.x 의 `create_inbound_trunk`·`create_outbound_trunk`·`create_dispatch_rule`·`create_sip_participant`, livekit-server-sdk 의 `SipClient`·`AgentDispatchClient`, `SIPTransport` 는 `@livekit/protocol`)에서 확인했다. Python 예제의 LiveKit 객체 이름은 livekit-api 를 깔아 만들어 보는 데까지 확인했고, 실제 LiveKit 프로젝트·KAT 번호로 건 시험은 하지 않았다. 가정: LiveKit 수신 쪽 전송·포트(기본 TCP 5060, 환경 변수로 바꿈)와 SRTP 필요 여부는 양쪽 문서에 없다. 번호별 받는 곳(`mode: SIP`) 저장이 아직 열리지 않았으면 예제는 콘솔·`inboundEnabled` 안내를 찍는다.
- Homebrew 탭 `katcloud-kr/homebrew-tap` 을 만들었다(`brew install katcloud-kr/tap/kat`). Homebrew 의 Node 공식(`depends_on "node"`, `std_npm_args`, `libexec.glob("bin/*")`)대로 npm tarball 을 설치한다. Windows 라 brew 로 설치해 보지 못했고 정적 확인만 했다. 위 "5. 새 버전을 낼 때마다" 에 따라 0.14.0 tarball 로 고쳤다.

## 0.13.0 (2026-12-05) 메모

- 서버(main bddcdf788 기준)에 이미 있는데 SDK 가 감싸지 않던 REST 기능을 넣었다. 경로·인자·응답 모양은 컨트롤러·DTO·서비스 코드에서 확인했다.
- 통화 기록 `includeTracks`(화자별 녹음 `customer`·`agent`), 대화 내용·요약 도우미, AI 발신 결과 도우미(`analysisStatus` 는 상세 응답에 있고 요약·대화 내용은 `callHistoryId` 의 통화 기록에서 읽는다), 녹음 내려받기(저장소 주소에는 API 키를 보내지 않음, 403·400 이면 통화 기록을 한 번 더 읽어 새 주소로).
- 반복자: 통화 기록은 offset(최신 순) 또는 `updatedAfter`(바뀐 순). 서버가 `updatedAt > 값` 이고 시각이 초 단위로 저장돼서, 마지막 시각 1초 전부터 다시 읽고 이미 준 (id, updatedAt) 은 거른다. 한 초에 한 페이지 넘게 몰리면 그 초 안에서만 offset 으로 넘긴다. AI 발신은 `nextCursor`, 알림톡은 offset·`total`.
- 안내 음성: `PUT`(multipart `file`, 직접 만든 본문, Node 는 내장 FormData)·`GET`(WAV 바이트)·`DELETE`(`direction`). DELETE 는 원래 None 을 돌려줬는데 서버가 설정을 돌려주므로 그대로 돌려준다.
- 채팅: `POST /chat/media/upload` 는 공개 명세에 있어 넣었다. `POST /chat/preview` 는 서버 코드에서 공개 명세 제외(`ApiExcludeEndpoint`, 웹 채팅 위젯 내부용)라 넣지 않았다.
- `IncomingCallAnswer`: 서버 응답 해석 코드의 여섯 가지(`ai_agent`·`sip`·`stream`·`forward`·`human`·`reject`). 통화 중 신호는 `reject` 의 `reason: "busy"` 다(따로 `busy` action 은 없다). forward 는 번호 5개, `timeoutSec` 5~60·합계 180, `onFail` 은 보내지 않는다(받기 전 연결이라 hangup 만 됨).
- 실서버 확인(시험 그룹, 읽기만): 목록 `includeTracks`, 두 반복자(offset·updatedAfter 오름차순), AI 발신 목록 `{items,nextCursor,queuedCount}`·반복·결과 도우미, 알림톡 목록 `{items,total}`, 안내 음성 GET 의 오류 응답. 시험 그룹에 녹음된 통화가 없어 녹음 내려받기·대화 내용은 가짜 서버 시험만 했다. 안내 음성 올리기·지우기, 채팅 이미지 올리기는 운영에 부르지 않았다.
- `CHANGELOG.md` 추가(0.1.0~0.13.0).

## 0.12.2 (2026-12-05) 메모

- `anthropic_chat` / `anthropicChat` 기본 모델을 `claude-haiku-5-5` 로 바꿨다. 전화에서 상대 말이 끝난 뒤 첫 동작까지 Opus 5.5 는 약 11초, Haiku 5.5 는 약 4~6초였다. Opus 를 쓰려면 `model="claude-opus-5-5"`. `effort` 기본 `low`·`max_tokens` 4096 은 그대로(Haiku 5.5 도 `effort` low~max 를 받는다).
- 고침: `google_tts` / `googleTts` 에서 `access_token` 이 함수면 문장마다 불렀고, Python 은 일반 함수를 이벤트 루프에서 바로 불러 토큰을 받는 동안 통화 전체가 멈췄다(gcloud 로 3~5초). 이제 Python 일반 함수는 `run_in_executor` 로 부르고, 두 언어 모두 함수가 돌려준 토큰을 5분 동안 다시 쓴다. 5분이 지나면 다음 문장에서 새로 받고, 401 이면 바로 새로 받아 그 요청을 한 번 더 보낸다. 문자열 토큰은 그대로 쓰고 401 이면 다시 시도하지 않는다.
- 시험: 가짜 서버로 토큰 재사용·401 뒤 새 토큰·5분 뒤 새 토큰·새 토큰도 401 이면 오류·문자열 토큰(Python·Node), Python 일반 함수가 이벤트 루프 스레드 밖에서 불리는지. 실제 Google TTS 호출은 하지 않았다.

## 0.12.1 (2026-12-05) 메모

- 고침: `deepgram_agent`(Node `deepgramAgent`)에서 "끊어 주세요" 하면 모델(기본 think `gpt-4o-mini`)이 "Goodbye!" 만 말하고 `hang_up` 을 부르지 않아 통화가 끝나지 않았다(실제 Deepgram 으로 두 번 재현). 글 모델은 말과 도구 호출을 한 차례에 같이 잘 안 한다.
- 이제 pipeline 처럼 기본 제공 `hang_up`·`transfer_call` 이 필수 인자 `message`(마지막 말)를 받는다. 내가 같은 이름의 도구를 넣었으면 그 정의를 그대로 쓴다. 정의(`ACTION_SPECS`)는 `_voice_tools.py`·`voice.js` 로 옮겨 pipeline 과 같이 쓴다(`Toolbox.spoken_specs` / `spokenSpecs`).
- 고객의 마지막 말(`ConversationText` role user) 뒤 에이전트가 아무 말도 안 하고(role assistant 없음) 도구를 부르면, 도구 응답 전에 `{"type": "InjectAgentMessage", "message": ...}` 로 그 말을 하게 한다. 그 말의 `ConversationText` 가 온 뒤의 `AgentAudioDone` 에서 mark 를 보낸다(그 전의 `AgentAudioDone` 은 건너뜀). `InjectionRefused` 가 오면 기다림을 풀고, 다음 `AgentAudioDone` 이나 8초 조용함 뒤에 끊는다.
- 확인: 12/5 실제 Deepgram Voice Agent + 가짜 전화로 영업시간 도구 → "Please hang up now." → `hang_up({"message":"Goodbye!"})` → 인사 재생 → mark → SDK 가 스스로 끊음. Inject 는 거절되지 않았다.
- 다른 연결: ElevenLabs 는 도구 정의가 에이전트 쪽이라 바꾸지 않았다. Gemini Live 는 말과 도구 호출을 같이 하고 실제로 확인되어 그대로. OpenAI Realtime 도 그대로.
- README: Deepgram 음성 합성(Aura)에는 한국어 목소리가 없다(`/v1/models` 합성 언어 de·en·es·fr·it·ja·nl). 음성 인식은 한국어 지원. 한국어로 말하게 하려면 `speak=` 에 다른 회사 합성을 지정(어떤 설정이 되는지는 확인 안 함).
- 시험: 가짜 Deepgram 으로 말없이 끊기(Inject → 다음 AgentAudioDone 뒤 mark → 끊김), 말한 뒤 끊기(Inject 없음), Inject 거절 뒤 끊기.

## 0.12.0 (2026-12-05) 메모

- 키패드(DTMF): `dtmf=True`(Node `dtmf: true`, 기본 꺼짐)이면 네 음성 모델 연결과 pipeline 에 `send_dtmf` 도구(인자 `digits`)가 생긴다. 기존 `call.send_dtmf` 로 보내고, `0-9 * #` 만, 20자까지, 쉼표는 0.5초 쉼. 잘못된 글자는 보내지 않고 `error: ...` 를 모델에게 돌려준다. 누른 뒤에는 모델에게 말할 차례를 따로 주지 않는다(OpenAI 는 `response.create` 안 보냄, pipeline 은 다음 요청 안 함, 오류일 때만 줌). 로그·span 에는 키 개수만 남긴다(PIN 일 수 있어서).
- 상대가 누른 키: 늘 모델에게 `(The caller pressed N on the keypad.)` 로 전달. OpenAI 는 대화 항목 + `response.create`(말하던 중이면 `response.cancel`·`clear` 뒤), Gemini 는 `clientContent`, ElevenLabs 는 `user_message`, Deepgram 은 `InjectUserMessage`, pipeline 은 하던 답을 끊고 사용자 메시지로 넣은 뒤 새로 답한다(`on_event` 에 `dtmf`). Gemini·ElevenLabs·Deepgram 은 `clear` 를 따로 보내지 않는다(문자 입력에 모델이 스스로 말을 멈추는지는 실제 서비스로 확인하지 않음).
- ElevenLabs 는 도구 정의가 에이전트 쪽에 있어서, 에이전트에 `send_dtmf` client tool 을 직접 추가해야 한다.
- `FakePhone`(Python `katcloud.voice.FakePhone`, Node `FakePhone`): 내 MediaStreamServer 에 127.0.0.1 로 붙어 KAT 역할(connected·start·media·dtmf·mark·stop)을 한다. 20 ms 프레임 실시간 전송, WAV(16비트 PCM·8 kHz G.711) 변환, mark 즉시 응답(`auto_mark=False` 로 끔), 서명 헤더(`secret`), 받은 메시지·소리·키 모음. 코드는 `katcloud/_voice_testing.py`, `node/voice-testing.js`.
- `examples/python`, `examples/node` 에 에코·OpenAI Realtime + 도구·조립형·FakePhone 시험 예제 추가. 예제 시험(에코)은 CI 에서도 돈다.
- 시험: 새 단위 테스트 `test_voice_dtmf.py`·`test_voice_fakephone.py`, `voice-dtmf.test.js`·`voice-fakephone.test.js`. 전부 가짜 서버(loopback). 실제 모델·실제 전화로 ARS 메뉴를 지나가는 시험은 하지 않았다.

## 0.11.0 (2026-12-05) 메모

- 음성 합성 부품 `deepgram_tts`(Aura REST `/v1/speak`, mulaw·alaw 8000, container=none), `google_tts`(Cloud TTS `text:synthesize`, MULAW·ALAW 8000, WAV 머리글 제거, `api_key` 또는 `access_token`+`project`).
- 고침: `openai_chat` 이 도구 호출의 `extra_content`(Gemini OpenAI 호환 주소의 thought_signature)를 버려서, Gemini 글 모델로 도구를 쓰면 다음 요청이 400 이었다. 이제 대화 기록에 그대로 넣어 돌려준다. 12/5 실제 Gemini(gemini-flash-lite-latest)로 도구 호출 → 결과 → 답변 확인.
- 시험: 두 합성 부품은 가짜 서버 단위 테스트만. Google TTS 실제 호출은 Gemini 키는 "API 키 미지원"으로, gcloud 사용자 토큰은 "quota project 필요"로 막혔고, 확인한 회사 GCP 프로젝트에는 TTS API 가 꺼져 있다(켜지 않음). Deepgram 은 키가 없다.
