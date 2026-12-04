// FakePhone: KAT Cloud's side of a call, for testing handlers without a phone or a tunnel. Loopback only.
import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { FRAME_BYTES, FakePhone, MediaStreamServer, alawToPcm16, pcm16ToAlaw } from '../voice.js';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function wav(pcm, rate) {
  const fmt = Buffer.alloc(16);
  fmt.writeUInt16LE(1, 0);
  fmt.writeUInt16LE(1, 2);
  fmt.writeUInt32LE(rate, 4);
  fmt.writeUInt32LE(rate * 2, 8);
  fmt.writeUInt16LE(2, 12);
  fmt.writeUInt16LE(16, 14);
  const size = (n) => {
    const b = Buffer.alloc(4);
    b.writeUInt32LE(n, 0);
    return b;
  };
  const body = Buffer.concat([Buffer.from('WAVEfmt '), size(16), fmt, Buffer.from('data'), size(pcm.length), pcm]);
  return Buffer.concat([Buffer.from('RIFF'), size(body.length), body]);
}

test('FakePhone: echo, marks, keys and the caller hanging up', async () => {
  const seen = { events: [] };
  const server = await new MediaStreamServer(
    async (call) => {
      seen.call = call;
      for await (const event of call) {
        seen.events.push(event.type);
        if (event.type === 'media') {
          call.sendAudio(event.audio);
          call.mark('echoed');
        } else if (event.type === 'mark') seen.mark = event.name;
        else if (event.type === 'dtmf') call.sendDtmf(event.digit + '#');
        else if (event.type === 'transfer.failed') seen.transfer = event.data.transfer;
      }
    },
    { host: '127.0.0.1', port: 0 },
  ).start();
  const phone = await new FakePhone(server, { from: '01055556666', customParameters: { k: 'v' } }).connect();
  let took;
  let first;
  try {
    const started = Date.now();
    await phone.sendAudio(Buffer.alloc(1600, 0x11)); // 10 frames of 20 ms
    took = Date.now() - started;
    first = await phone.waitFor('media');
    await phone.waitForAudio(0.2);
    await phone.press('4');
    await phone.waitFor((m) => m.event === 'dtmf' && m.dtmf.digit === '#');
    phone.sendEvent('transfer.failed', { reason: 'NO_TARGET_ANSWERED' });
    await sleep(100);
  } finally {
    await phone.hangup();
    await server.close();
  }
  assert.ok(took >= 170, `paced like a real call (${took} ms)`);
  assert.equal(Buffer.from(first.media.payload, 'base64').length, FRAME_BYTES);
  assert.deepEqual(phone.audio, Buffer.alloc(1600, 0x11));
  assert.equal(phone.dtmf, '4#');
  assert.equal(phone.closeCode, 1000);
  const { call } = seen;
  assert.deepEqual([call.from, call.customParameters, call.codec], ['01055556666', { k: 'v' }, 'PCMU']);
  assert.equal(call.streamId, phone.streamId);
  assert.equal(seen.mark, 'echoed'); // answered as if played
  assert.deepEqual(seen.transfer, { reason: 'NO_TARGET_ANSWERED' });
  assert.equal(seen.events.at(-1), 'stop');
});

test('FakePhone: WAV files, A-law, signed connections, the handler hanging up', async () => {
  const got = [];
  const server = await new MediaStreamServer(
    async (call) => {
      for await (const event of call) {
        if (event.type !== 'media') continue;
        got.push(event.audio);
        if (Buffer.concat(got).length >= 320) {
          call.sendPcm16(Buffer.alloc(320));
          return; // the handler ends the call
        }
      }
    },
    { host: '127.0.0.1', port: 0, secret: 'whsec_t' },
  ).start();
  const folder = await mkdtemp(join(tmpdir(), 'fakephone-'));
  const pcm16k = Buffer.alloc(1280);
  for (let i = 0; i < 640; i++) pcm16k.writeInt16LE(1000, i * 2); // 40 ms at 16 kHz
  const path = join(folder, 'hello.wav');
  await writeFile(path, wav(pcm16k, 16000));
  let phone;
  let code;
  try {
    await assert.rejects(new FakePhone(server).connect(), /HTTP 401/); // unsigned
    phone = await new FakePhone(server, { codec: 'PCMA', secret: 'whsec_t' }).connect();
    await phone.sendFile(path, { realtime: false });
    code = await phone.waitClosed();
  } finally {
    await phone?.hangup();
    await server.close();
    await rm(folder, { recursive: true, force: true });
  }
  assert.equal(code, 1000);
  assert.ok(phone.ended);
  const expected = Buffer.alloc(640);
  for (let i = 0; i < 320; i++) expected.writeInt16LE(1000, i * 2);
  assert.deepEqual(Buffer.concat(got), pcm16ToAlaw(expected));
  assert.deepEqual(phone.pcm16, alawToPcm16(Buffer.alloc(160, 0xd5)));
});

test('FakePhone: marks answered by hand, timeouts', async () => {
  const server = await new MediaStreamServer(
    async (call) => {
      call.mark('m1');
      for await (const event of call) if (event.type === 'mark') call.sendAudio(Buffer.alloc(160, 1));
    },
    { host: '127.0.0.1', port: 0 },
  ).start();
  const phone = await new FakePhone(`ws://127.0.0.1:${server.port}/`, { autoMark: false }).connect();
  try {
    const mark = await phone.waitFor('mark');
    await assert.rejects(phone.waitFor('media', { timeoutMs: 200 }), /no media/);
    phone.ackMark(mark.mark.name);
    await phone.waitFor('media');
    assert.deepEqual(phone.events, ['mark', 'media']);
  } finally {
    await phone.hangup();
    await server.close();
  }
});
