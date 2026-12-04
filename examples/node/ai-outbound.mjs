// KAT AI 발신: 발신 상담원 확인 → 발신 접수 → 상태 조회
//   KATCLOUD_API_KEY=zpa... node examples/node/ai-outbound.mjs <groupId> outbound-request.json
//
// 실제 전화를 걸고 요금이 생길 수 있습니다.
// TODO: 발신 접수 본문(필드 이름)은 공개 문서에 아직 없습니다. MCP 도구 `list_outbound_agents` 가
// 돌려주는 "등록 입력 스키마"에 맞춰 outbound-request.json 을 직접 작성하세요(.gitignore 처리됨).
import { readFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { KatClient, KatError } from '../../node/index.js';

const [groupArg, bodyFile] = process.argv.slice(2);
const groupId = Number(groupArg);
if (!Number.isInteger(groupId)) {
  console.error('사용법: node ai-outbound.mjs <groupId> [outbound-request.json]');
  process.exit(1);
}

const kat = new KatClient();
try {
  const agents = await kat.listAgents(groupId, { direction: 'OUTBOUND', status: 'ACTIVE' });
  console.log('발신 상담원:', agents.map((a) => `${a.id} ${a.name} v${a.version}`));
  if (!bodyFile) process.exit(0);

  const body = JSON.parse(readFileSync(bodyFile, 'utf8'));
  const idempotencyKey = randomUUID(); // 재시도할 때는 같은 값을 다시 쓴다
  const created = await kat.createAiOutboundCall(groupId, body, { idempotencyKey });
  console.log('접수:', created);

  if (created?.requestId) {
    // 결과는 AI_OUTBOUND 웹훅이 권장. 직접 확인하려면:
    console.log('상태:', await kat.getAiOutboundCall(groupId, created.requestId));
  }
} catch (err) {
  if (err instanceof KatError) console.error(err.status, err.code, err.message, err.errors);
  else throw err;
  process.exitCode = 1;
}
