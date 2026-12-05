// typecastTts(), against a fake HTTP server. Loopback only.
import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import { VoiceServiceError, pcm16ToAlaw, pcm16ToUlaw, typecastTts } from '../voice.js';
import { _wavHead } from '../voice-pipeline.js';

function wavHead(rate, size = 0xffffffff, channels = 1) {
  const head = Buffer.alloc(44);
  head.write('RIFF', 0, 'latin1');
  head.writeUInt32LE(0xffffffff, 4);
  head.write('WAVEfmt ', 8, 'latin1');
  head.writeUInt32LE(16, 16);
  head.writeUInt16LE(1, 20);
  head.writeUInt16LE(channels, 22);
  head.writeUInt32LE(rate, 24);
  head.writeUInt32LE(rate * 2 * channels, 28);
  head.writeUInt16LE(2 * channels, 32);
  head.writeUInt16LE(16, 34);
  head.write('data', 36, 'latin1');
  head.writeUInt32LE(size, 40);
  return head;
}

function tone(n, value = 1000) {
  const out = Buffer.alloc(n * 2);
  for (let i = 0; i < n; i++) out.writeInt16LE(value, i * 2);
  return out;
}

async function withServer(fn) {
  const seen = [];
  const server = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (d) => (raw += d));
    req.on('end', async () => {
      const body = JSON.parse(raw);
      seen.push({ url: req.url, headers: req.headers, body });
      if (body.text === 'denied') {
        res.writeHead(401, { 'Content-Type': 'application/json' });
        res.end('{"message":"bad key","error_code":"AUTH_TOKEN_INVALID"}');
        return;
      }
      if (req.url === '/whole') {
        // one WAV file with a length, at 44.1 kHz
        res.end(Buffer.concat([wavHead(44100, 4410 * 2), tone(4410)]));
        return;
      }
      // 100 ms, streamed in odd-sized pieces that split the header
      const data = Buffer.concat([wavHead(32000), tone(3200)]);
      res.writeHead(200, { 'Content-Type': 'audio/wav' });
      res.write(data.subarray(0, 7));
      for (let at = 7; at < data.length; at += 999) {
        res.write(data.subarray(at, at + 999));
        await new Promise((r) => setTimeout(r, 2));
      }
      res.end();
    });
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  try {
    await fn(`http://127.0.0.1:${server.address().port}`, seen);
  } finally {
    server.close();
  }
}

const collect = async (tts, text, codec = 'PCMU') => {
  const out = [];
  for await (const chunk of tts.stream(text, { codec })) out.push(chunk);
  return out;
};

test('typecastTts streams 32 kHz WAV as the call codec', () =>
  withServer(async (base, seen) => {
    const tts = typecastTts({
      apiKey: 'tc-key',
      voiceId: 'tc_123',
      language: 'kor',
      prompt: { emotion_type: 'preset', emotion_preset: 'happy' },
      output: { audio_tempo: 1.1, audio_format: 'mp3' },
      options: { output: { audio_pitch: 2 } },
      url: `${base}/stream`,
    });
    const chunks = await collect(tts, '안녕하세요');
    assert.ok(chunks.length > 1); // sent on as it arrives
    assert.deepEqual(Buffer.concat(chunks), pcm16ToUlaw(tone(800)));
    assert.deepEqual(Buffer.concat(await collect(tts, '네', 'PCMA')), pcm16ToAlaw(tone(800)));
    assert.equal(seen[0].url, '/stream');
    assert.equal(seen[0].headers['x-api-key'], 'tc-key');
    assert.deepEqual(seen[0].body, {
      voice_id: 'tc_123',
      text: '안녕하세요',
      model: 'ssfm-v30',
      language: 'kor',
      prompt: { emotion_type: 'preset', emotion_preset: 'happy' },
      output: { audio_tempo: 1.1, audio_format: 'wav', audio_pitch: 2 },
    });
  }));

test('typecastTts handles other sample rates and errors', () =>
  withServer(async (base, seen) => {
    const tts = typecastTts({ apiKey: 'k', voiceId: 'tc_1', model: 'ssfm-v21', url: `${base}/whole` });
    assert.deepEqual(Buffer.concat(await collect(tts, '하나')), pcm16ToUlaw(tone(800)));
    assert.deepEqual(seen[0].body, { voice_id: 'tc_1', text: '하나', model: 'ssfm-v21', output: { audio_format: 'wav' } });
    await assert.rejects(collect(tts, 'denied'), (err) => err instanceof VoiceServiceError && err.status === 401);
  }));

test('_wavHead', () => {
  assert.equal(_wavHead(Buffer.from('RIF'), 32000), null);
  assert.equal(_wavHead(wavHead(16000).subarray(0, 30), 32000), null);
  assert.deepEqual(_wavHead(wavHead(16000), 32000), [16000, 44]);
  assert.deepEqual(_wavHead(Buffer.from([1, 2, 3, 4]), 32000), [32000, 0]); // raw PCM
  assert.deepEqual(_wavHead(Buffer.alloc(40), 24000), [24000, 0]);
  assert.throws(() => _wavHead(wavHead(32000, 0xffffffff, 2), 32000), VoiceServiceError);
});
