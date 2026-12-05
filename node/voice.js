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

import { CallTrace, traceOf } from './voice-trace.js';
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

/**
 * One message from KAT Cloud: media, dtmf, mark, transfer.ringing/answered/bridged/failed or stop. For `media`,
 * `track` says whose audio it is: 'inbound' (the caller) or 'agent' (the staff member, while you brief them
 * during a warm transfer).
 */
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
  /** 'inbound' (caller) or 'agent' (staff during a warm transfer) for `media`; null otherwise. */
  get track() {
    return this.type === 'media' ? this.data?.media?.track || 'inbound' : null;
  }
}

/** A warm transfer's bridge timeout: a whole number of seconds from 1 to 120. Throws otherwise. */
export function _checkBridgeTimeout(seconds) {
  if (typeof seconds !== 'number' || !Number.isInteger(seconds) || seconds < 1 || seconds > 120) {
    throw new RangeError(`bridgeTimeoutSec must be a whole number of seconds from 1 to 120, not ${JSON.stringify(seconds)}`);
  }
  return seconds;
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
    // True while a warm transfer is in its briefing phase: from `transfer.answered` (mode warm) until the call
    // is bridged (`transfer.bridged` / `stop`) or comes back (`transfer.failed`). Audio you send then reaches
    // only the staff member.
    this.briefing = false;
    // How the last transfer went: null, 'answered' (direct), 'briefing' (warm, staff answered),
    // 'bridged:request' / 'bridged:timeout' (warm, caller connected) or 'failed:<reason>'.
    this.transferResult = null;
  }

  /** True for the console's connection test (no real caller). */
  get isTest() {
    return Boolean(this.customParameters.isTest);
  }

  _push(event) {
    if (event !== END && (event.type.startsWith('transfer.') || event.type === 'stop')) this._transferEvent(event);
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

  _transferEvent(event) {
    const info = event.data?.transfer ?? {};
    if (event.type === 'transfer.answered') {
      this.briefing = info.mode === 'warm';
      this.transferResult = this.briefing ? 'briefing' : 'answered';
    } else if (event.type === 'transfer.bridged') {
      this.briefing = false;
      this.transferResult = `bridged:${info.reason || 'request'}`;
      traceOf(this).event('transfer bridged', { reason: info.reason });
    } else if (event.type === 'transfer.failed') {
      this.briefing = false;
      this.transferResult = `failed:${info.reason || 'UNKNOWN'}`;
    } else if (event.type === 'stop') this.briefing = false;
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

  /**
   * Just the caller's audio chunks (raw G.711, 160 bytes per 20 ms). The staff member's audio during a warm
   * transfer (`track === 'agent'`) is left out; iterate the call itself to receive it.
   */
  async *audio() {
    for await (const event of this) if (event.type === 'media' && event.track !== 'agent') yield event.audio;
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
   *
   * `warm: true`: a warm transfer. When the staff member answers, `transfer.answered` arrives
   * (`mode: 'warm'`) and the caller hears hold music; from then on the audio you send reaches only the staff
   * member, and theirs arrives as `media` with `track === 'agent'`. Brief them, then `bridgeTransfer()` to
   * connect the caller, or `cancelTransfer()` to hang up on the staff member and carry on with the caller.
   * `bridgeTimeoutSec` (1-120, 30 when left out): KAT connects them by itself when you have not bridged by then.
   * Once they are connected a `transfer.bridged` event arrives (`reason`: 'request' or 'timeout'), then `stop`.
   * `transferResult` follows the outcome.
   */
  transfer(targets, { onFail = 'hangup', warm = false, bridgeTimeoutSec } = {}) {
    const list = (Array.isArray(targets) ? targets : [targets]).map((t) =>
      typeof t === 'object' ? t : { number: String(t) },
    );
    this.transferResult = null;
    const body = { targets: list, onFail };
    if (warm) {
      body.mode = 'warm';
      if (bridgeTimeoutSec !== undefined && bridgeTimeoutSec !== null) body.bridgeTimeoutSec = _checkBridgeTimeout(bridgeTimeoutSec);
    }
    return this._send({ event: 'transfer', transfer: body });
  }
  /**
   * Warm transfer: connect the caller to the staff member you have briefed. Send it after
   * `transfer.answered`; earlier it is ignored. KAT answers with `transfer.bridged` and the stream then ends
   * (`stop`), as with a direct transfer.
   */
  bridgeTransfer() {
    return this._send({ event: 'transfer.bridge' });
  }
  /**
   * Warm transfer: hang up on the staff member; the caller comes back to this stream. A `transfer.failed`
   * event follows (`reason: 'CANCELLED'`, `resumed: true`).
   */
  cancelTransfer() {
    return this._send({ event: 'transfer.cancel' });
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
   *   toleranceSeconds?: number, tls?: object, onError?: (error: any) => void,
   *   logger?: { debug?: Function, info?: Function, warn?: Function } | null }} [opts]
   */
  constructor(handler, opts = {}) {
    this.handler = handler;
    this.host = opts.host ?? '0.0.0.0';
    this.port = opts.port ?? 8080;
    this.path = opts.path ?? null;
    this.secret = opts.secret ?? null;
    this.toleranceSeconds = opts.toleranceSeconds ?? 300;
    this.onError = opts.onError ?? null;
    this.logger = opts.logger; // undefined: KATCLOUD_DEBUG decides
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
          const trace = (current._trace = new CallTrace(current, this.logger));
          trace.start();
          running = (async () => {
            let failure = null;
            try {
              await trace.active(() => this.handler(current));
            } catch (e) {
              failure = e;
              this._report(e);
            } finally {
              trace.finish(failure);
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
  name: 'hang_up',
  description:
    'End the phone call. Use it when the caller asks to hang up or the conversation is finished. ' +
    'Say a short goodbye first, in the same turn, then call this.',
  parameters: { type: 'object', properties: {} },
};
const TRANSFER_TOOL = {
  name: 'transfer_call',
  description:
    'Hand the call to a human staff member. Use it when the caller asks for a person or you cannot help. ' +
    'Tell the caller you are connecting them first, in the same turn, then call this.',
  parameters: { type: 'object', properties: {} },
};
const spoken = (name, description, what) => ({
  name,
  description,
  parameters: { type: 'object', properties: { message: { type: 'string', description: what } }, required: ['message'] },
});
// For text models: they rarely put words and a tool call in one reply, so the last words travel inside the
// tool call and the SDK speaks them when the model did not.
const ACTION_SPECS = {
  hang_up: spoken(
    'hang_up',
    'End the phone call. Use it when the caller asks to hang up or the conversation is finished. ' +
      'The call stays open until you call this.',
    'A short goodbye, spoken to the caller before the call ends.',
  ),
  transfer_call: spoken(
    'transfer_call',
    'Hand the call to a human staff member. Use it when the caller asks for a person or you cannot help.',
    'What to tell the caller before connecting them, for example that you are putting them through.',
  ),
};

// transfer_call for a warm transfer: the model also writes what the staff member hears before the caller is put through.
const WARM_TRANSFER_SPEC = {
  name: 'transfer_call',
  description: ACTION_SPECS.transfer_call.description,
  parameters: {
    type: 'object',
    properties: {
      message: ACTION_SPECS.transfer_call.parameters.properties.message,
      summary: {
        type: 'string',
        description:
          'A short briefing for the staff member, spoken only to them before the caller is connected: ' +
          "who is calling and what they need, in one or two sentences, in the caller's language.",
      },
    },
    required: ['message', 'summary'],
  },
};

// transfer_call for a warm transfer on a speech-to-speech model: it says its words to the caller itself, so only the summary.
const WARM_TRANSFER_TOOL = {
  name: 'transfer_call',
  description: TRANSFER_TOOL.description,
  parameters: { type: 'object', properties: { summary: WARM_TRANSFER_SPEC.parameters.properties.summary }, required: ['summary'] },
};

/** What a speech-to-speech model is told when the staff member of a warm transfer answers. */
const briefingNote = (summary) =>
  '(System: a staff member has answered the transfer. Only they can hear you now; the caller is on hold. ' +
  `Say exactly this to them, word for word, and nothing else: ${summary})`;

/** The `message` argument of a hang_up / transfer_call call ('' when there is none). */
function lastWords(args, key = 'message') {
  try {
    if (typeof args === 'string') args = args.trim() ? JSON.parse(args) : {};
    return String(args?.[key] || '').trim();
  } catch {
    return '';
  }
}

const DTMF_TOOL = {
  name: 'send_dtmf',
  description:
    'Press keys on the phone keypad, for example to choose an option in an automated phone menu ' +
    'or to enter a number it asks for. Keys are 0-9, * and #; a comma waits half a second. ' +
    'After pressing, stay silent and listen to what the menu says next.',
  parameters: {
    type: 'object',
    properties: { digits: { type: 'string', description: 'The keys to press in order, for example "1" or "1234#".' } },
    required: ['digits'],
  },
};
const DTMF_MAX = 20;
const TRANSFER_FAILED = '(System: the transfer failed, nobody answered. Tell the caller.)';
const WARM_AGENT_HANGUP = '(System: the staff member hung up before the caller was connected. Tell the caller.)';
const WARM_TRANSFER_FAILED = '(System: the transfer failed, the caller was not connected. Tell the caller.)';

/** What the model is told after a `transfer.failed` event. */
function transferFailedNote(event) {
  const info = event?.data?.transfer ?? {};
  if (info.mode !== 'warm') return TRANSFER_FAILED;
  return info.reason === 'AGENT_HANGUP' ? WARM_AGENT_HANGUP : WARM_TRANSFER_FAILED;
}

/** What the model is told when the caller presses a key. */
const keyPressed = (digit) => `(The caller pressed ${digit} on the keypad.)`;

/** The keys to press, without spaces. Throws for anything but 0-9, *, # and commas. */
export function _checkDigits(digits) {
  const text = String(digits ?? '').replace(/\s+/g, '');
  if (!text.replace(/,/g, '')) throw new Error('no keys to press');
  if (text.length > DTMF_MAX) throw new Error(`at most ${DTMF_MAX} keys at a time`);
  const bad = [...new Set(text.replace(/[0-9*#,]/g, ''))].sort().join('');
  if (bad) throw new Error(`only 0-9, * and # can be pressed, not ${bad}`);
  return text;
}

/**
 * The tools of one call: runs your handlers and carries out hang-up / transfer once the model's words
 * have played. A tool is `{ name, description?, parameters?, handler(args, call) }`.
 */
class Toolbox {
  constructor(call, { tools, hangup = true, transferTo, dtmf = false, _warm = false, bridgeTimeoutSec } = {}, quietMs = 8000) {
    this.call = call;
    this.trace = traceOf(call);
    this.transferTo = transferTo ?? [];
    this.quietMs = quietMs;
    this.tools = new Map();
    for (const t of tools ?? []) {
      if (!t?.name || typeof t.handler !== 'function') throw new TypeError("a tool needs 'name' and a 'handler' function");
      this.tools.set(t.name, t);
    }
    this.actions = [];
    if (hangup) this.actions.push('hang_up');
    if (this.transferTo.length && call.direction !== 'outbound') this.actions.push('transfer_call');
    this.dtmf = Boolean(dtmf) && !this.tools.has('send_dtmf');
    this.dtmfPauseMs = 500;
    this.pending = null;
    this.lastAudio = Date.now();
    this.timer = null;
    // warm transfer: the model's briefing for the staff member, spoken before bridging
    this.warm = Boolean(_warm);
    this.bridgeTimeoutSec = bridgeTimeoutSec;
    this.summary = '';
    this._briefing = false; // a briefing was started and the staff member may still be hearing it
  }

  /** `{ name, description, parameters }` for every tool, your own first. */
  get specs() {
    const own = [...this.tools.values()].map((t) => ({
      name: t.name,
      description: t.description ?? '',
      parameters: t.parameters ?? { type: 'object', properties: {} },
    }));
    const builtinSpec = (a) => (a === 'hang_up' ? HANGUP_TOOL : this.warm ? WARM_TRANSFER_TOOL : TRANSFER_TOOL);
    const builtin = this.actions.filter((a) => !this.tools.has(a)).map((a) => ({ ...builtinSpec(a) }));
    return [...own, ...builtin, ...(this.dtmf ? [{ ...DTMF_TOOL }] : [])];
  }

  /** Like `specs`, but the built-in hang_up / transfer_call take the last words as `message`. */
  get spokenSpecs() {
    const spoken = (name) => ({ ...(this.warm && name === 'transfer_call' ? WARM_TRANSFER_SPEC : ACTION_SPECS[name]) });
    return this.specs.map((s) => (this.isAction(s.name) ? spoken(s.name) : s));
  }

  knows(name) {
    return this.tools.has(name) || this.actions.includes(name) || (this.dtmf && name === 'send_dtmf');
  }

  /** Should the model speak about this result? Not after pressing keys: the phone menu talks next. */
  wantsReply(name, output) {
    return !(this.dtmf && name === 'send_dtmf' && !String(output).startsWith('error:'));
  }

  async _press(args) {
    let digits;
    try {
      if (typeof args === 'string') args = args.trim() ? JSON.parse(args) : {};
      digits = _checkDigits(args?.digits);
    } catch (e) {
      this.trace.event('send_dtmf refused', { error: e?.message ?? String(e) }, 'warn');
      return `error: ${e?.message || e}`;
    }
    const groups = digits.split(',');
    for (let i = 0; i < groups.length; i++) {
      if (i) await new Promise((resolve) => setTimeout(resolve, this.dtmfPauseMs));
      if (groups[i] && !this.call.sendDtmf(groups[i])) return 'error: the call has ended';
    }
    this.trace.event('send_dtmf', { keys: digits.replace(/,/g, '').length }); // not the keys: they may be a PIN
    return 'pressed ' + digits;
  }

  isAction(name) {
    return this.actions.includes(name) && !this.tools.has(name);
  }

  /** Run one tool and return its result as text. Errors come back as text too, for the model to read. */
  async run(name, args) {
    if (this.isAction(name)) {
      this.pending = name;
      if (name === 'transfer_call') this.summary = this.warm ? lastWords(args, 'summary') : '';
      this.trace.event(`${name} requested`);
      this.timer ??= setInterval(() => {
        // fallback for models that do not report the end of a turn
        if (this.pending && Date.now() - this.lastAudio >= this.quietMs) this.turnDone();
      }, 200);
      this.lastAudio = Date.now();
      return 'ok';
    }
    if (this.dtmf && name === 'send_dtmf') return this._press(args);
    const tool = this.tools.get(name);
    if (!tool) {
      this.trace.event('unknown tool', { tool: name }, 'warn');
      return `error: unknown tool ${name}`;
    }
    const started = Date.now();
    return this.trace.inSpan('katcloud.tool', { tool: name }, async (span) => {
      try {
        if (typeof args === 'string') args = args.trim() ? JSON.parse(args) : {};
        const result = await tool.handler(args ?? {}, this.call);
        this.trace.event('tool', { tool: name, ms: Date.now() - started });
        if (result === undefined || result === null) return 'ok';
        return typeof result === 'string' ? result : JSON.stringify(result);
      } catch (e) {
        span.error(e);
        this.trace.event('tool failed', { tool: name, ms: Date.now() - started, error: e?.message ?? String(e) }, 'warn');
        return `error: ${e?.message || e}`;
      }
    });
  }

  heardAudio() {
    this.lastAudio = Date.now();
  }

  /** The model finished speaking: ask KAT to tell us when everything said so far has played. */
  turnDone() {
    if (!this.pending) return;
    const action = this.pending;
    this.pending = null;
    this.call.mark(MARK_PREFIX + action);
  }

  /**
   * Handle a non-audio event from the phone. Returns 'end', 'transfer_failed', 'dtmf', 'briefing' (a warm
   * transfer was answered: speak `summary`, then `briefed()`) or null.
   */
  phoneEvent(event) {
    if (event.type === 'stop') return 'end';
    if (event.type === 'dtmf' && event.digit) {
      this.trace.debug('key pressed');
      return 'dtmf';
    }
    if (event.type === 'mark' && event.name === MARK_PREFIX + 'hang_up') {
      this.trace.event('hanging up');
      return 'end'; // the handler returns = hang up
    }
    if (event.type === 'mark' && event.name === MARK_PREFIX + 'transfer_call') {
      const warm = this.warm && Boolean(this.summary); // nothing to tell the staff member: a direct transfer
      this.trace.event('transferring', { numbers: this.transferTo.length, warm });
      if (warm) this.call.transfer(this.transferTo, { onFail: 'resume', warm: true, bridgeTimeoutSec: this.bridgeTimeoutSec });
      else this.call.transfer(this.transferTo, { onFail: 'resume' });
    } else if (event.type === 'transfer.answered' && this.warm && event.data?.transfer?.mode === 'warm') {
      this.trace.event('briefing the staff member');
      this._briefing = true;
      return 'briefing';
    } else if (event.type === 'mark' && event.name === MARK_PREFIX + 'bridge') {
      if (this.call.briefing) {
        // not after the staff member hung up in the meantime
        this.trace.event('bridging');
        this.call.bridgeTransfer();
      }
    } else if (event.type === 'transfer.failed') {
      this.trace.event('transfer failed', {}, 'warn');
      if (this._briefing) {
        // the caller is back: drop what has not played of the briefing
        this._briefing = false;
        this.call.clear();
      }
      return 'transfer_failed';
    }
    return null;
  }

  /** The briefing has been sent: connect the caller once it has played. */
  briefed() {
    this.call.mark(MARK_PREFIX + 'bridge');
  }

  /**
   * For models that do not report the end of a turn: once the briefing has been spoken (audio arrived after
   * `since`, then none for `quietMs`), connect the caller. Without any audio for `waitMs` it connects anyway.
   */
  async briefedWhenQuiet(since, waitMs = 10000) {
    while (this.call.briefing) {
      const now = Date.now();
      if (this.lastAudio > since) {
        if (now - this.lastAudio >= this.quietMs) break;
      } else if (now - since >= waitMs) {
        this.trace.event('briefing not spoken', {}, 'warn');
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    if (this.call.briefing) this.briefed(); // not after the staff member hung up in the meantime
  }

  close() {
    clearInterval(this.timer);
    this.timer = null;
  }
}

const withQuery = (url, query) => `${url}${url.includes('?') ? '&' : '?'}${query}`;
const g711ToPcm = (call, data) => (call.codec === 'PCMA' ? alawToPcm16(data) : ulawToPcm16(data));
const detach = (promise) => void promise.catch(() => {}); // a slow tool must not hold up the audio
// Caller audio to pass to the model: not the staff member's words, and nothing while they are being briefed.
const forModel = (call, event) => Boolean(event.payload) && event.track !== 'agent' && !call.briefing;
const checkWarm = (opts) => {
  if (opts.warmTransfer && opts.bridgeTimeoutSec !== undefined && opts.bridgeTimeoutSec !== null) _checkBridgeTimeout(opts.bridgeTimeoutSec);
};
const warmToolbox = (call, opts, quietMs) => new Toolbox(call, { ...opts, _warm: Boolean(opts.warmTransfer) }, quietMs);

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
 * `tools`: your own functions the model may call, `{ name, description, parameters, handler(args, call) }`;
 * the handler's return value is given back to the model.
 * `hangup` (default true) lets the model end the call with a `hang_up` tool, after its last words have
 * played. `transferTo` lists numbers the model may hand the call to (`transfer_call` tool, inbound only).
 * `dtmf: true` lets the model press keypad keys with a `send_dtmf` tool, for example to get through a phone
 * menu on an outbound call (off by default). Keys the caller presses are always passed to the model as a
 * short user message, for example `(The caller pressed 1 on the keypad.)`.
 * `warmTransfer: true` makes `transfer_call` a warm transfer, as in `pipeline`: the model also writes a short
 * `summary`; when the staff member answers, the model is asked to say it to them alone (the caller hears hold
 * music) and the caller is connected once it has played. If the staff member hangs up first, the caller comes
 * back to the model. `bridgeTimeoutSec` (1-120, KAT's default 30) connects them anyway when the briefing takes
 * longer.
 * @param {{ apiKey: string, instructions: string, model?: string, voice?: string, greeting?: string,
 *   session?: object, url?: string, onEvent?: (call: Call, event: any) => any, hangup?: boolean,
 *   transferTo?: Array<string | { number: string, timeoutSec?: number }>, tools?: object[], dtmf?: boolean,
 *   warmTransfer?: boolean, bridgeTimeoutSec?: number }} opts
 */
export function openaiRealtime(opts) {
  const { apiKey, instructions, model = 'gpt-realtime-2.1', voice, greeting, session, onEvent } = opts;
  const url = opts.url ?? 'wss://api.openai.com/v1/realtime';
  checkWarm(opts);
  return async (call) => {
    const fmt = call.codec === 'PCMA' ? 'audio/pcma' : 'audio/pcmu';
    const toolbox = warmToolbox(call, opts);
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
    const specs = toolbox.specs;
    if (specs.length) config.tools = [...(config.tools ?? []), ...specs.map((s) => ({ type: 'function', ...s }))];
    let active = false; // a response is in progress, so a new one may not be requested yet
    let waiting = []; // tool results that still need the model to speak
    const send = (message) => ws.send(JSON.stringify(message));
    const say = (text) => {
      send({ type: 'conversation.item.create', item: { type: 'message', role: 'user', content: [{ type: 'input_text', text }] } });
      send({ type: 'response.create' });
    };
    const answer = async (item, followUp) => {
      const output = await toolbox.run(item.name, item.arguments);
      send({ type: 'conversation.item.create', item: { type: 'function_call_output', call_id: item.call_id, output } });
      if (!followUp || !toolbox.wantsReply(item.name, output)) return;
      if (active) await new Promise((resolve) => waiting.push(resolve));
      send({ type: 'response.create' });
    };
    let replyQueued = false; // one answer for keys pressed in a row
    const key = async (digit) => {
      send({ type: 'conversation.item.create', item: { type: 'message', role: 'user', content: [{ type: 'input_text', text: keyPressed(digit) }] } });
      if (replyQueued) return;
      replyQueued = true;
      if (active) {
        send({ type: 'response.cancel' }); // a key press cuts the model off, like speech does
        call.clear();
        await new Promise((resolve) => waiting.push(resolve));
      }
      replyQueued = false;
      send({ type: 'response.create' });
    };
    const whenIdle = () => (active ? new Promise((resolve) => waiting.push(resolve)) : Promise.resolve());
    let briefAsked = false; // the briefing response was requested and has not ended yet
    const briefStaff = async () => {
      // Warm transfer answered: only the staff member hears the model now. Bridge once its words have played.
      await whenIdle();
      if (!call.briefing) return;
      briefAsked = true;
      send({ type: 'response.create', response: { instructions: briefingNote(toolbox.summary), tool_choice: 'none' } });
    };
    send({ type: 'session.update', session: config });
    if (greeting) send({ type: 'response.create', response: { instructions: 'Greet the caller by saying exactly: ' + greeting } });
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media') {
            // the staff member's words are not for the model; the caller is on hold while briefing
            if (forModel(call, event) && !send({ type: 'input_audio_buffer.append', audio: event.payload })) return;
            continue;
          }
          const result = toolbox.phoneEvent(event);
          if (result === 'end') return;
          if (result === 'briefing') detach(briefStaff());
          else if (result === 'transfer_failed') {
            if (briefAsked) {
              // the staff member left during the briefing: stop it
              briefAsked = false;
              if (active) send({ type: 'response.cancel' });
            }
            const note = transferFailedNote(event);
            detach(whenIdle().then(() => say(note)));
          } else if (result === 'dtmf' && !call.briefing) detach(key(event.digit));
        }
      },
      async () => {
        while (true) {
          const event = parse(await ws.recv());
          if (!event) continue;
          if (event.type === 'response.output_audio.delta' || event.type === 'response.audio.delta') {
            if (event.delta) {
              toolbox.heardAudio();
              call.sendAudioBase64(event.delta);
            }
          } else if (event.type === 'input_audio_buffer.speech_started') call.clear();
          else if (event.type === 'response.created') active = true;
          else if (event.type === 'response.output_item.done') {
            const item = event.item ?? {};
            if (item.type === 'function_call' && toolbox.knows(item.name)) {
              if (toolbox.isAction(item.name)) await answer(item, false);
              else detach(answer(item, true));
            }
          } else if (event.type === 'response.done') {
            active = false;
            for (const resolve of waiting.splice(0)) resolve();
            toolbox.turnDone(); // the mark comes back once everything said so far has played
            if (briefAsked) {
              briefAsked = false;
              toolbox.briefed();
            }
          }
          await onEvent?.(call, event);
        }
      },
      () => toolbox.close(),
    );
  };
}

/**
 * Call handler: connect the caller to a Google Gemini Live model. Caller audio is sent as 16-bit PCM at
 * 8 kHz; the model's 24 kHz speech is converted back to the call's codec.
 * `tools`, `hangup`, `transferTo` and `dtmf` work as in `openaiRealtime`. Keys the caller presses reach
 * the model as text. `warmTransfer` and `bridgeTimeoutSec` work as in `openaiRealtime`: the model is asked to
 * say its summary to the staff member alone (Gemini cannot be given words to speak verbatim), and the caller is
 * connected once that turn has played.
 * @param {{ apiKey: string, instructions: string, model?: string, voice?: string, greeting?: string,
 *   setup?: object, url?: string, onEvent?: (call: Call, event: any) => any, hangup?: boolean,
 *   transferTo?: Array<string | { number: string, timeoutSec?: number }>, tools?: object[], dtmf?: boolean,
 *   warmTransfer?: boolean, bridgeTimeoutSec?: number }} opts
 */
export function geminiLive(opts) {
  const { apiKey, instructions, model = 'gemini-4-live', voice, greeting, setup, onEvent } = opts;
  const url =
    opts.url ??
    'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent';
  checkWarm(opts);
  return async (call) => {
    const toolbox = warmToolbox(call, opts);
    let briefAsked = false; // the briefing turn was asked for and has not ended yet
    const ws = await connectWebSocket(withQuery(url, `key=${encodeURIComponent(apiKey)}`));
    const config = {
      model: model.startsWith('models/') ? model : 'models/' + model,
      generationConfig: { responseModalities: ['AUDIO'] },
      systemInstruction: { parts: [{ text: instructions }] },
    };
    if (voice) config.generationConfig.speechConfig = { voiceConfig: { prebuiltVoiceConfig: { voiceName: voice } } };
    if (setup) merge(config, setup);
    const specs = toolbox.specs;
    if (specs.length) {
      // no empty schema for tools without arguments
      const functionDeclarations = specs.map((s) =>
        Object.keys(s.parameters.properties ?? {}).length ? s : { name: s.name, description: s.description },
      );
      config.tools = [...(config.tools ?? []), { functionDeclarations }];
    }
    const say = (text) =>
      ws.send(JSON.stringify({ clientContent: { turns: [{ role: 'user', parts: [{ text }] }], turnComplete: true } }));
    const answer = async (fc) => {
      const result = await toolbox.run(fc.name, fc.args);
      ws.send(JSON.stringify({ toolResponse: { functionResponses: [{ id: fc.id, name: fc.name, response: { result } }] } }));
    };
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
    if (greeting) say('Greet the caller by saying exactly: ' + greeting);
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media') {
            if (!forModel(call, event)) continue;
            const data = g711ToPcm(call, event.audio).toString('base64');
            if (!ws.send(JSON.stringify({ realtimeInput: { audio: { data, mimeType: 'audio/pcm;rate=8000' } } }))) return;
            continue;
          }
          const result = toolbox.phoneEvent(event);
          if (result === 'end') return;
          if (result === 'briefing') {
            // Only the staff member hears the model now. Bridge once this turn has played.
            briefAsked = true;
            say(briefingNote(toolbox.summary));
          } else if (result === 'transfer_failed') {
            briefAsked = false;
            say(transferFailedNote(event));
          } else if (result === 'dtmf' && !call.briefing) say(keyPressed(event.digit));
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
            if (data) {
              toolbox.heardAudio();
              call.sendPcm16(Buffer.from(data, 'base64'), 24000);
            }
          }
          for (const fc of event.toolCall?.functionCalls || []) {
            if (!toolbox.knows(fc.name)) continue;
            if (toolbox.isAction(fc.name)) await answer(fc);
            else detach(answer(fc));
          }
          if (content.turnComplete) {
            toolbox.turnDone();
            if (briefAsked) {
              briefAsked = false;
              toolbox.briefed();
            }
          }
          await onEvent?.(call, event);
        }
      },
      () => toolbox.close(),
    );
  };
}

const formatRate = (fmt) => Number(String(fmt).split('_')[1]) || 16000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Call handler: connect the caller to an ElevenLabs agent. `apiKey` is needed for private agents.
 * The audio formats are the ones set on the agent: `ulaw_8000` passes straight through, PCM is converted.
 *
 * `tools`: handlers for the agent's client tools. The tools themselves are defined on the agent in
 * ElevenLabs; here a handler with the same name runs them (`hang_up` / `transfer_call` included, when the
 * agent has client tools with those names). When the agent ends the conversation itself, the call is hung
 * up after its last words have played. `dtmf: true` runs a client tool named `send_dtmf` (argument `digits`)
 * that presses keypad keys; add that client tool to the agent. Keys the caller presses are sent to the agent
 * as a user message.
 *
 * `warmTransfer: true`: a warm transfer, as in `openaiRealtime`. Give the agent's `transfer_call` client tool a
 * `summary` parameter (a short briefing for the staff member). When the staff member answers, the agent is
 * asked by a user message to say the summary to them alone; once its speech has stopped for 1.5 s, the caller
 * is connected.
 * @param {{ agentId: string, apiKey?: string, instructions?: string, greeting?: string, init?: object,
 *   url?: string, signedUrlEndpoint?: string, onEvent?: (call: Call, event: any) => any, hangup?: boolean,
 *   transferTo?: Array<string | { number: string, timeoutSec?: number }>, tools?: object[], dtmf?: boolean,
 *   warmTransfer?: boolean, bridgeTimeoutSec?: number }} opts
 */
export function elevenlabsAgent(opts) {
  const { agentId, apiKey, instructions, greeting, init, onEvent } = opts;
  const url = opts.url ?? 'wss://api.elevenlabs.io/v1/convai/conversation';
  const signedUrlEndpoint = opts.signedUrlEndpoint ?? 'https://api.elevenlabs.io/v1/convai/conversation/get-signed-url';
  checkWarm(opts);
  return async (call) => {
    const toolbox = warmToolbox(call, opts, 1500);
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
    let agentLeft = false; // the agent closed its side; we only wait for its last words to play
    const answer = async (tc) => {
      const result = await toolbox.run(tc.tool_name, tc.parameters);
      ws.send(
        JSON.stringify({ type: 'client_tool_result', tool_call_id: tc.tool_call_id, result, is_error: result.startsWith('error:') }),
      );
    };
    ws.send(JSON.stringify(first));
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media') {
            if (!forModel(call, event) || !ready || agentLeft) continue;
            let chunk;
            if (formats.in === 'ulaw_8000') {
              chunk = call.codec === 'PCMU' ? event.audio : pcm16ToUlaw(g711ToPcm(call, event.audio));
            } else chunk = resamplePcm16(g711ToPcm(call, event.audio), 8000, formatRate(formats.in));
            ws.send(JSON.stringify({ user_audio_chunk: chunk.toString('base64') }));
            continue;
          }
          const result = toolbox.phoneEvent(event);
          if (result === 'end') return;
          if (result === 'briefing') {
            // Only the staff member hears the agent now. It reports no end of turn: bridge once it is quiet.
            const since = Date.now();
            ws.send(JSON.stringify({ type: 'user_message', text: briefingNote(toolbox.summary) }));
            detach(toolbox.briefedWhenQuiet(since));
          } else if (result === 'transfer_failed') {
            ws.send(JSON.stringify({ type: 'user_message', text: transferFailedNote(event) }));
          } else if (result === 'dtmf' && ready && !agentLeft && !call.briefing) {
            ws.send(JSON.stringify({ type: 'user_message', text: keyPressed(event.digit) }));
          }
        }
      },
      async () => {
        while (true) {
          let event;
          try {
            event = parse(await ws.recv());
          } catch (e) {
            if (!(e instanceof WebSocketClosed) || !ready || call.ended) throw e;
            // The agent ended the conversation: hang up once its last words have played.
            if (!toolbox.actions.includes('hang_up')) toolbox.actions.push('hang_up');
            agentLeft = true;
            toolbox.pending = 'hang_up';
            toolbox.turnDone();
            await sleep(15000);
            throw e;
          }
          if (!event) continue;
          if (event.type === 'conversation_initiation_metadata') {
            const meta = event.conversation_initiation_metadata_event || {};
            formats.in = meta.user_input_audio_format || formats.in;
            formats.out = meta.agent_output_audio_format || formats.out;
            ready = true;
          } else if (event.type === 'audio') {
            const payload = event.audio_event?.audio_base_64;
            if (payload) {
              toolbox.heardAudio();
              if (formats.out === 'ulaw_8000') {
                if (call.codec === 'PCMU') call.sendAudioBase64(payload);
                else call.sendPcm16(ulawToPcm16(Buffer.from(payload, 'base64')));
              } else call.sendPcm16(Buffer.from(payload, 'base64'), formatRate(formats.out));
            }
          } else if (event.type === 'interruption') call.clear();
          else if (event.type === 'ping') ws.send(JSON.stringify({ type: 'pong', event_id: event.ping_event?.event_id }));
          else if (event.type === 'client_tool_call') {
            const tc = event.client_tool_call || {};
            if (toolbox.knows(tc.tool_name)) {
              if (toolbox.isAction(tc.tool_name)) await answer(tc);
              else detach(answer(tc));
            }
          }
          await onEvent?.(call, event);
        }
      },
      () => toolbox.close(),
    );
  };
}

/**
 * Call handler: connect the caller to a Deepgram Voice Agent. Phone audio passes straight through.
 * `listen`, `think` and `speak` are the provider objects of the Settings message.
 * `tools`, `hangup`, `transferTo` and `dtmf` work as in `openaiRealtime`. Keys the caller presses reach
 * the agent as text. `warmTransfer` and `bridgeTimeoutSec` work as in `openaiRealtime`: the agent speaks the
 * summary word for word (`InjectAgentMessage`) to the staff member alone, and the caller is connected once it
 * has played.
 * @param {{ apiKey: string, instructions: string, greeting?: string, listen?: object, think?: object,
 *   speak?: object, settings?: object, url?: string, keepAliveMs?: number,
 *   onEvent?: (call: Call, event: any) => any, hangup?: boolean,
 *   transferTo?: Array<string | { number: string, timeoutSec?: number }>, tools?: object[], dtmf?: boolean,
 *   warmTransfer?: boolean, bridgeTimeoutSec?: number }} opts
 */
export function deepgramAgent(opts) {
  const { apiKey, instructions, greeting, listen, think, speak, settings, onEvent } = opts;
  const url = opts.url ?? 'wss://agent.deepgram.com/v1/agent/converse';
  const keepAliveMs = opts.keepAliveMs ?? 5000;
  checkWarm(opts);
  return async (call) => {
    const encoding = call.codec === 'PCMA' ? 'alaw' : 'mulaw';
    const toolbox = warmToolbox(call, opts);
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
    // The think model is a text model: hang_up / transfer_call carry the last words (see pipeline).
    if (toolbox.specs.length) config.agent.think.functions = toolbox.spokenSpecs;
    if (settings) merge(config, settings);
    let ready = false;
    // spoke: the agent said something since the caller's last words.
    // goodbye: the last words the SDK asked the agent to say, until they have been spoken.
    // briefing: the summary was given to the agent to say to the staff member, until it has been spoken.
    const turn = { spoke: false, goodbye: null, speaking: false, briefing: false };
    const answer = async (fc) => {
      const content = await toolbox.run(fc.name, fc.arguments);
      ws.send(JSON.stringify({ type: 'FunctionCallResponse', id: fc.id, name: fc.name, content }));
    };
    const act = async (fc) => {
      const words = lastWords(fc.arguments);
      if (words && !turn.spoke) {
        // The model called hang_up / transfer_call without a word: have the agent say them first.
        // The action waits for the AgentAudioDone that follows these words.
        Object.assign(turn, { goodbye: words, speaking: false });
        toolbox.trace.event('saying the last words');
        ws.send(JSON.stringify({ type: 'InjectAgentMessage', message: words }));
      }
      await answer(fc);
    };
    ws.send(JSON.stringify(config));
    const timer = setInterval(() => ws.send(JSON.stringify({ type: 'KeepAlive' })), keepAliveMs);
    await run(
      ws,
      async () => {
        for await (const event of call) {
          if (event.type === 'media') {
            if (forModel(call, event) && ready && !ws.send(event.audio)) return;
            continue;
          }
          const result = toolbox.phoneEvent(event);
          if (result === 'end') return;
          if (result === 'briefing') {
            // Only the staff member hears the agent now: it says the summary word for word, then we bridge.
            turn.briefing = true;
            ws.send(JSON.stringify({ type: 'InjectAgentMessage', message: toolbox.summary }));
          } else if (result === 'transfer_failed') {
            turn.briefing = false;
            ws.send(JSON.stringify({ type: 'InjectUserMessage', content: transferFailedNote(event) }));
          } else if (result === 'dtmf' && ready && !call.briefing) ws.send(JSON.stringify({ type: 'InjectUserMessage', content: keyPressed(event.digit) }));
        }
      },
      async () => {
        while (true) {
          const raw = await ws.recv();
          if (typeof raw !== 'string') {
            toolbox.heardAudio();
            call.sendAudio(raw);
            continue;
          }
          const event = parse(raw);
          if (!event) continue;
          if (event.type === 'SettingsApplied') ready = true;
          else if (event.type === 'UserStartedSpeaking') call.clear();
          else if (event.type === 'ConversationText') {
            if (event.role === 'user') turn.spoke = false;
            else if (event.role === 'assistant') {
              turn.spoke = true;
              if (turn.goodbye && String(event.content ?? '').trim() === turn.goodbye) turn.speaking = true;
            }
          } else if (event.type === 'FunctionCallRequest') {
            for (const fc of event.functions || []) {
              if (fc.client_side === false || !toolbox.knows(fc.name)) continue;
              if (toolbox.isAction(fc.name)) await act(fc);
              else detach(answer(fc));
            }
          } else if (turn.briefing && (event.type === 'AgentAudioDone' || event.type === 'InjectionRefused')) {
            // Spoken, or refused (then the caller is connected without a briefing).
            if (event.type === 'InjectionRefused') toolbox.trace.event('briefing refused', {}, 'warn');
            turn.briefing = false;
            toolbox.briefed();
          } else if (event.type === 'InjectionRefused') {
            if (turn.goodbye) {
              // Not said: act after the next turn ends, or once the line has been quiet for a while.
              toolbox.trace.event('last words refused', {}, 'warn');
              Object.assign(turn, { goodbye: null, speaking: false });
            }
          } else if (event.type === 'AgentAudioDone') {
            // While the last words are on their way, an AgentAudioDone ends an earlier answer: keep waiting.
            if (!turn.goodbye || turn.speaking) {
              Object.assign(turn, { goodbye: null, speaking: false });
              toolbox.turnDone();
            }
          }
          await onEvent?.(call, event);
        }
      },
      () => {
        clearInterval(timer);
        toolbox.close();
      },
    );
  };
}

// Internals shared with voice-pipeline.js.
export {
  Toolbox as _Toolbox,
  TRANSFER_FAILED as _TRANSFER_FAILED,
  WARM_AGENT_HANGUP as _WARM_AGENT_HANGUP,
  WARM_TRANSFER_FAILED as _WARM_TRANSFER_FAILED,
  keyPressed as _keyPressed,
  lastWords as _lastWords,
  transferFailedNote as _transferFailedNote,
};
export {
  VoiceServiceError,
  deepgramStt,
  deepgramTts,
  elevenlabsTts,
  googleTts,
  openaiChat,
  openaiStt,
  openaiTts,
  pipeline,
  typecastTts,
} from './voice-pipeline.js';
export { McpError, mcpTools } from './voice-mcp.js';
export { anthropicChat } from './voice-anthropic.js';
export { FakePhone } from './voice-testing.js';
