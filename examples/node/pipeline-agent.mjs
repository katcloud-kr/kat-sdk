// 음성 인식 + 글 모델 + 음성 합성을 이어 붙인 상담원(모두 OpenAI). 인사말은 쓴 그대로 읽습니다.
//   OPENAI_API_KEY=sk-... KATCLOUD_WEBHOOK_SECRET=whsec_... node examples/node/pipeline-agent.mjs
//
// dtmf: true 라서 발신 통화에서 ARS 메뉴 번호를 누를 수 있고, 발신자가 누른 키도 모델에 전달됩니다.
// 모델 사용료가 생깁니다.
import { MediaStreamServer, openaiChat, openaiStt, openaiTts, pipeline } from '../../node/voice.js';

const apiKey = process.env.OPENAI_API_KEY;
const handler = pipeline({
  stt: openaiStt({ apiKey, language: 'ko' }),
  llm: openaiChat({ apiKey, model: 'gpt-4o-mini' }),
  tts: openaiTts({ apiKey, voice: 'alloy' }),
  instructions: '당신은 병원 예약 상담원입니다. 한국어로 한두 문장씩 답하세요.',
  greeting: '안녕하세요, 예약 상담입니다. 원하시는 날짜를 말씀해 주세요.',
  dtmf: true,
  onEvent: (call, event) => console.log(event.type, event.text ?? event.name ?? event.digit ?? ''),
});

const server = new MediaStreamServer(handler, { port: 8080, secret: process.env.KATCLOUD_WEBHOOK_SECRET || undefined });
await server.start();
console.log('listening on', server.port);
