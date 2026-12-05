# KAT Cloud 개발자 도구

한국에이아이통신(주) KAT Cloud API 용 Python SDK, Node SDK, `kat` CLI, 예제 모음입니다.

- API 문서: https://katcloud.kr/docs/api
- Base URL: `https://api.katcloud.kr`
- 인증: 모든 요청에 `x-api-key: <API 키>` 헤더 (콘솔에서 발급)

| 폴더 | 내용 |
|------|------|
| `python/` | `katcloud` 패키지 — 표준 라이브러리만 사용, Python 3.8+ |
| `node/` | `@katcloud/sdk` — ESM, 의존성 없음, Node 18+ (내장 `fetch`) |
| `cli/` | `@katcloud/cli` — `kat` 명령, `@katcloud/sdk` 만 사용 |
| `examples/` | 웹훅 수신(서명 검증), AI 발신, 문자 발송, MCP 연결, 음성 에이전트(에코, OpenAI Realtime, 조립형), FakePhone 시험, LiveKit · Asterisk · FreeSWITCH SIP 트렁크 연결(`examples/pbx`) |

## 설치

```bash
pip install katcloud
npm install @katcloud/sdk
npm install -g @katcloud/cli
brew install katcloud-kr/tap/kat   # macOS·Linux 에서 CLI 를 Homebrew 로
```

이 저장소를 받아 로컬에서 쓰려면:

```bash
pip install -e ./python          # 또는 PYTHONPATH=python/src
npm install                      # node/ 와 cli/ 를 워크스페이스로 연결
node cli/bin/kat.js --help
```

## Python

```python
from katcloud import Client, KatError

kat = Client(api_key="zpa.123.…")          # 또는 환경 변수 KATCLOUD_API_KEY(KAT_API_KEY 도 읽음)
groups = kat.list_groups()
chat_id = kat.send_message("01098765432", "예약이 확정되었습니다.", from_number="07012345678")
page = kat.list_call_history(group_id=groups[0]["id"], limit=20)

try:
    kat.list_agents(1)
except KatError as e:
    print(e.status, e.code, e.message)     # 403 AG002 ...
```

## Node

```js
import { KatClient, KatError } from '@katcloud/sdk';

const kat = new KatClient({ apiKey: process.env.KATCLOUD_API_KEY });
const groups = await kat.listGroups();
await kat.sendMessage({ from: '07012345678', to: '01098765432', content: '예약이 확정되었습니다.' });
const page = await kat.listCallHistory({ groupId: groups[0].id, limit: 20 });
```

## CLI

```bash
kat login                                   # API 키를 ~/.katcloud/config.json 에 저장
kat numbers list
kat sms send --from 07012345678 --to 01098765432 --text "안녕하세요"
kat calls list --group 1 --limit 5
kat calls transcript <통화ID> --group 1
kat calls recording <통화ID> --group 1 -o call.wav --track customer
kat call ai --group 1 --data-file outbound-request.json
kat webhook verify --secret whsec_… --timestamp 1793512800 --signature v1=… --body-file body.json
```

## 웹훅 서명 검증

`X-Webhook-Signature` = `v1=` + HMAC-SHA256(비밀값, `"<X-Webhook-Timestamp>.<본문 원문>"`) 16진수.
본문은 **파싱 전 원문 바이트**로 검증하고, 5분 넘게 차이 나는 timestamp 는 거절합니다. 비밀값은 `GET /webhook/secret`.

```python
from katcloud import construct_event
event = construct_event(raw_body, headers, secret)      # 실패 시 WebhookSignatureError
```

```js
import { constructWebhookEvent } from '@katcloud/sdk';
const event = constructWebhookEvent(rawBody, req.headers, secret);
```

재발급(`rotate`) 중에는 `secret` 에 `[새 값, 이전 값]` 배열을 넘기면 둘 중 하나로 통과합니다.

## 지원 범위

| 영역 | 엔드포인트 |
|------|-----------|
| 인증 | `GET /auth-check` |
| 그룹·번호 | `GET/POST /group`, `DELETE /group/{id}`, `GET /phone-number-pool/available`, `GET /group/{id}/channel` |
| 문자 | `POST /message/send`, `GET /message/send-result/{chatId}`, `POST /message/media/upload` |
| 통화 기록 | `GET /call-history`, `GET /call-history/{id}` (`includeTracks` 화자별 녹음), 대화 내용·요약·녹음 내려받기 도우미, 전체 목록 반복 |
| AI 상담원 | `GET /group/{id}/agent`, `GET /group/{id}/agent/{agentId}` |
| AI 발신 | `POST/GET /group/{id}/ai-outbound/calls`, `GET …/calls/{requestId}`, `POST …/{requestId}/termination`, 결과(요약·대화 내용) 도우미 |
| 통화 안내 음성 | `PUT/GET/DELETE /group/{id}/call-announcement/audio` |
| 채팅 이미지 | `POST /chat/media/upload` |
| 웹훅 | `GET/POST /webhook`, `PATCH/DELETE /webhook/{id}`, `POST /webhook/{id}/test`, `GET /webhook/secret`, `POST /webhook/secret/rotate`, `CALL_INCOMING` 응답 만들기(`IncomingCallAnswer`) |

나머지(채팅방·채팅, 상담원 매뉴얼·도구 등)는 `client.request(method, path, ...)` 로 직접 부를 수 있습니다.
AI 발신 접수 본문은 [API 문서](https://katcloud.kr/docs/api)의 필드 그대로 dict/객체로 넘깁니다.

변경 내역은 [CHANGELOG.md](CHANGELOG.md) 에 있습니다.

## 테스트

```bash
cd python && python -m unittest discover -s tests
cd node && npm test
python -m unittest examples/python/test_echo.py
node --test examples/node/echo.test.mjs
```

모든 시험은 로컬(127.0.0.1)에서 가짜 서버로 돌고, API 키나 전화가 필요 없습니다.

## 라이선스

MIT
