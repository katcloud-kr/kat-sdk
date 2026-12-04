// OpenAI Realtime 상담원 + 도구 하나(주문 조회). 상담원이 통화를 끝내거나 직원에게 넘길 수 있습니다.
//   OPENAI_API_KEY=sk-... KATCLOUD_WEBHOOK_SECRET=whsec_... TRANSFER_TO=01012345678 \
//     node examples/node/realtime-agent.mjs
//
// 모델 사용료가 생깁니다. 서버 주소(wss://)를 번호의 streamUrl 로 넣으세요.
import { MediaStreamServer, openaiRealtime } from '../../node/voice.js';

const checkOrder = {
  name: 'check_order',
  description: 'Look up an order by its number and return its delivery status.',
  parameters: { type: 'object', properties: { order_id: { type: 'string' } }, required: ['order_id'] },
  handler: async ({ order_id }) => ({ order_id, status: '배송 중', eta: '내일 오전' }), // 실제로는 DB·API 조회
};

const handler = openaiRealtime({
  apiKey: process.env.OPENAI_API_KEY,
  instructions: '당신은 온라인 쇼핑몰 상담원입니다. 한국어로 짧게 답하세요. 주문 문의는 check_order 로 확인하세요.',
  greeting: '안녕하세요, 쇼핑몰 고객센터입니다. 무엇을 도와드릴까요?',
  tools: [checkOrder],
  transferTo: process.env.TRANSFER_TO ? [process.env.TRANSFER_TO] : undefined,
});

const server = new MediaStreamServer(handler, { port: 8080, secret: process.env.KATCLOUD_WEBHOOK_SECRET || undefined });
await server.start();
console.log('listening on', server.port);
