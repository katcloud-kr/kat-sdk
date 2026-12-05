// 0.13.0: per-speaker recordings, transcript helpers, recording download, iterators,
// call announcement audio, chat media upload, CALL_INCOMING answers. Fake fetch, no network.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { KatClient, KatError, IncomingCallAnswer, INCOMING_CALL_TIMEOUT_MS, callTranscript } from '../index.js';

/** handler(call) -> [status, body]; body is an object (JSON), string or Buffer */
function router(handler) {
  const calls = [];
  const fn = async (url, init) => {
    const u = new URL(url);
    const call = { url, method: init.method, path: u.pathname, host: u.host, query: Object.fromEntries(u.searchParams), headers: init.headers, body: init.body };
    calls.push(call);
    const [status, body] = await handler(call);
    const bytes = body === undefined ? Buffer.alloc(0) : Buffer.isBuffer(body) ? body : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body));
    return {
      ok: status >= 200 && status < 300,
      status,
      headers: { get: () => null },
      text: async () => bytes.toString('utf8'),
      arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length),
    };
  };
  fn.calls = calls;
  return fn;
}

const make = (handler) => {
  const f = router(handler);
  const kat = new KatClient({ apiKey: 'zpa.1.secret', baseUrl: 'https://api.test', fetch: f });
  kat._sleep = async () => {};
  return [kat, f];
};

const collect = async (it) => {
  const out = [];
  for await (const x of it) out.push(x);
  return out;
};

const rec = (url, tracks = {}) => {
  const out = { url, expiresAt: '2026-12-05T02:00:00.000Z', contentLength: 10, contentType: 'audio/wav' };
  for (const [k, v] of Object.entries(tracks)) out[k] = { url: v, expiresAt: '2026-12-05T02:00:00.000Z', contentLength: 5, contentType: 'audio/wav' };
  return out;
};

const CALL = {
  callHistoryId: 'c1',
  summary: '예약 문의',
  sttAI: [{ role: 'agent', text: '안녕하세요', timestamp: 0.5 }, { role: 'customer', text: '예약요' }],
  sttDirect: [{ role: 'agent', text: '상담원입니다', timestamp: 3 }],
  isRecorded: true,
};

test('includeTracks query', async () => {
  const [kat, f] = make(() => [200, { data: [], total: 0 }]);
  await kat.listCallHistory({ groupId: 1, includeTracks: true });
  assert.equal(f.calls.at(-1).query.includeTracks, 'true');
  await kat.listCallHistory({ groupId: 1 });
  assert.equal(f.calls.at(-1).query.includeTracks, undefined);
  await kat.getCallHistory('c1', 1, { includeTracks: true });
  assert.equal(f.calls.at(-1).path, '/call-history/c1');
  assert.deepEqual(f.calls.at(-1).query, { groupId: '1', includeTracks: 'true' });
});

test('transcript and summary', async () => {
  const [kat] = make(() => [200, CALL]);
  const lines = await kat.getCallTranscript('c1', 1);
  assert.deepEqual(lines.map((l) => l.source), ['AI', 'AI', 'DIRECT']);
  assert.deepEqual(lines[0], { source: 'AI', role: 'agent', text: '안녕하세요', timestamp: 0.5 });
  assert.equal(lines[1].timestamp, null);
  assert.equal(await kat.getCallSummary('c1', 1), '예약 문의');
  assert.deepEqual(callTranscript({ isRecorded: false }), []);
  const [kat2] = make(() => [200, { callHistoryId: 'c1', isRecorded: false }]);
  assert.equal(await kat2.getCallSummary('c1', 1), null);
});

test('AI outbound analysis', async () => {
  const [kat] = make((c) => {
    if (c.path === '/group/1/ai-outbound/calls/r1') return [200, { requestId: 'r1', status: 'COMPLETED', analysisStatus: 'READY', callHistoryId: 'c1' }];
    if (c.path === '/call-history/c1') return [200, CALL];
    return [404, { message: 'no' }];
  });
  const out = await kat.getAiOutboundAnalysis(1, 'r1');
  assert.equal(out.analysisStatus, 'READY');
  assert.equal(out.summary, '예약 문의');
  assert.equal(out.transcript.length, 3);
  assert.equal(out.call.callHistoryId, 'c1');

  const [kat2, f2] = make(() => [200, { requestId: 'r1', status: 'COMPLETED', analysisStatus: 'NOT_APPLICABLE', callHistoryId: 'c1' }]);
  const out2 = await kat2.getAiOutboundAnalysis(1, 'r1');
  assert.equal(f2.calls.length, 1);
  assert.deepEqual([out2.transcript, out2.summary, out2.call], [[], null, null]);
});

test('download recording without the API key', async () => {
  const [kat, f] = make((c) => {
    if (c.host === 'api.test') {
      assert.equal(c.query.includeTracks, undefined);
      return [200, { callHistoryId: 'c1', recordingDirect: rec('https://store.test/mix.wav?sig=1') }];
    }
    assert.equal(c.headers['x-api-key'], undefined);
    return [200, Buffer.from('RIFFmix')];
  });
  assert.equal((await kat.downloadRecording('c1', 1)).toString(), 'RIFFmix');
  assert.equal(f.calls.at(-1).url, 'https://store.test/mix.wav?sig=1');
});

test('download a track to a path', async () => {
  const [kat] = make((c) => {
    if (c.host === 'api.test') {
      assert.equal(c.query.includeTracks, 'true');
      return [200, { recordingAI: rec('https://store.test/a.wav', { customer: 'https://store.test/c.wav', agent: 'https://store.test/g.wav' }) }];
    }
    return [200, Buffer.from({ '/c.wav': 'CUST', '/g.wav': 'AGNT' }[c.path])];
  });
  const dir = mkdtempSync(join(tmpdir(), 'kat-'));
  try {
    const p = join(dir, 'x.wav');
    assert.equal(await kat.downloadRecording('c1', 1, { source: 'ai', track: 'customer', path: p }), p);
    assert.equal(readFileSync(p, 'utf8'), 'CUST');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
  assert.equal((await kat.downloadRecording('c1', 1, { track: 'agent' })).toString(), 'AGNT');
});

test('expired URL: fetch the call once more', async () => {
  let n = 0;
  const [kat] = make((c) => {
    if (c.host === 'api.test') return [200, { recordingAI: rec(`https://store.test/${++n}.wav`) }];
    return c.path === '/1.wav' ? [403, '<Error>Request has expired</Error>'] : [200, Buffer.from('FRESH')];
  });
  assert.equal((await kat.downloadRecording('c1', 1)).toString(), 'FRESH');
  assert.equal(n, 2);

  const [kat2] = make((c) => (c.host === 'api.test' ? [200, { recordingAI: rec('https://store.test/x.wav') }] : [403, 'denied']));
  await assert.rejects(kat2.downloadRecording('c1', 1), (e) => e instanceof KatError && e.status === 403);
});

test('no recording', async () => {
  const [kat] = make(() => [200, { callHistoryId: 'c1', recordingAI: rec('https://store.test/a.wav') }]);
  await assert.rejects(kat.downloadRecording('c1', 1, { source: 'direct' }), (e) => e.code === 'NO_RECORDING');
  await assert.rejects(kat.downloadRecording('c1', 1, { track: 'customer' }), (e) => e.code === 'NO_RECORDING');
  await assert.rejects(kat.downloadRecording('c1', 1, { track: 'left' }), /track must be/);
});

const call = (i, updatedAt = '2026-12-05T01:00:00.000Z') => ({ callHistoryId: `c${i}`, updatedAt });

test('iterateCallHistory by offset', async () => {
  const rows = [0, 1, 2, 3, 4].map((i) => call(i));
  const [kat, f] = make((c) => {
    const off = Number(c.query.offset), lim = Number(c.query.limit);
    return [200, { data: rows.slice(off, off + lim), total: 5 }];
  });
  const got = await collect(kat.iterateCallHistory({ groupId: 1, pageSize: 2, includeTracks: true }));
  assert.deepEqual(got.map((c) => c.callHistoryId), ['c0', 'c1', 'c2', 'c3', 'c4']);
  assert.deepEqual(f.calls.map((c) => c.query.offset), ['0', '2', '4']);
  assert.equal(f.calls[0].query.includeTracks, 'true');
  assert.equal(f.calls[0].query.pageSize, undefined);

  const pages = [[call(1), call(2)], [call(2), call(3)], [call(4)]];
  const [kat2] = make(() => [200, { data: pages.shift(), total: 9 }]);
  assert.deepEqual((await collect(kat2.iterateCallHistory({ groupId: 1, pageSize: 2 }))).map((c) => c.callHistoryId), ['c1', 'c2', 'c3', 'c4']);
});

test('iterateCallHistory with updatedAfter keeps calls sharing a second', async () => {
  const rows = [
    call(1, '2026-12-05T01:00:01.000Z'),
    call(2, '2026-12-05T01:00:05.000Z'),
    call(3, '2026-12-05T01:00:05.000Z'),
    call(4, '2026-12-05T01:00:05.000Z'),
    call(5, '2026-12-05T01:00:09.000Z'),
  ];
  const serve = (list) => (c) => {
    const match = list.filter((r) => r.updatedAt > c.query.updatedAfter);
    const off = Number(c.query.offset ?? 0), lim = Number(c.query.limit);
    return [200, { data: match.slice(off, off + lim), total: match.length }];
  };
  const [kat, f] = make(serve(rows));
  const got = await collect(kat.iterateCallHistory({ groupId: 1, updatedAfter: '2026-12-05T00:00:00.000Z', pageSize: 2 }));
  assert.deepEqual(got.map((c) => c.callHistoryId), ['c1', 'c2', 'c3', 'c4', 'c5']);
  assert.equal(f.calls[1].query.updatedAfter, '2026-12-05T01:00:04.000Z');
  assert.equal(f.calls[0].query.offset, undefined);

  const same = [0, 1, 2, 3, 4].map((i) => call(i, '2026-12-05T01:00:05.000Z')).concat([call(9, '2026-12-05T01:00:06.000Z')]);
  const [kat2, f2] = make(serve(same));
  const got2 = await collect(kat2.iterateCallHistory({ groupId: 1, updatedAfter: '2026-12-05T00:00:00Z', pageSize: 2 }));
  assert.deepEqual(got2.map((c) => c.callHistoryId), ['c0', 'c1', 'c2', 'c3', 'c4', 'c9']);
  assert.ok(f2.calls.length < 10);
});

test('iterateAiOutboundCalls follows nextCursor', async () => {
  const pages = {
    '': { items: [{ requestId: 'a' }, { requestId: 'b' }], nextCursor: 'k2', queuedCount: 0 },
    k2: { items: [{ requestId: 'c' }], nextCursor: null, queuedCount: 0 },
  };
  const [kat, f] = make((c) => {
    assert.equal(c.path, '/group/7/ai-outbound/calls');
    assert.equal(c.query.status, 'QUEUED');
    return [200, pages[c.query.cursor ?? '']];
  });
  const got = await collect(kat.iterateAiOutboundCalls(7, { status: 'QUEUED', pageSize: 2 }));
  assert.deepEqual(got.map((c) => c.requestId), ['a', 'b', 'c']);
  assert.equal(f.calls[0].query.limit, '2');
});

test('iterateKakaoMessages by offset', async () => {
  const rows = [{ chatId: '0' }, { chatId: '1' }, { chatId: '2' }];
  const [kat, f] = make((c) => {
    assert.equal(c.path, '/message/kakao/messages');
    assert.deepEqual([c.query.groupId, c.query.resultStatus, c.query.from], ['4', 'FAILED', '2026-12-01T00:00:00Z']);
    const off = Number(c.query.offset), lim = Number(c.query.limit);
    return [200, { total: 3, items: rows.slice(off, off + lim) }];
  });
  const got = await collect(kat.iterateKakaoMessages({ groupId: 4, resultStatus: 'FAILED', from: '2026-12-01T00:00:00Z', pageSize: 2 }));
  assert.deepEqual(got.map((m) => m.chatId), ['0', '1', '2']);
  assert.equal(f.calls.length, 2);
});

test('call announcement upload (bytes and path)', async () => {
  const [kat, f] = make(() => [200, { inbound: { messageType: 'CUSTOM_AUDIO' } }]);
  const out = await kat.uploadCallAnnouncementAudio(3, Buffer.from('RIFF....WAVE'), { direction: 'INBOUND' });
  assert.equal(out.inbound.messageType, 'CUSTOM_AUDIO');
  let c = f.calls.at(-1);
  assert.deepEqual([c.method, c.path, c.query], ['PUT', '/group/3/call-announcement/audio', { direction: 'INBOUND' }]);
  assert.ok(c.body instanceof FormData);
  let file = c.body.get('file');
  assert.equal(file.name, 'announcement.wav');
  assert.equal(Buffer.from(await file.arrayBuffer()).toString(), 'RIFF....WAVE');

  const dir = mkdtempSync(join(tmpdir(), 'kat-'));
  try {
    const p = join(dir, 'hello.mp3');
    writeFileSync(p, 'ID3mp3');
    await kat.uploadCallAnnouncementAudio(3, p);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
  c = f.calls.at(-1);
  assert.deepEqual(c.query, {});
  file = c.body.get('file');
  assert.equal(file.name, 'hello.mp3');
  assert.equal(Buffer.from(await file.arrayBuffer()).toString(), 'ID3mp3');
});

test('call announcement download and delete', async () => {
  const [kat, f] = make((c) => {
    if (c.method === 'GET') {
      assert.equal(c.headers['x-api-key'], 'zpa.1.secret');
      return [200, Buffer.from([0x52, 0x49, 0x46, 0x46, 0x00, 0xff])];
    }
    return [200, { code: '0', message: 'ok', result: { inbound: {} } }];
  });
  const wav = await kat.downloadCallAnnouncementAudio(3, { direction: 'OUTBOUND' });
  assert.deepEqual([...wav], [0x52, 0x49, 0x46, 0x46, 0x00, 0xff]);
  assert.deepEqual(f.calls.at(-1).query, { direction: 'OUTBOUND' });
  const dir = mkdtempSync(join(tmpdir(), 'kat-'));
  try {
    const p = join(dir, 'a.wav');
    await kat.downloadCallAnnouncementAudio(3, { path: p });
    assert.deepEqual([...readFileSync(p)], [0x52, 0x49, 0x46, 0x46, 0x00, 0xff]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
  assert.deepEqual(await kat.deleteCallAnnouncementAudio(3, { direction: 'BOTH' }), { inbound: {} });
  assert.deepEqual([f.calls.at(-1).method, f.calls.at(-1).query], ['DELETE', { direction: 'BOTH' }]);

  const [kat2] = make(() => [404, { status: 404, code: 'KC030', message: 'not KAT' }]);
  await assert.rejects(kat2.downloadCallAnnouncementAudio(3), (e) => e instanceof KatError && e.code === 'KC030');
});

test('chat media upload', async () => {
  const [kat, f] = make(() => [200, { urls: ['chat/1/a.jpg', 'chat/1/b.jpg'] }]);
  const out = await kat.uploadChatMedia([Buffer.from([0xff, 0xd8]), { name: 'photo.png', data: Buffer.from('PNG'), type: 'image/png' }]);
  assert.deepEqual(out.urls, ['chat/1/a.jpg', 'chat/1/b.jpg']);
  const c = f.calls.at(-1);
  assert.deepEqual([c.method, c.path], ['POST', '/chat/media/upload']);
  const files = c.body.getAll('files');
  assert.deepEqual(files.map((x) => x.name), ['image1.jpg', 'photo.png']);
  assert.equal(files[1].type, 'image/png');
  await assert.rejects(kat.uploadChatMedia([1, 2, 3, 4].map(() => Buffer.from('x'))), /1 to 3/);
});

test('CALL_INCOMING answers', () => {
  const A = IncomingCallAnswer;
  assert.equal(INCOMING_CALL_TIMEOUT_MS, 5000);
  assert.deepEqual(A.aiAgent(12), { action: 'ai_agent', agentId: 12 });
  assert.deepEqual(A.sip(), { action: 'sip' });
  assert.deepEqual(A.sip(3), { action: 'sip', trunkId: 3 });
  assert.deepEqual(A.human(), { action: 'human' });
  assert.deepEqual(A.reject(), { action: 'reject' });
  assert.deepEqual(A.reject({ busy: true }), { action: 'reject', reason: 'busy' });
  assert.deepEqual(A.stream('wss://ai.example.com/ws', { codec: 'PCMA', statusCallbackUrl: 'https://ex.com/s', metadata: { k: 1 } }), {
    action: 'stream',
    streamUrl: 'wss://ai.example.com/ws',
    codec: 'PCMA',
    statusCallbackUrl: 'https://ex.com/s',
    metadata: { k: 1 },
  });
  assert.deepEqual(A.forward(['01011112222', ['0212345678', 20], { number: '07012345678', timeoutSec: 10 }]), {
    action: 'forward',
    targets: [{ number: '01011112222' }, { number: '0212345678', timeoutSec: 20 }, { number: '07012345678', timeoutSec: 10 }],
  });
  for (const bad of [
    () => A.aiAgent(0),
    () => A.aiAgent('12'),
    () => A.sip(-1),
    () => A.stream('https://x'),
    () => A.stream('wss://x', { codec: 'opus' }),
    () => A.stream('wss://x', { metadata: { k: 'x'.repeat(5000) } }),
    () => A.forward([]),
    () => A.forward(Array(6).fill('010')),
    () => A.forward([['01011112222', 4]]),
    () => A.forward([['01011112222', 61]]),
    () => A.forward(Array(4).fill(['01011112222', 60])),
  ]) {
    assert.throws(bad);
  }
});
