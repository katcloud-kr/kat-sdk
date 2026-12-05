// A stand-in for KAT Cloud's side of a media stream, for tests. Import it from '@katcloud/sdk/voice'.
import { randomBytes } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { computeSignature } from './index.js';
import {
  FRAME_BYTES,
  WebSocketClosed,
  alawToPcm16,
  connectWebSocket,
  pcm16ToAlaw,
  pcm16ToUlaw,
  resamplePcm16,
  ulawToPcm16,
} from './voice.js';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** The audio of a WAV file as G.711 at 8 kHz in `codec`. Bytes without a WAV header are returned as they are. */
export function _wavToG711(data, codec) {
  data = Buffer.from(data);
  if (data.toString('latin1', 0, 4) !== 'RIFF' || data.toString('latin1', 8, 12) !== 'WAVE') return data;
  let fmt = null;
  let samples = Buffer.alloc(0);
  for (let at = 12; at + 8 <= data.length; ) {
    const kind = data.toString('latin1', at, at + 4);
    const size = data.readUInt32LE(at + 4);
    const body = data.subarray(at + 8, at + 8 + size);
    if (kind === 'fmt ') fmt = body;
    else if (kind === 'data') samples = body;
    at += 8 + size + (size & 1);
  }
  if (!fmt || fmt.length < 16) throw new Error('WAV file without a format chunk');
  let tag = fmt.readUInt16LE(0);
  const channels = fmt.readUInt16LE(2);
  const rate = fmt.readUInt32LE(4);
  const bits = fmt.readUInt16LE(14);
  if (tag === 0xfffe && fmt.length >= 26) tag = fmt.readUInt16LE(24); // WAVE_FORMAT_EXTENSIBLE
  if (channels !== 1) throw new Error(`WAV file must be mono, not ${channels} channels`);
  let pcm;
  if ((tag === 6 || tag === 7) && rate === 8000) {
    if ((tag === 7) === (codec === 'PCMU')) return Buffer.from(samples);
    pcm = tag === 6 ? alawToPcm16(samples) : ulawToPcm16(samples);
  } else if (tag === 1 && bits === 16) pcm = resamplePcm16(samples, rate, 8000);
  else throw new Error(`WAV file must be 16-bit PCM or 8 kHz G.711 (format ${tag}, ${bits} bits, ${rate} Hz)`);
  return codec === 'PCMA' ? pcm16ToAlaw(pcm) : pcm16ToUlaw(pcm);
}

/**
 * Plays KAT Cloud's part of a call against your `MediaStreamServer`, over loopback. For tests: no public
 * address, tunnel or phone needed. It connects like KAT does (`connected`, `start`), sends the caller's audio
 * in 20 ms frames, presses keys, answers `mark` messages as if the audio before them had played, keeps
 * everything the handler sends, and hangs up.
 *
 *   const phone = await new FakePhone(server).connect();
 *   await phone.sendAudio(ulawBytes);
 *   const reply = await phone.waitFor('media');
 *   await phone.press('1');
 *   await phone.hangup();
 */
export class FakePhone {
  /**
   * @param {object | string} target the MediaStreamServer, or a ws:// address
   * @param {{ codec?: 'PCMU' | 'PCMA', direction?: string, from?: string, to?: string,
   *   customParameters?: object, secret?: string, autoMark?: boolean, path?: string }} [opts]
   */
  constructor(target, opts = {}) {
    if (typeof target === 'string') this.url = target;
    else {
      let host = target.host;
      if (!host || host === '0.0.0.0') host = '127.0.0.1';
      else if (host === '::') host = '::1';
      if (host.includes(':')) host = `[${host}]`;
      this.url = `ws://${host}:${target.port}${target.path ?? opts.path ?? '/'}`;
    }
    this.codec = opts.codec ?? 'PCMU';
    if (this.codec !== 'PCMU' && this.codec !== 'PCMA') throw new Error('codec must be PCMU or PCMA');
    this.callId = 'call-' + randomBytes(6).toString('hex');
    this.streamId = 'MZ' + randomBytes(8).toString('hex');
    this.direction = opts.direction ?? 'inbound';
    this.from = opts.from ?? '01000000000';
    this.to = opts.to ?? '07000000000';
    this.customParameters = { ...(opts.customParameters ?? {}) };
    this.secret = opts.secret ?? null;
    this.autoMark = opts.autoMark ?? true;
    /** Everything the handler sent, in order. */
    this.messages = [];
    /** The WebSocket close code once the call has ended (1000 for a normal hang-up). */
    this.closeCode = null;
    this._ws = null;
    this._reading = null;
    this._wake = [];
    this._cursor = 0;
    this._seq = 0;
    this._chunk = 0;
    this._started = 0;
  }

  /** Dial the server and send `connected` and `start`. */
  async connect() {
    const headers = {};
    if (this.secret) {
      const ts = Math.floor(Date.now() / 1000);
      headers['X-Kat-Call-Id'] = this.callId;
      headers['X-Kat-Stream-Id'] = this.streamId;
      headers['X-Webhook-Timestamp'] = String(ts);
      headers['X-Webhook-Signature'] = computeSignature(this.secret, ts, `${this.callId}.${this.streamId}`);
    }
    this._ws = await connectWebSocket(this.url, { headers });
    this._started = Date.now();
    this._send({ event: 'connected', protocol: 'Call', version: '1.0.0' });
    this._send({
      event: 'start',
      start: {
        streamId: this.streamId,
        callId: this.callId,
        accountId: 'KATtest',
        tracks: ['inbound'],
        mediaFormat: { encoding: this.codec === 'PCMA' ? 'audio/x-alaw' : 'audio/x-mulaw', sampleRate: 8000, channels: 1 },
        customParameters: this.customParameters,
        direction: this.direction,
        from: this.from,
        to: this.to,
      },
    });
    this._reading = this._read();
    return this;
  }

  _send(message) {
    if (!this._ws) throw new Error('call connect() first');
    this._seq++;
    return this._ws.send(JSON.stringify({ ...message, sequenceNumber: String(this._seq), streamSid: this.streamId }));
  }

  _notify() {
    for (const wake of this._wake.splice(0)) wake();
  }

  _changed(ms) {
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, ms);
      this._wake.push(() => {
        clearTimeout(timer);
        resolve();
      });
    });
  }

  async _read() {
    try {
      while (true) {
        const raw = await this._ws.recv();
        if (typeof raw !== 'string') continue;
        let message;
        try {
          message = JSON.parse(raw);
        } catch {
          continue;
        }
        if (!message || typeof message !== 'object') continue;
        this.messages.push(message);
        // KAT answers a mark once the audio sent before it has played; here, at once.
        if (message.event === 'mark' && this.autoMark) this.ackMark(message.mark?.name);
        this._notify();
      }
    } catch (e) {
      this.closeCode = e instanceof WebSocketClosed ? e.code : 1006;
    } finally {
      this.closeCode ??= 1006;
      this._notify();
    }
  }

  /** True once the handler closed the call (or `hangup()` was called). */
  get ended() {
    return this.closeCode !== null;
  }

  /** All audio the handler played, as G.711 in the call's codec. */
  get audio() {
    return Buffer.concat(this.messages.filter((m) => m.event === 'media').map((m) => Buffer.from(m.media?.payload ?? '', 'base64')));
  }

  /** All audio the handler played, as 16-bit PCM at 8 kHz. */
  get pcm16() {
    return this.codec === 'PCMA' ? alawToPcm16(this.audio) : ulawToPcm16(this.audio);
  }

  /** The `event` of every message the handler sent, in order (`media`, `mark`, `clear`, ...). */
  get events() {
    return this.messages.map((m) => m.event);
  }

  /** Keys the handler pressed, in order. */
  get dtmf() {
    return this.messages
      .filter((m) => m.event === 'dtmf')
      .map((m) => m.dtmf?.digit ?? '')
      .join('');
  }

  /**
   * The next message from the handler with this `event` (or for which `match(message)` is true). Each call
   * continues after the message the previous one returned, so `waitFor('media')` twice gives two frames.
   * @param {string | ((message: any) => boolean)} match
   */
  async waitFor(match, { timeoutMs = 5000 } = {}) {
    const test = typeof match === 'string' ? (m) => m.event === match : match;
    const deadline = Date.now() + timeoutMs;
    while (true) {
      for (let i = this._cursor; i < this.messages.length; i++) {
        if (test(this.messages[i])) {
          this._cursor = i + 1;
          return this.messages[i];
        }
      }
      if (this.ended) throw new Error(`the call ended (code ${this.closeCode}) before ${String(match)} arrived`);
      const left = deadline - Date.now();
      if (left <= 0) throw new Error(`no ${String(match)} from the handler within ${timeoutMs} ms; got ${JSON.stringify(this.events)}`);
      await this._changed(left);
    }
  }

  /** Wait until the handler has played at least `seconds` of audio in all; resolves with all of it. */
  async waitForAudio(seconds = 0.02, { timeoutMs = 5000 } = {}) {
    const want = Math.floor(seconds * 8000);
    const deadline = Date.now() + timeoutMs;
    while (this.audio.length < want) {
      if (this.ended) throw new Error(`the call ended before ${seconds} s of audio arrived`);
      const left = deadline - Date.now();
      if (left <= 0) throw new Error(`only ${this.audio.length} of ${want} bytes of audio within ${timeoutMs} ms`);
      await this._changed(left);
    }
    return this.audio;
  }

  /** Wait until the handler ends the call; resolves with the WebSocket close code. */
  async waitClosed({ timeoutMs = 5000 } = {}) {
    const deadline = Date.now() + timeoutMs;
    while (!this.ended) {
      const left = deadline - Date.now();
      if (left <= 0) throw new Error(`the call is still open after ${timeoutMs} ms`);
      await this._changed(left);
    }
    return this.closeCode;
  }

  /**
   * Send the caller's audio (G.711 in the call's codec) in 20 ms frames, paced like a real call.
   * `realtime: false` sends them all at once. `track: 'agent'` sends it as the staff member's voice during a
   * warm transfer instead.
   */
  async sendAudio(audio, { realtime = true, track = 'inbound' } = {}) {
    audio = Buffer.from(audio);
    const started = Date.now();
    for (let n = 0, at = 0; at < audio.length; n++, at += FRAME_BYTES) {
      if (this.ended) return;
      if (realtime && n) {
        const delay = started + n * 20 - Date.now();
        if (delay > 0) await sleep(delay);
      }
      this._chunk++;
      const media = {
        track,
        chunk: String(this._chunk),
        timestamp: String(Date.now() - this._started),
        payload: audio.subarray(at, at + FRAME_BYTES).toString('base64'),
      };
      if (!this._send({ event: 'media', media })) return;
    }
  }

  /** Send the caller's audio as 16-bit little-endian mono PCM (converted to the call's codec). */
  sendPcm16(pcm, sampleRate = 8000, opts = {}) {
    const at8k = resamplePcm16(pcm, sampleRate, 8000);
    return this.sendAudio(this.codec === 'PCMA' ? pcm16ToAlaw(at8k) : pcm16ToUlaw(at8k), opts);
  }

  /** Send a recording: a WAV file (16-bit PCM at any rate, or 8 kHz G.711, mono) or raw G.711 bytes. */
  async sendFile(path, opts = {}) {
    return this.sendAudio(_wavToG711(await readFile(path), this.codec), opts);
  }

  /** Send `seconds` of silence, the way a quiet caller's line sounds. */
  silence(seconds, opts = {}) {
    return this.sendAudio(Buffer.alloc(Math.floor(seconds * 8000), this.codec === 'PCMA' ? 0xd5 : 0xff), opts);
  }

  /** Press keypad keys (`dtmf` events), `gapMs` apart. */
  async press(digits, { gapMs = 100 } = {}) {
    const keys = [...String(digits)];
    for (let i = 0; i < keys.length; i++) {
      if (i && gapMs) await sleep(gapMs);
      this._send({ event: 'dtmf', dtmf: { track: 'inbound_track', digit: keys[i] } });
    }
  }

  /** Report a mark as played (done for you unless `autoMark: false`). */
  ackMark(name) {
    return this._send({ event: 'mark', mark: { name } });
  }

  /** Send any other event, for example `sendEvent('transfer.failed', { reason: 'NO_ANSWER' })`. */
  sendEvent(event, data = {}) {
    return this._send({ event, [event.split('.')[0]]: { ...data } });
  }

  /**
   * A staff member answers the transfer: `transfer.answered`. With `warm: true` it is a warm transfer's answer
   * (`mode: 'warm'`): the handler is now briefing the staff member. Reply with `sendAudio(..., { track: 'agent' })`
   * for their voice, and `sendEvent('transfer.failed', { reason: 'AGENT_HANGUP', mode: 'warm', resumed: true })`
   * or `bridged()` to end the briefing.
   */
  answerTransfer({ number = '01012345678', index = 0, warm = false, bridgeTimeoutSec = 30 } = {}) {
    return this.sendEvent('transfer.answered', { number, index, ...(warm ? { mode: 'warm', bridgeTimeoutSec } : {}) });
  }

  /** A warm transfer is connected, as KAT reports it: `transfer.bridged`, then `stop` and the stream closes. */
  async bridged(reason = 'request') {
    this.sendEvent('transfer.bridged', { mode: 'warm', reason });
    await this.hangup();
  }

  /** The caller hangs up: send `stop` and close the connection. */
  async hangup() {
    if (!this._ws) return;
    if (!this.ended && !this._ws.closed) {
      this._send({ event: 'stop', stop: { callId: this.callId, reason: 'caller hung up' } });
      try {
        await this.waitClosed({ timeoutMs: 2000 });
      } catch {
        /* close it ourselves */
      }
    }
    this._ws.close(1000);
    await this._reading;
    this.closeCode ??= 1000;
  }
}
