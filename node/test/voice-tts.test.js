// deepgramTts() and googleTts(), against a fake HTTP server. Loopback only.
import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import { VoiceServiceError, deepgramTts, googleTts } from '../voice.js';
import { _stripWav } from '../voice-pipeline.js';

function wav(samples) {
  const fmt = Buffer.alloc(16);
  fmt.writeUInt16LE(7, 0); // mu-law
  fmt.writeUInt16LE(1, 2);
  fmt.writeUInt32LE(8000, 4);
  fmt.writeUInt32LE(8000, 8);
  fmt.writeUInt16LE(1, 12);
  fmt.writeUInt16LE(8, 14);
  const chunk = (id, data) => {
    const head = Buffer.alloc(8);
    head.write(id, 0, 'latin1');
    head.writeUInt32LE(data.length, 4);
    return Buffer.concat([head, data, data.length % 2 ? Buffer.alloc(1) : Buffer.alloc(0)]);
  };
  const body = Buffer.concat([Buffer.from('WAVE'), chunk('fmt ', fmt), chunk('LIST', Buffer.from('abc')), chunk('data', samples)]);
  const head = Buffer.alloc(8);
  head.write('RIFF', 0, 'latin1');
  head.writeUInt32LE(body.length, 4);
  return Buffer.concat([head, body]);
}

const collect = async (tts, text, codec = 'PCMU') => {
  const out = [];
  for await (const chunk of tts.stream(text, { codec })) out.push(chunk);
  return Buffer.concat(out);
};

test('deepgramTts and googleTts', async () => {
  const seen = [];
  const server = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', () => {
      const body = JSON.parse(raw);
      seen.push({ url: req.url, headers: req.headers, body });
      if (req.url.startsWith('/speak')) res.end(Buffer.alloc(320, 0x55));
      else if (body.input.text === 'bad') res.end('not json');
      else res.end(JSON.stringify({ audioContent: wav(Buffer.alloc(160, 0x66)).toString('base64') }));
    });
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    const dg = deepgramTts({ apiKey: 'dg', baseUrl: `${base}/speak`, options: { model: 'aura-2-x' } });
    const google = googleTts({ apiKey: 'gk', voice: 'ko-KR-Test', url: `${base}/synth`, options: { audioConfig: { speakingRate: 1.2 } } });
    assert.deepEqual(await collect(dg, '안녕하세요', 'PCMA'), Buffer.alloc(320, 0x55));
    assert.deepEqual(await collect(google, '안녕하세요'), Buffer.alloc(160, 0x66));
    await assert.rejects(collect(google, 'bad'), VoiceServiceError);
    await collect(googleTts({ accessToken: async () => 'tok', project: 'p1', url: `${base}/synth` }), '네');
    assert.throws(() => googleTts({}), TypeError);
  } finally {
    server.close();
  }
  assert.equal(seen[0].url, '/speak?model=aura-2-x&encoding=alaw&sample_rate=8000&container=none');
  assert.deepEqual([seen[0].headers.authorization, seen[0].body], ['Token dg', { text: '안녕하세요' }]);
  assert.deepEqual([seen[1].url, seen[1].headers['x-goog-api-key']], ['/synth', 'gk']);
  assert.deepEqual([seen[3].headers.authorization, seen[3].headers['x-goog-user-project']], ['Bearer tok', 'p1']);
  assert.equal(seen[3].headers['x-goog-api-key'], undefined);
  assert.deepEqual(seen[1].body, {
    input: { text: '안녕하세요' },
    voice: { languageCode: 'ko-KR', name: 'ko-KR-Test' },
    audioConfig: { audioEncoding: 'MULAW', sampleRateHertz: 8000, speakingRate: 1.2 },
  });
});

test('googleTts reuses a token from the function and fetches a new one after 401 or five minutes', async (t) => {
  const valid = new Set(['tok1', 'tok2', 'tok3']);
  const seen = [];
  const server = http.createServer((req, res) => {
    req.resume();
    req.on('end', () => {
      seen.push(req.headers.authorization);
      if (!valid.has(req.headers.authorization.slice(7))) {
        res.statusCode = 401;
        res.end('expired');
      } else res.end(JSON.stringify({ audioContent: Buffer.alloc(80, 0x66).toString('base64') }));
    });
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const url = `http://127.0.0.1:${server.address().port}/synth`;
  let n = 0;
  const now = t.mock.method(Date, 'now', () => 1_000_000);
  try {
    const google = googleTts({ accessToken: () => `tok${++n}`, url });
    assert.equal((await collect(google, '하나')).length, 80);
    assert.equal((await collect(google, '둘')).length, 80);
    assert.equal(n, 1); // the same token for both sentences
    valid.delete('tok1'); // it expires on the server
    assert.equal((await collect(google, '셋')).length, 80);
    assert.equal(n, 2);
    now.mock.mockImplementation(() => 1_000_000 + 5 * 60 * 1000 + 1);
    await collect(google, '넷');
    assert.equal(n, 3);
    valid.clear(); // a fresh token that is refused too is not retried again
    await assert.rejects(collect(google, '다섯'), (err) => err instanceof VoiceServiceError && err.status === 401);
    assert.equal(n, 4);
    await assert.rejects(collect(googleTts({ accessToken: 'plain', url }), '여섯'), VoiceServiceError);
  } finally {
    server.close();
  }
  assert.deepEqual(seen, [
    'Bearer tok1', 'Bearer tok1', 'Bearer tok1', 'Bearer tok2', 'Bearer tok3',
    'Bearer tok3', 'Bearer tok4', 'Bearer plain',
  ]);
});

test('_stripWav', () => {
  assert.deepEqual(_stripWav(Buffer.from([0x11, 0x22])), Buffer.from([0x11, 0x22]));
  assert.deepEqual(_stripWav(wav(Buffer.from([1, 2, 3]))), Buffer.from([1, 2, 3]));
  assert.equal(_stripWav(Buffer.from('RIFF\0\0\0\0WAVE', 'latin1')).length, 0);
});
