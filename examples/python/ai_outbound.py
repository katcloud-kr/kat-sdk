"""KAT AI 발신: 발신 상담원 확인 → 발신 접수 → 상태 조회.

    set KATCLOUD_API_KEY=zpa...
    python examples/python/ai_outbound.py <groupId> [outbound-request.json]

실제 전화를 걸고 요금이 생길 수 있습니다.
TODO: 발신 접수 본문(필드 이름)은 공개 문서에 아직 없습니다. MCP 도구 `list_outbound_agents` 가
돌려주는 "등록 입력 스키마"에 맞춰 outbound-request.json 을 직접 작성하세요(.gitignore 처리됨).
"""

import json
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud import Client, KatError  # noqa: E402

if len(sys.argv) < 2:
    sys.exit("사용법: python ai_outbound.py <groupId> [outbound-request.json]")
group_id = int(sys.argv[1])

kat = Client()
try:
    agents = kat.list_agents(group_id, direction="OUTBOUND", status="ACTIVE")
    print("발신 상담원:", [f"{a.get('id')} {a.get('name')} v{a.get('version')}" for a in agents])
    if len(sys.argv) < 3:
        sys.exit(0)

    with open(sys.argv[2], encoding="utf-8") as f:
        body = json.load(f)
    created = kat.create_ai_outbound_call(group_id, body, idempotency_key=str(uuid.uuid4()))
    print("접수:", created)

    request_id = created.get("requestId") if isinstance(created, dict) else None
    if request_id:
        # 결과는 AI_OUTBOUND 웹훅이 권장. 직접 확인하려면:
        print("상태:", kat.get_ai_outbound_call(group_id, request_id))
except KatError as e:
    sys.exit(f"{e.status} {e.code}: {e.message} {e.errors}")
