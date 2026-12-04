# katcloud

한국에이아이통신(주) KAT Cloud API 용 Python SDK 입니다. 표준 라이브러리만 쓰고 Python 3.8 이상에서 동작합니다.

KAT Cloud 는 AI 에이전트를 한국 전화망에 연결하는 통신 인프라입니다. 070 번호 발급, 문자, 통화 기록, AI 발신, 웹훅을 API 로 다룹니다.

- 문서: https://katcloud.kr/docs/api
- 콘솔(API 키 발급): https://app.katcloud.kr

## 설치

```bash
pip install katcloud
```

## 사용

```python
from katcloud import Client, KatError

kat = Client(api_key="zpa...")          # 또는 환경 변수 KATCLOUD_API_KEY

# 번호 발급
group_id = kat.create_group(group_title="my-agent")
for group in kat.list_groups():
    print(group["phoneNumber"])

# 문자 보내기
chat_id = kat.send_message("01098765432", "예약이 확정되었습니다.", from_number="07012345678")

# AI 발신 (실제 전화가 걸리고 요금이 생길 수 있습니다)
call = kat.create_ai_outbound_call(group_id, {
    "agentId": 12,
    "callerChannelId": 34,
    "destination": "01098765432",
    "inputs": {},
})

try:
    kat.list_agents(group_id)
except KatError as e:
    print(e.status, e.code, e.message)
```

## 웹훅 서명 검증

```python
from katcloud import construct_event

event = construct_event(raw_body, headers, secret)   # 실패하면 WebhookSignatureError
```

## 라이선스

MIT
