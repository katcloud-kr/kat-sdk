// FakePhone 으로 echo-server.mjs 의 handle 을 시험합니다. 공개 주소·터널·전화 없이 로컬에서 끝납니다.
//   node --test examples/node/echo.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { FakePhone, MediaStreamServer } from '../../node/voice.js';
import { handle } from './echo-server.mjs';

test('목소리를 돌려주고 1 을 누르면 끊는다', async () => {
  const server = await new MediaStreamServer(handle, { host: '127.0.0.1', port: 0 }).start();
  const phone = await new FakePhone(server, { from: '01012345678' }).connect();
  try {
    await phone.sendAudio(Buffer.alloc(800, 0x11)); // 100 ms, 20 ms 씩 실제 통화 속도로
    const heard = await phone.waitForAudio(0.1);
    assert.deepEqual(heard, Buffer.alloc(800, 0x11));
    await phone.press('1');
    assert.equal(await phone.waitClosed(), 1000); // 서버가 정상 종료
  } finally {
    await phone.hangup();
    await server.close();
  }
});
