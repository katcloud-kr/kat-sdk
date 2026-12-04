// KAT Cloud 웹훅 수신 예제 (Node 내장 http, 의존성 없음)
//   KATCLOUD_WEBHOOK_SECRET=whsec_... node examples/node/webhook-server.mjs
// 비밀값은 GET /webhook/secret (또는 `kat webhook secret`) 으로 받습니다.
import { createServer } from 'node:http';
import { constructWebhookEvent, WebhookSignatureError } from '../../node/index.js';

const SECRET = process.env.KATCLOUD_WEBHOOK_SECRET;
if (!SECRET) throw new Error('KATCLOUD_WEBHOOK_SECRET 을 설정하세요');
const PORT = Number(process.env.PORT ?? 3000);
const MAX_BODY = 5 * 1024 * 1024; // 통화 완료 알림은 대화 내용이 길 수 있다

// 데모용. 운영에서는 eventId 를 DB 고유 키로 저장하세요.
const processed = new Set();

createServer((req, res) => {
  if (req.method !== 'POST' || req.url !== '/webhook') return res.writeHead(404).end();
  const chunks = [];
  let size = 0;
  req.on('data', (c) => {
    size += c.length;
    if (size > MAX_BODY) req.destroy();
    else chunks.push(c);
  });
  req.on('end', async () => {
    const raw = Buffer.concat(chunks); // 파싱 전 원문 그대로 검증한다
    let event;
    try {
      event = constructWebhookEvent(raw, req.headers, SECRET);
    } catch (err) {
      const status = err instanceof WebhookSignatureError ? 401 : 400;
      return res.writeHead(status).end(err.message);
    }
    if (processed.has(event.eventId)) return res.writeHead(200).end('OK'); // 다시 보낸 알림
    try {
      await handle(event);
      processed.add(event.eventId);
      res.writeHead(200).end('OK');
    } catch (err) {
      console.error('처리 실패', err);
      res.writeHead(500).end(); // 2xx 가 아니면 KAT 가 다시 보낸다 (최대 3번)
    }
  });
}).listen(PORT, () => console.log(`listening on http://localhost:${PORT}/webhook`));

async function handle(event) {
  switch (event.eventType) {
    case 'CALL_COMPLETED':
      console.log('통화 완료', event.data.callHistoryId, event.data.summary);
      break;
    case 'SEND_RESULT':
      console.log('문자 결과', event.data.chatId, event.data.resultStatus);
      break;
    case 'AI_OUTBOUND':
      // data.sequence 가 더 작은 알림이 늦게 와도 최신 상태를 덮지 않게 한다
      console.log('AI 발신', event.data.type, event.data.requestId, event.data.status ?? event.data.analysisStatus);
      break;
    default:
      console.log(event.eventType, event.isTest ? '(test)' : '', event.data);
  }
}
