// 문자 보내기 + 결과 조회
//   KATCLOUD_API_KEY=zpa... node examples/node/send-sms.mjs 07012345678 01098765432 "예약이 확정되었습니다."
import { KatClient, KatError } from '../../node/index.js';

const [from, to, text] = process.argv.slice(2);
if (!from || !to || !text) {
  console.error('사용법: node send-sms.mjs <발신번호> <수신번호> <내용>');
  process.exit(1);
}

const kat = new KatClient(); // KATCLOUD_API_KEY 사용
try {
  const sent = await kat.sendMessage({ from, to, content: text });
  const chatId = typeof sent === 'string' ? sent : sent?.chatId;
  console.log('chatId', chatId);
  // 최종 결과는 SEND_RESULT 웹훅이 권장. 직접 확인하려면:
  console.log(await kat.getMessageResult(chatId));
} catch (err) {
  if (err instanceof KatError) console.error(err.status, err.code, err.message);
  else throw err;
  process.exitCode = 1;
}
