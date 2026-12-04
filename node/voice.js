// KAT Cloud voice agents on media streams — zero dependencies, Node 18+.
// Docs: https://katcloud.kr/docs/voice
//
//   import { MediaStreamServer, openaiRealtime } from '@katcloud/sdk/voice';
//
//   const server = new MediaStreamServer(async (call) => {
//     for await (const event of call) {
//       if (event.type === 'media') await call.sendAudio(event.audio); // echo
//     }
//   }, { port: 8080, secret: 'whsec_...' });
//   await server.start();
//
// KAT Cloud only connects to public wss:// addresses: put this server behind a TLS
// proxy, or pass `tls: { key, cert }`.

import { createHash, randomBytes } from 'node:crypto';
import http from 'node:http';
import https from 'node:https';
import { verifyWebhookSignature } from './index.js';

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
const MAX_MESSAGE = 4 * 1024 * 1024;
export const SAMPLE_RATE = 8000;
export const FRAME_BYTES = 160;

// ---------------------------------------------------------------- WebSocket (RFC 6455)

export class WebSocketClosed extends Error {
  constructor(code = 1006) {
    super(`websocket closed (${code})`);
    this.name = 'WebSocketClosed';
    this.code = code;
  }
}

const acceptValue = (key) => createHash('sha1').update(key + GUID).digest('base64');

/** Minimal WebSocket over a connected socket. `recv()` resolves with a string (text) or Buffer (binary). */
export class WebSocketConnection {
  constructor(socket, mask, head) {
    this.socket = socket;
    this.mask = mask; // clients mask what they send
    this.closed = false;
    this.closeCode = null;
    this._buf = head && head.length ? Buffer.from(head) : Buffer.alloc(0);
    this._queue = [];
    this._waiters = [];
    this._parts = [];
    this._size = 0;
    this._opcode = 0;
    socket.on('data', (d) => {
      this._buf = this._buf.length ? Buffer.concat([this._buf, d]) : d;
      this._parse();
    });
    socket.on('close', () => this._end(1006));
    socket.on('error', () => this._end(1006));
    if (this._buf.length) queueMicrotask(() => this._parse());
  }

  _end(code) {
    if (this.closed) return;
    this.closed = true;
    this.closeCode = code;
    try {
      this.socket.destroy();
    } catch {
      /* already gone */
    }
    for (const w of this._waiters.splice(0)) w.reject(new WebSocketClosed(code));
  }

  _frame(opcode, payload) {
    const n = payload.length;
    const m = this.mask ? 0x80 : 0;
    let head;
    if (n < 126) head = Buffer.from([0x80 | opcode, m | n]);
    else if (n < 65536) {
      head = Buffer.alloc(4);
      head[0] = 0x80 | opcode;
      head[1] = m | 126;
      head.writeUInt16BE(n, 2);
    } else {
      head = Buffer.alloc(10);
      head[0] = 0x80 | opcode;
      head[1] = m | 127;
      head.writeBigUInt64BE(BigInt(n), 2);
    }
    if (!this.mask) return Buffer.concat([head, payload]);
    const key = randomBytes(4);
    const masked = Buffer.allocUnsafe(n);
    for (let i = 0; i < n; i++) masked[i] = payload[i] ^ key[i & 3];
    return Buffer.concat([head, key, masked]);
  }

  _write(opcode, payload) {
    try {
      this.socket.write(this._frame(opcode, payload));
      return true;
    } catch {
      this._end(1006);
      return false;
    }
  }

  _parse() {
    while (!this.closed) {
      const buf = this._buf;
      if (buf.length < 2) return;
      let n = buf[1] & 0x7f;
      let offset = 2;
      if (n === 126) {
        if (buf.length < 4) return;
        n = buf.readUInt16BE(2);
        offset = 4;
      } else if (n === 127) {
        if (buf.length < 10) return;
        const big = buf.readBigUInt64BE(2);
        if (big > BigInt(MAX_MESSAGE)) return this.close(1009);
        n = Number(big);
        offset = 10;
      }
      if (n > MAX_MESSAGE) return this.close(1009);
      const masked = (buf[1] & 0x80) !== 0;
      const total = offset + (masked ? 4 : 0) + n;
      if (buf.length < total) return;
      let payload = buf.subarray(total - n, total);
      if (masked) {
        const key = buf.subarray(offset, offset + 4);
        const out = Buffer.allocUnsafe(n);
        for (let i = 0; i < n; i++) out[i] = payload[i] ^ key[i & 3];
        payload = out;
      } else {
        payload = Buffer.from(payload);
      }
      this._buf = buf.subarray(total);
      const fin = (buf[0] & 0x80) !== 0;
      const opcode = buf[0] & 0x0f;
      if (opcode === 0x8) {
        const code = payload.length >= 2 ? payload.readUInt16BE(0) : 1005;
        this._write(0x8, payload.subarray(0, 2));
        return this._end(code);
      }
      if (opcode === 0x9) {
        this._write(0xa, payload);
        continue;
      }
      if (opcode === 0xa) continue;
      if (opcode === 0x1 || opcode === 0x2) {
        this._opcode = opcode;
        this._parts = [payload];
        this._size = n;
      } else if (opcode === 0x0) {
        this._parts.push(payload);
        this._size += n;
        if (this._size > MAX_MESSAGE) return this.close(1009);
      } else continue;
      if (fin) {
        const data = this._parts.length === 1 ? this._parts[0] : Buffer.concat(this._parts);
        this._parts = [];
        const message = this._opcode === 0x1 ? data.toString('utf8') : data;
        const waiter = this._waiters.shift();
        if (waiter) waiter.resolve(message);
        else this._queue.push(message);
      }
    }
  }

  /** Next message. Rejects with WebSocketClosed once the connection has ended. */
  recv() {
    if (this._queue.length) return Promise.resolve(this._queue.shift());
    if (this.closed) return Promise.reject(new WebSocketClosed(this.closeCode ?? 1006));
    return new Promise((resolve, reject) => this._waiters.push({ resolve, reject }));
  }

  /** Send text (string) or binary (Buffer/Uint8Array). Returns false when the connection is closed. */
  send(message) {
    if (this.closed) return false;
    return typeof message === 'string'
      ? this._write(0x1, Buffer.from(message, 'utf8'))
      : this._write(0x2, Buffer.from(message));
  }

  close(code = 1000) {
    if (this.closed) return;
    const payload = Buffer.alloc(2);
    payload.writeUInt16BE(code, 0);
    try {
      this.socket.end(this._frame(0x8, payload));
    } catch {
      /* ignore */
    }
    this.closed = true;
    this.closeCode = code;
    for (const w of this._waiters.splice(0)) w.reject(new WebSocketClosed(code));
  }
}

/**
 * Open ws:// or wss:// as a client.
 * @param {string} url
 * @param {{ headers?: Record<string,string>, timeoutMs?: number, tls?: object }} [opts]
 * @returns {Promise<WebSocketConnection>}
 */
export function connectWebSocket(url, opts = {}) {
  const u = new URL(url);
  if (u.protocol !== 'ws:' && u.protocol !== 'wss:') throw new Error('url must start with ws:// or wss://');
  const key = randomBytes(16).toString('base64');
  const lib = u.protocol === 'wss:' ? https : http;
  return new Promise((resolve, reject) => {
    const req = lib.request({
      host: u.hostname,
      port: u.port || (u.protocol === 'wss:' ? 443 : 80),
      path: u.pathname + u.search,
      headers: {
        ...(opts.headers ?? {}),
        Connection: 'Upgrade',
        Upgrade: 'websocket',
        'Sec-WebSocket-Key': key,
        'Sec-WebSocket-Version': '13',
      },
      timeout: opts.timeoutMs ?? 10000,
      ...(opts.tls ?? {}),
    });
    req.on('upgrade', (res, socket, head) => {
      if (res.headers['sec-websocket-accept'] !== acceptValue(key)) {
        socket.destroy();
        reject(new Error('websocket handshake failed: bad accept value'));
        return;
      }
      socket.setNoDelay(true);
      resolve(new WebSocketConnection(socket, true, head));
    });
    req.on('response', (res) => {
      res.resume();
      reject(new Error(`websocket handshake failed: HTTP ${res.statusCode}`));
    });
    req.on('timeout', () => req.destroy(new Error('websocket connect timed out')));
    req.on('error', reject);
    req.end();
  });
}

/**
 * HTTP(S) server that upgrades WebSocket requests. `check(req)` may return an HTTP status to refuse.
 * @returns {import('node:http').Server}
 */
export function createWebSocketServer({ tls, check } = {}, onConnection) {
  const server = tls ? https.createServer(tls) : http.createServer();
  server.on('request', (req, res) => {
    res.writeHead(426, { 'Content-Type': 'text/plain; charset=utf-8', Connection: 'close' });
    res.end('Upgrade Required');
  });
  server.on('upgrade', (req, socket, head) => {
    const key = req.headers['sec-websocket-key'];
    let status = 0;
    if (!key || String(req.headers.upgrade).toLowerCase() !== 'websocket') status = 400;
    else if (check) status = check(req) || 0;
    if (status) {
      const reason = http.STATUS_CODES[status] ?? 'Error';
      socket.end(`HTTP/1.1 ${status} ${reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
      return;
    }
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n' +
        `Sec-WebSocket-Accept: ${acceptValue(key)}\r\n\r\n`,
    );
    socket.setNoDelay(true);
    onConnection(new WebSocketConnection(socket, false, head), req);
  });
  return server;
}

// ---------------------------------------------------------------- G.711

function ulaw2lin(u) {
  u = ~u & 0xff;
  const t = (((u & 0x0f) << 3) + 0x84) << ((u & 0x70) >> 4);
  return u & 0x80 ? 0x84 - t : t - 0x84;
}

function lin2ulaw(s) {
  let sign = 0;
  if (s < 0) {
    sign = 0x80;
    s = -s;
  }
  if (s > 32635) s = 32635;
  s += 0x84;
  let exp = 7;
  for (let mask = 0x4000; exp > 0 && !(s & mask); mask >>= 1) exp--;
  return ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0f)) & 0xff;
}

function alaw2lin(a) {
  a ^= 0x55;
  let t = (a & 0x0f) << 4;
  const seg = (a & 0x70) >> 4;
  if (seg === 0) t += 8;
  else if (seg === 1) t += 0x108;
  else t = (t + 0x108) << (seg - 1);
  return a & 0x80 ? t : -t;
}

const ALAW_SEG_END = [0x1f, 0x3f, 0x7f, 0xff, 0x1ff, 0x3ff, 0x7ff, 0xfff];

function lin2alaw(s) {
  let mask = 0xd5;
  if (s < 0) {
    mask = 0x55;
    s = -s - 1;
  }
  s >>= 3;
  let seg = 0;
  while (seg < 8 && s > ALAW_SEG_END[seg]) seg++;
  if (seg >= 8) return 0x7f ^ mask;
  return ((seg << 4) | ((seg < 2 ? s >> 1 : s >> seg) & 0x0f)) ^ mask;
}

const tables = {};
function decodeTable(name) {
  if (!tables['d' + name]) {
    const t = new Int16Array(256);
    for (let i = 0; i < 256; i++) t[i] = name === 'u' ? ulaw2lin(i) : alaw2lin(i);
    tables['d' + name] = t;
  }
  return tables['d' + name];
}
function encodeTable(name) {
  if (!tables['e' + name]) {
    const t = new Uint8Array(65536);
    for (let i = 0; i < 65536; i++) t[i] = name === 'u' ? lin2ulaw(i - 32768) : lin2alaw(i - 32768);
    tables['e' + name] = t;
  }
  return tables['e' + name];
}
function decode(data, name) {
  const table = decodeTable(name);
  const out = Buffer.allocUnsafe(data.length * 2);
  for (let i = 0; i < data.length; i++) out.writeInt16LE(table[data[i]], i * 2);
  return out;
}
function encode(pcm, name) {
  const table = encodeTable(name);
  const n = pcm.length >> 1;
  const out = Buffer.allocUnsafe(n);
  for (let i = 0; i < n; i++) out[i] = table[pcm.readInt16LE(i * 2) + 32768];
  return out;
}

/** G.711 mu-law (PCMU) to 16-bit little-endian PCM. */
export const ulawToPcm16 = (data) => decode(Buffer.from(data), 'u');
/** 16-bit little-endian PCM to G.711 mu-law (PCMU). */
export const pcm16ToUlaw = (pcm) => encode(Buffer.from(pcm), 'u');
/** G.711 A-law (PCMA) to 16-bit little-endian PCM. */
export const alawToPcm16 = (data) => decode(Buffer.from(data), 'a');
/** 16-bit little-endian PCM to G.711 A-law (PCMA). */
export const pcm16ToAlaw = (pcm) => encode(Buffer.from(pcm), 'a');

/** Change the sample rate of 16-bit mono PCM. Good enough for speech between 8, 16 and 24 kHz. */
export function resamplePcm16(pcm, fromRate, toRate) {
  pcm = Buffer.from(pcm);
  if (fromRate === toRate || pcm.length < 2) return pcm;
  const n = pcm.length >> 1;
  if (fromRate % toRate === 0 && n >= fromRate / toRate) {
    const k = fromRate / toRate; // whole-number downsampling: average each group
    const outN = Math.floor(n / k);
    const out = Buffer.allocUnsafe(outN * 2);
    for (let i = 0; i < outN; i++) {
      let sum = 0;
      for (let j = 0; j < k; j++) sum += pcm.readInt16LE((i * k + j) * 2);
      out.writeInt16LE(Math.floor(sum / k), i * 2);
    }
    return out;
  }
  const outN = Math.max(1, Math.floor((n * toRate) / fromRate));
  const step = fromRate / toRate;
  const out = Buffer.allocUnsafe(outN * 2);
  for (let i = 0; i < outN; i++) {
    const pos = i * step;
    const j = Math.floor(pos);
    if (j >= n - 1) out.writeInt16LE(pcm.readInt16LE((n - 1) * 2), i * 2);
    else {
      const a = pcm.readInt16LE(j * 2);
      const b = pcm.readInt16LE((j + 1) * 2);
      out.writeInt16LE(Math.trunc(a + (b - a) * (pos - j)), i * 2);
    }
  }
  return out;
}

// ---------------------------------------------------------------- call

const END = Symbol('end');

/** One message from KAT Cloud: media, dtmf, mark, transfer.ringing/answered/failed or stop. */
export class StreamEvent {
  constructor(type, data, payload) {
    this.type = type;
    this.data = data;
    this.payload = payload ?? null; // base64 audio as received
  }
  /** Caller audio for `media` (raw G.711 in the call's codec). */
  get audio() {
    return this.payload ? Buffer.from(this.payload, 'base64') : Buffer.alloc(0);
  }
  get digit() {
    return this.data?.dtmf?.digit ?? null;
  }
  get name() {
    return this.data?.mark?.name ?? null;
  }
}

/** A phone call connected to your server. Iterate it with `for await` to receive events. */
export class Call {
  constructor(ws, start, headers) {
    this._ws = ws;
    this._queue = [];
    this._waiter = null;
    this._pendingMedia = 0;
    this.start = start;
    this.headers = headers;
    this.streamId = start.streamId || start.streamSid || '';
    this.callId = start.callId || start.callSid || '';
    this.accountId = start.accountId || start.accountSid || '';
    this.direction = start.direction ?? null;
    this.from = start.from ?? null;
    this.to = start.to ?? null;
    this.customParameters = start.customParameters || {};
    const encoding = start.mediaFormat?.encoding || 'audio/x-mulaw';
    this.codec = encoding.includes('alaw') ? 'PCMA' : 'PCMU';
    this.ended = false;
  }

  /** True for the console's connection test (no real caller). */
  get isTest() {
    return Boolean(this.customParameters.isTest);
  }

  _push(event) {
    if (event !== END && event.type === 'media') {
      if (this._pendingMedia >= 500) return; // 10 s behind: drop instead of growing
      this._pendingMedia++;
    }
    if (this._waiter) {
      const w = this._waiter;
      this._waiter = null;
      w(event);
    } else this._queue.push(event);
  }

  async *[Symbol.asyncIterator]() {
    while (true) {
      const event = this._queue.length ? this._queue.shift() : await new Promise((r) => (this._waiter = r));
      if (event === END) {
        this._queue.unshift(END);
        return;
      }
      if (event.type === 'media') this._pendingMedia--;
      yield event;
    }
  }

  /** Just the caller's audio chunks (raw G.711, 160 bytes per 20 ms). */
  async *audio() {
    for await (const event of this) if (event.type === 'media') yield event.audio;
  }

  /** The caller's audio as 16-bit little-endian PCM, 8 kHz mono. */
  async *pcm16() {
    for await (const chunk of this.audio()) yield this.codec === 'PCMA' ? alawToPcm16(chunk) : ulawToPcm16(chunk);
  }

  _send(message) {
    if (this.ended || this._ws.closed) return false;
    message.streamSid = this.streamId;
    return this._ws.send(JSON.stringify(message));
  }

  /** Play audio to the caller. Raw G.711 in the call's codec (`call.codec`). */
  sendAudio(audio) {
    return this.sendAudioBase64(Buffer.from(audio).toString('base64'));
  }
  sendAudioBase64(payload) {
    return this._send({ event: 'media', media: { payload } });
  }
  /** Play 16-bit little-endian mono PCM to the caller (resampled to 8 kHz if needed). */
  sendPcm16(pcm, sampleRate = SAMPLE_RATE) {
    const at8k = sampleRate === SAMPLE_RATE ? Buffer.from(pcm) : resamplePcm16(pcm, sampleRate, SAMPLE_RATE);
    return this.sendAudio(this.codec === 'PCMA' ? pcm16ToAlaw(at8k) : pcm16ToUlaw(at8k));
  }
  /** Ask for a `mark` event when everything sent so far has been played. */
  mark(name) {
    return this._send({ event: 'mark', mark: { name } });
  }
  /** Barge-in: drop audio that has not been played yet. */
  clear() {
    return this._send({ event: 'clear' });
  }
  /** Press keypad keys (0-9, *, #) toward the caller. */
  sendDtmf(digits) {
    let ok = true;
    for (const digit of String(digits)) ok = this._send({ event: 'dtmf', dtmf: { digit } }) && ok;
    return ok;
  }
  /**
   * Hand the call to a person (inbound calls only). Targets are numbers or `{ number, timeoutSec }`.
   * `onFail: 'resume'` returns to this stream when nobody answers.
   */
  transfer(targets, { onFail = 'hangup' } = {}) {
    const list = (Array.isArray(targets) ? targets : [targets]).map((t) =>
      typeof t === 'object' ? t : { number: String(t) },
    );
    return this._send({ event: 'transfer', transfer: { targets: list, onFail } });
  }
  /** End the call (closes the stream). */
  hangup() {
    this.ended = true;
    this._ws.close(1000);
  }
}

// ---------------------------------------------------------------- server

/**
 * WebSocket server that KAT Cloud connects to for each call. `handler(call)` runs once per call;
 * when it returns, the call is hung up.
 */
export class MediaStreamServer {
  /**
   * @param {(call: Call) => Promise<any> | any} handler
   * @param {{ host?: string, port?: number, path?: string, secret?: string | string[],
   *   toleranceSeconds?: number, tls?: object, onError?: (error: any) => void }} [opts]
   */
  constructor(handler, opts = {}) {
    this.handler = handler;
    this.host = opts.host ?? '0.0.0.0';
    this.port = opts.port ?? 8080;
    this.path = opts.path ?? null;
    this.secret = opts.secret ?? null;
    this.toleranceSeconds = opts.toleranceSeconds ?? 300;
    this.onError = opts.onError ?? null;
    this._connections = new Set();
    this._server = createWebSocketServer({ tls: opts.tls, check: (req) => this._check(req) }, (ws, req) => {
      this._connections.add(ws);
      this._serve(ws, req)
        .catch((e) => this._report(e))
        .finally(() => this._connections.delete(ws));
    });
  }

  _report(error) {
    try {
      this.onError?.(error);
    } catch {
      /* ignore */
    }
  }

  _check(req) {
    if (this.path !== null && new URL(req.url, 'http://x').pathname !== this.path) return 404;
    if (this.secret) {
      const h = req.headers;
      const ok = verifyWebhookSignature({
        rawBody: `${h['x-kat-call-id'] ?? ''}.${h['x-kat-stream-id'] ?? ''}`,
        timestamp: h['x-webhook-timestamp'],
        signature: h['x-webhook-signature'],
        secret: this.secret,
        toleranceSeconds: this.toleranceSeconds,
      });
      if (!ok) return 401;
    }
    return 0;
  }

  async _serve(ws, req) {
    let call = null;
    let running = null;
    try {
      while (true) {
        let raw;
        try {
          raw = await ws.recv();
        } catch {
          break;
        }
        if (typeof raw !== 'string') continue;
        let msg;
        try {
          msg = JSON.parse(raw);
        } catch {
          continue;
        }
        if (!msg || typeof msg !== 'object') continue;
        const kind = msg.event;
        if (kind === 'start' && !call) {
          call = new Call(ws, msg.start || {}, req.headers);
          if (!call.streamId) call.streamId = msg.streamSid || '';
          const current = call;
          running = (async () => {
            try {
              await this.handler(current);
            } catch (e) {
              this._report(e);
            } finally {
              current.ended = true;
              ws.close(1000);
            }
          })();
        } else if (!call || typeof kind !== 'string') continue;
        else if (kind === 'media') call._push(new StreamEvent('media', msg, msg.media?.payload));
        else if (kind === 'stop') {
          call._push(new StreamEvent('stop', msg));
          break;
        } else if (kind !== 'connected') call._push(new StreamEvent(kind, msg));
      }
    } finally {
      if (call) {
        call.ended = true;
        call._push(END);
      }
      if (running) await running;
      ws.close(1000);
    }
  }

  /** Start listening. Resolves with the server; `server.port` is the bound port. */
  start() {
    return new Promise((resolve, reject) => {
      this._server.once('error', reject);
      this._server.listen(this.port, this.host, () => {
        this._server.off('error', reject);
        this.port = this._server.address().port;
        resolve(this);
      });
    });
  }

  close() {
    for (const ws of this._connections) ws.close(1001);
    return new Promise((resolve) => this._server.close(() => resolve()));
  }
}

// ---------------------------------------------------------------- speech-to-speech bridges

function merge(base, extra) {
  for (const [k, v] of Object.entries(extra)) {
    if (v && typeof v === 'object' && !Array.isArray(v) && base[k] && typeof base[k] === 'object') merge(base[k], v);
    else base[k] = v;
  }
  return base;
}

function parse(raw) {
  try {
    const value = JSON.parse(typeof raw === 'string' ? raw : Buffer.from(raw).toString('utf8'));
    return value && typeof value === 'object' ? value : null;
  } catch {
    return null;
  }
}

const MARK_PREFIX = 'katcloud:';
const HANGUP_TOOL = {
  type: 'function',
  name: 'hang_up',
  description:
    'End the phone call. Use it when the caller asks to hang up or the conversation is finished. ' +
    'Say a short goodbye first, in the same turn, then call this.',
  parameters: { type: 'object', properties: {} },
};
const TRANSFER_TOOL = {
  type: 'function',
  name: 'transfer_call',
  description:
    'Hand the call to a human staff member. Use it when the caller asks for a person or you cannot help. ' +
    'Tell the caller you are connecting them first, in the same turn, then call this.',
  parameters: { type: 'object', properties: {} },
};

const withQuery = (url, query) => `${url}${url.includes('?') ? '&' : '?'}${query}`;
const g711ToPcm = (call, data) => (call.codec === 'PCMA' ? alawToPcm16(data) : ulawToPcm16(data));

/** Run both directions until one ends, then close the model socket. */
async function run(modelWs, phoneToModel, modelToPhone, cleanup) {
  const swallow = (e) => {
    if (!(e instanceof WebSocketClosed)) throw e;
  };
  try {
    await Promise.race([phoneToModel().catch(swallow), modelToPhone().catch(swallow)]);
  } finally {
    cleanup?.();
    modelWs.close(1000);
  }
}

/**
 * Call handler: connect the caller to an OpenAI Realtime model. Audio passes straight through as G.711
 * and the model is cut off when the caller starts talking.
 *
 * `hangup` (default true) lets the model end the call with a `hang_up` tool, after its last words have
 * played. `transferTo` lists numbers the model may hand the call to (`transfer_call` tool, inbound only).
 * @param {{ apiKey: string, instructions: string, model?: string, voice?: string, greeting?: string,
 *   session?: object, url?: string, onEvent?: (call: Call, event: any) => any, hangup?: boolean,
 *   transferTo?: Array<string | { number: string, timeoutSec?: number }> }} opts
 */
export function openaiRealtime(opts) {
  const { apiKey, instructions, model = 'gpt-realtime-2.1', voice, greeting, session, onEvent } = opts;
  const { hangup = true, transferTo } = opts;
  const url = opts.url ?? 'wss://api.openai.com/v1/realtime';
  return async (call) => {
    const fmt = call.codec === 'PCMA' ? 'audio/pcma' : 'audio/pcmu';
    const ws = await connectWebSocket(withQuery(url, `model=${encodeURIComponent(model)}`), {
      headers: { Authorization: `Bearer ${apiKey}` },
    });
    const config = {
      type: 'realtime',
      instructions,
      audio: { input: { format: { type: fmt } }, output: { format: { type: fmt } } },
    };
    if (voice) config.audio.output.voice = voice;
    if (session) merge(config, session);
    const ownTools = [];
    if (hangup) ownTools.push(HANGUP_TOOL);
    if (transferTo?.length && call.direction !== 'outbound') ownTools.push(TRANSFER_TOOL);
    if (ownTools.length) config.tools = [...(config.tools ?? []), ...ownTools];
    let pending = null; // tool the model called; carried out once its words have played
    ws.send(JSON.stringify({ type: 'session.update', session: config }));
    if (greeting) {
      ws.send(
        JSON.stringify({
          type: 'response.create',
          response: { instructions: 'Greet the caller by saying exactly: ' + greeting },
        }),
      );
    }
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media' && event.payload) {
            if (!ws.send(JSON.stringify({ type: 'input_audio_buffer.append', audio: event.payload }))) return;
          } else if (event.type === 'mark' && event.name === MARK_PREFIX + 'hang_up') {
            return; // returning ends the handler, which hangs up
          } else if (event.type === 'mark' && event.name === MARK_PREFIX + 'transfer_call') {
            call.transfer(transferTo ?? [], { onFail: 'resume' });
          } else if (event.type === 'transfer.failed') {
            ws.send(
              JSON.stringify({
                type: 'conversation.item.create',
                item: {
                  type: 'message',
                  role: 'user',
                  content: [{ type: 'input_text', text: '(System: the transfer failed, nobody answered. Tell the caller.)' }],
                },
              }),
            );
            ws.send(JSON.stringify({ type: 'response.create' }));
          } else if (event.type === 'stop') return;
        }
      },
      async () => {
        while (true) {
          const event = parse(await ws.recv());
          if (!event) continue;
          if (event.type === 'response.output_audio.delta' || event.type === 'response.audio.delta') {
            if (event.delta) call.sendAudioBase64(event.delta);
          } else if (event.type === 'input_audio_buffer.speech_started') call.clear();
          else if (event.type === 'response.output_item.done') {
            const item = event.item ?? {};
            if (item.type === 'function_call' && (item.name === 'hang_up' || item.name === 'transfer_call')) {
              pending = item.name;
              ws.send(
                JSON.stringify({
                  type: 'conversation.item.create',
                  item: { type: 'function_call_output', call_id: item.call_id, output: 'ok' },
                }),
              );
            }
          } else if (event.type === 'response.done' && pending) {
            call.mark(MARK_PREFIX + pending); // comes back once everything said so far has played
            pending = null;
          }
          await onEvent?.(call, event);
        }
      },
    );
  };
}

/**
 * Call handler: connect the caller to a Google Gemini Live model. Caller audio is sent as 16-bit PCM at
 * 8 kHz; the model's 24 kHz speech is converted back to the call's codec.
 * @param {{ apiKey: string, instructions: string, model?: string, voice?: string, greeting?: string,
 *   setup?: object, url?: string, onEvent?: (call: Call, event: any) => any }} opts
 */
export function geminiLive(opts) {
  const { apiKey, instructions, model = 'gemini-4-live', voice, greeting, setup, onEvent } = opts;
  const url =
    opts.url ??
    'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent';
  return async (call) => {
    const ws = await connectWebSocket(withQuery(url, `key=${encodeURIComponent(apiKey)}`));
    const config = {
      model: model.startsWith('models/') ? model : 'models/' + model,
      generationConfig: { responseModalities: ['AUDIO'] },
      systemInstruction: { parts: [{ text: instructions }] },
    };
    if (voice) config.generationConfig.speechConfig = { voiceConfig: { prebuiltVoiceConfig: { voiceName: voice } } };
    if (setup) merge(config, setup);
    try {
      ws.send(JSON.stringify({ setup: config }));
      while (true) {
        const event = parse(await ws.recv()); // nothing else may be sent before setupComplete
        if (!event) continue;
        await onEvent?.(call, event);
        if ('setupComplete' in event) break;
      }
    } catch (e) {
      ws.close(1000);
      if (e instanceof WebSocketClosed) return;
      throw e;
    }
    if (greeting) {
      ws.send(
        JSON.stringify({
          clientContent: {
            turns: [{ role: 'user', parts: [{ text: 'Greet the caller by saying exactly: ' + greeting }] }],
            turnComplete: true,
          },
        }),
      );
    }
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media' && event.payload) {
            const data = g711ToPcm(call, event.audio).toString('base64');
            if (!ws.send(JSON.stringify({ realtimeInput: { audio: { data, mimeType: 'audio/pcm;rate=8000' } } }))) return;
          } else if (event.type === 'stop') return;
        }
      },
      async () => {
        while (true) {
          const event = parse(await ws.recv());
          if (!event) continue;
          const content = event.serverContent || {};
          if (content.interrupted) call.clear();
          for (const part of content.modelTurn?.parts || []) {
            const data = part.inlineData?.data;
            if (data) call.sendPcm16(Buffer.from(data, 'base64'), 24000);
          }
          await onEvent?.(call, event);
        }
      },
    );
  };
}

const formatRate = (fmt) => Number(String(fmt).split('_')[1]) || 16000;

/**
 * Call handler: connect the caller to an ElevenLabs agent. `apiKey` is needed for private agents.
 * The audio formats are the ones set on the agent: `ulaw_8000` passes straight through, PCM is converted.
 * @param {{ agentId: string, apiKey?: string, instructions?: string, greeting?: string, init?: object,
 *   url?: string, signedUrlEndpoint?: string, onEvent?: (call: Call, event: any) => any }} opts
 */
export function elevenlabsAgent(opts) {
  const { agentId, apiKey, instructions, greeting, init, onEvent } = opts;
  const url = opts.url ?? 'wss://api.elevenlabs.io/v1/convai/conversation';
  const signedUrlEndpoint = opts.signedUrlEndpoint ?? 'https://api.elevenlabs.io/v1/convai/conversation/get-signed-url';
  return async (call) => {
    let target = withQuery(url, `agent_id=${encodeURIComponent(agentId)}`);
    if (apiKey) {
      const res = await fetch(withQuery(signedUrlEndpoint, `agent_id=${encodeURIComponent(agentId)}`), {
        headers: { 'xi-api-key': apiKey },
      });
      if (!res.ok) throw new Error(`ElevenLabs signed url request failed: HTTP ${res.status}`);
      target = (await res.json()).signed_url;
    }
    const ws = await connectWebSocket(target);
    const first = { type: 'conversation_initiation_client_data' };
    const agent = {};
    if (instructions) agent.prompt = { prompt: instructions };
    if (greeting) agent.first_message = greeting;
    if (Object.keys(agent).length) first.conversation_config_override = { agent };
    if (init) merge(first, init);
    const formats = { in: 'pcm_16000', out: 'pcm_16000' };
    let ready = false;
    ws.send(JSON.stringify(first));
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media' && event.payload && ready) {
            let chunk;
            if (formats.in === 'ulaw_8000') {
              chunk = call.codec === 'PCMU' ? event.audio : pcm16ToUlaw(g711ToPcm(call, event.audio));
            } else chunk = resamplePcm16(g711ToPcm(call, event.audio), 8000, formatRate(formats.in));
            if (!ws.send(JSON.stringify({ user_audio_chunk: chunk.toString('base64') }))) return;
          } else if (event.type === 'stop') return;
        }
      },
      async () => {
        while (true) {
          const event = parse(await ws.recv());
          if (!event) continue;
          if (event.type === 'conversation_initiation_metadata') {
            const meta = event.conversation_initiation_metadata_event || {};
            formats.in = meta.user_input_audio_format || formats.in;
            formats.out = meta.agent_output_audio_format || formats.out;
            ready = true;
          } else if (event.type === 'audio') {
            const payload = event.audio_event?.audio_base_64;
            if (payload) {
              if (formats.out === 'ulaw_8000') {
                if (call.codec === 'PCMU') call.sendAudioBase64(payload);
                else call.sendPcm16(ulawToPcm16(Buffer.from(payload, 'base64')));
              } else call.sendPcm16(Buffer.from(payload, 'base64'), formatRate(formats.out));
            }
          } else if (event.type === 'interruption') call.clear();
          else if (event.type === 'ping') ws.send(JSON.stringify({ type: 'pong', event_id: event.ping_event?.event_id }));
          await onEvent?.(call, event);
        }
      },
    );
  };
}

/**
 * Call handler: connect the caller to a Deepgram Voice Agent. Phone audio passes straight through.
 * `listen`, `think` and `speak` are the provider objects of the Settings message.
 * @param {{ apiKey: string, instructions: string, greeting?: string, listen?: object, think?: object,
 *   speak?: object, settings?: object, url?: string, keepAliveMs?: number,
 *   onEvent?: (call: Call, event: any) => any }} opts
 */
export function deepgramAgent(opts) {
  const { apiKey, instructions, greeting, listen, think, speak, settings, onEvent } = opts;
  const url = opts.url ?? 'wss://agent.deepgram.com/v1/agent/converse';
  const keepAliveMs = opts.keepAliveMs ?? 5000;
  return async (call) => {
    const encoding = call.codec === 'PCMA' ? 'alaw' : 'mulaw';
    const ws = await connectWebSocket(url, { headers: { Authorization: `Token ${apiKey}` } });
    const config = {
      type: 'Settings',
      audio: {
        input: { encoding, sample_rate: 8000 },
        output: { encoding, sample_rate: 8000, container: 'none' },
      },
      agent: {
        listen: { provider: listen ?? { type: 'deepgram', model: 'nova-3' } },
        think: { provider: think ?? { type: 'open_ai', model: 'gpt-4o-mini' }, prompt: instructions },
        speak: { provider: speak ?? { type: 'deepgram', model: 'aura-2-thalia-en' } },
      },
    };
    if (greeting) config.agent.greeting = greeting;
    if (settings) merge(config, settings);
    let ready = false;
    ws.send(JSON.stringify(config));
    const timer = setInterval(() => ws.send(JSON.stringify({ type: 'KeepAlive' })), keepAliveMs);
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media' && event.payload && ready) {
            if (!ws.send(event.audio)) return;
          } else if (event.type === 'stop') return;
        }
      },
      async () => {
        while (true) {
          const raw = await ws.recv();
          if (typeof raw !== 'string') {
            call.sendAudio(raw);
            continue;
          }
          const event = parse(raw);
          if (!event) continue;
          if (event.type === 'SettingsApplied') ready = true;
          else if (event.type === 'UserStartedSpeaking') call.clear();
          await onEvent?.(call, event);
        }
      },
      () => clearInterval(timer),
    );
  };
}
