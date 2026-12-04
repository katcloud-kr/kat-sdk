// 미디어 스트림 기본형: 발신자 목소리를 그대로 돌려주고, 키패드 1 을 누르면 통화를 끝냅니다.
//   KATCLOUD_WEBHOOK_SECRET=whsec_... node examples/node/echo-server.mjs
//
// KAT Cloud 는 공개 wss:// 주소에만 연결합니다. 이 서버(8080) 앞에 TLS 프록시나 터널을 두고
// 그 주소를 번호의 streamUrl 로 넣으세요. 로컬 시험은 echo.test.mjs(FakePhone) 로 합니다.
import { pathToFileURL } from 'node:url';
import { MediaStreamServer } from '../../node/voice.js';

export async function handle(call) {
  console.log('통화 시작:', call.callId, call.from, '->', call.to, call.codec);
  for await (const event of call) {
    if (event.type === 'media') call.sendAudio(event.audio); // 받은 20 ms 를 그대로 돌려줌
    else if (event.type === 'dtmf' && event.digit === '1') return; // 핸들러가 끝나면 통화가 끊김
  }
  console.log('통화 끝:', call.callId);
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const server = new MediaStreamServer(handle, { port: 8080, secret: process.env.KATCLOUD_WEBHOOK_SECRET || undefined });
  await server.start();
  console.log('listening on', server.port);
}
