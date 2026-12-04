# KAT AI 발신 MCP 연결

Claude Code·Cursor 같은 MCP 클라이언트에서 API 키 하나로 KAT AI 발신을 도구로 씁니다.

- 주소: `https://studio-gateway.zerocall.kr/mcp`
- 전송: Streamable HTTP (세션 없음, JSON 응답). `GET`·`DELETE /mcp` 는 405
- 인증: `x-api-key` 헤더

## Claude Code

```bash
claude mcp add --transport http kat https://studio-gateway.zerocall.kr/mcp --header "x-api-key: <API 키>"
```

## Cursor

`.cursor/mcp.json` (프로젝트) 또는 `~/.cursor/mcp.json` (전역):

```json
{
  "mcpServers": {
    "kat": {
      "url": "https://studio-gateway.zerocall.kr/mcp",
      "headers": { "x-api-key": "<API 키>" }
    }
  }
}
```

> Cursor 설정 형식은 Cursor 쪽 원격 MCP 설정 방식을 따른 것입니다. KAT 문서에는 Claude Code 명령만 나와 있으니, 연결이 안 되면 Cursor 문서를 확인하세요.
> API 키가 들어간 설정 파일은 저장소에 올리지 마세요.

## 도구

| 도구 | 하는 일 | 같은 REST |
|------|---------|-----------|
| `list_outbound_agents` | 발신 상담원(OUTBOUND)과 등록 입력 스키마 | `GET /group/{groupId}/agent?direction=OUTBOUND` |
| `create_ai_outbound_call` | 발신 접수. `idempotencyKey` 필수 — 재시도는 같은 값 | `POST /group/{groupId}/ai-outbound/calls` |
| `get_ai_outbound_call` | 통화·분석·정산 상태 | `GET /group/{groupId}/ai-outbound/calls/{requestId}` |
| `list_ai_outbound_calls` | 발신 목록 (`cursor`·`limit`) | `GET /group/{groupId}/ai-outbound/calls` |
| `terminate_ai_outbound_call` | 미발신 취소·진행 통화 종료 요청 | `POST /group/{groupId}/ai-outbound/calls/{requestId}/termination` |

- 도구마다 `groupId` 를 받습니다. API 키에 그룹이 하나면 생략할 수 있습니다.
- 실패는 `isError` 결과에 `코드: 메시지` 로 옵니다.
- `create_ai_outbound_call` 은 실제 전화를 걸어 요금이 생길 수 있습니다. **클라이언트의 도구 승인(자동 실행 끄기)을 켜 두세요.**
- 결과는 `get_ai_outbound_call` 이나 웹훅 `AI_OUTBOUND` 로 받습니다.
