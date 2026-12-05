// KAT Cloud (한국에이아이통신) Node SDK — zero dependencies, Node 18+ (global fetch).
// Docs: https://katcloud.kr/docs/api
// Endpoints come only from the KAT Cloud API doc and the Studio API doc. Where a
// request/response body is not documented the method takes/returns a plain object
// (marked TODO) instead of guessing field names.

import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';

export const VERSION = '0.13.0';
export const DEFAULT_BASE_URL = 'https://api.katcloud.kr';
export const TIMESTAMP_HEADER = 'X-Webhook-Timestamp';
export const SIGNATURE_HEADER = 'X-Webhook-Signature';
export const DEFAULT_TOLERANCE_SECONDS = 300;

/**
 * API error. Documented body: `{ "status": 401, "code": "AU002", "message": "...", "errors"?: [...] }`.
 * The older Studio doc shape `{ statusCode, message, error }` is accepted too.
 */
export class KatError extends Error {
  /**
   * @param {number} status HTTP status (0 for network failures)
   * @param {string|null} code KAT error code, e.g. "AU017", "AG011"
   * @param {string} message
   * @param {Array<any>} [errors]
   * @param {any} [body]
   */
  constructor(status, code, message, errors, body) {
    super(message);
    this.name = `KatError[${status}${code ? ' ' + code : ''}]`;
    this.status = status;
    this.code = code;
    this.errors = errors ?? [];
    this.body = body;
  }

  /** @param {number} httpStatus @param {any} body */
  static fromResponse(httpStatus, body) {
    if (body && typeof body === 'object' && !Array.isArray(body)) {
      let status = Number(body.status ?? body.statusCode ?? httpStatus);
      if (!Number.isFinite(status)) status = httpStatus;
      let message = body.message ?? body.error ?? 'Request failed';
      if (Array.isArray(message)) message = message.join('; ');
      const code = body.code != null ? String(body.code) : null;
      return new KatError(status, code, String(message), Array.isArray(body.errors) ? body.errors : [], body);
    }
    const text = typeof body === 'string' && body ? body : `HTTP ${httpStatus}`;
    return new KatError(httpStatus, null, text, [], body);
  }
}

/** @param {Record<string, any>} obj */
function clean(obj) {
  /** @type {Record<string, any>} */
  const out = {};
  for (const [k, v] of Object.entries(obj)) if (v !== undefined && v !== null) out[k] = v;
  return out;
}

/** Strip the documented success envelope `{ code: "0", message, result }`; pass other bodies through. */
function unwrap(body) {
  if (body && typeof body === 'object' && !Array.isArray(body) && 'result' in body && 'code' in body) {
    return body.result;
  }
  return body;
}

const seg = (v) => encodeURIComponent(String(v));

/** @param {string} text */
function parseText(text) {
  if (!text) return undefined;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/**
 * Flatten a call history record's `sttAI` and `sttDirect` into one list:
 * `{ source: 'AI' | 'DIRECT', role, text, timestamp }`. AI lines first, then the human part.
 * `timestamp` is seconds as sent by the server, or null. Empty when the call was not recorded.
 * @param {Record<string, any>} call
 */
export function callTranscript(call) {
  const out = [];
  for (const [source, key] of [['AI', 'sttAI'], ['DIRECT', 'sttDirect']]) {
    for (const line of call?.[key] ?? []) {
      out.push({ source, role: line.role ?? null, text: line.text ?? null, timestamp: line.timestamp ?? null });
    }
  }
  return out;
}

function pickRecording(call, source, track) {
  if (!['auto', 'ai', 'direct'].includes(source)) throw new Error('source must be "auto", "ai" or "direct"');
  if (!['mixed', 'customer', 'agent'].includes(track)) throw new Error('track must be "mixed", "customer" or "agent"');
  const keys = source === 'ai' ? ['recordingAI'] : source === 'direct' ? ['recordingDirect'] : ['recordingAI', 'recordingDirect'];
  for (const key of keys) {
    const rec = call?.[key];
    if (!rec) continue;
    const found = track === 'mixed' ? rec : rec[track];
    if (found?.url) return found;
  }
  return null;
}

/** ISO time `seconds` later (negative: earlier), written like the server (`toISOString`). */
const shiftIso = (iso, seconds) => new Date(Date.parse(iso) + seconds * 1000).toISOString();

const SEP = '\u0000';

/** Pagination state shared by the iterators (same rules as the Python SDK). */
class Pager {
  constructor(kind, query, pageSize = 100) {
    this.kind = kind;
    this.pageSize = Math.max(1, Math.min(100, Math.trunc(pageSize) || 100));
    this.query = clean(query);
    this.done = false;
    this.offset = 0;
    this.cursor = null;
    this.seen = new Set();
    this.after = this.query.updatedAfter ?? null;
  }

  nextQuery() {
    if (this.done) return null;
    const q = { ...this.query, limit: this.pageSize };
    if (this.kind === 'ai_outbound') {
      if (this.cursor) q.cursor = this.cursor;
    } else if (this.kind === 'call_history' && this.after !== null) {
      q.updatedAfter = this.after;
      if (this.offset) q.offset = this.offset;
    } else {
      q.offset = this.offset;
    }
    return q;
  }

  take(page) {
    page = page ?? {};
    if (this.kind === 'ai_outbound') {
      const items = page.items ?? [];
      this.cursor = page.nextCursor ?? null;
      this.done = !this.cursor || items.length === 0;
      return items;
    }
    if (this.kind === 'kakao') {
      const items = page.items ?? [];
      this.offset += items.length;
      this.done = items.length === 0 || (Number.isInteger(page.total) && this.offset >= page.total);
      return items;
    }
    const items = page.data ?? [];
    const full = items.length >= this.pageSize;
    if (this.after === null) {
      this.offset += items.length;
      this.done = !full || (Number.isInteger(page.total) && this.offset >= page.total);
      const fresh = items.filter((c) => !this.seen.has(c.callHistoryId));
      for (const c of items) this.seen.add(c.callHistoryId);
      return fresh;
    }
    // updatedAfter: the server returns updatedAt > after, oldest first, stored to the second.
    // Restart one second before the last time so calls sharing that second are not skipped.
    const fresh = [];
    for (const c of items) {
      const key = c.callHistoryId + SEP + c.updatedAt;
      if (!this.seen.has(key)) {
        this.seen.add(key);
        fresh.push(c);
      }
    }
    const last = items.length ? items[items.length - 1].updatedAt : null;
    if (!full || !last) {
      this.done = true;
      return fresh;
    }
    const restart = shiftIso(last, -1);
    if (fresh.length && restart !== this.after) {
      this.after = restart;
      this.offset = 0;
      for (const key of this.seen) if ((key.split(SEP)[1] ?? '') < restart) this.seen.delete(key);
    } else {
      this.offset += items.length; // the page did not move past one second: step through it
    }
    return fresh;
  }
}

/**
 * A file to upload -> [Blob, name]. Accepts a Blob/File, Uint8Array/Buffer/ArrayBuffer,
 * a file path (string), or `{ name, data, type? }`.
 */
async function toBlob(file, defaultName) {
  if (typeof Blob !== 'undefined' && file instanceof Blob) return [file, file.name ?? defaultName];
  if (typeof file === 'string') {
    const { readFile } = await import('node:fs/promises');
    const { basename } = await import('node:path');
    return [new Blob([await readFile(file)]), basename(file)];
  }
  if (file instanceof Uint8Array || file instanceof ArrayBuffer) return [new Blob([file]), defaultName];
  if (file && typeof file === 'object' && 'data' in file) {
    return [new Blob([file.data], file.type ? { type: file.type } : {}), file.name ?? defaultName];
  }
  throw new TypeError('file must be a Blob, bytes, a file path or { name, data, type? }');
}

async function writeOrReturn(bytes, path) {
  if (path === undefined || path === null) return bytes;
  const { writeFile } = await import('node:fs/promises');
  await writeFile(path, bytes);
  return path;
}

export class KatClient {
  /**
   * @param {{ apiKey?: string, baseUrl?: string, timeoutMs?: number, maxRetries?: number, fetch?: typeof fetch }} [options]
   */
  constructor(options = {}) {
    const env = typeof process !== 'undefined' ? process.env : {};
    const apiKey = options.apiKey ?? env.KATCLOUD_API_KEY ?? env.KAT_API_KEY;
    if (!apiKey) throw new Error('apiKey is required (or set KATCLOUD_API_KEY or KAT_API_KEY)');
    this.apiKey = apiKey;
    this.baseUrl = (options.baseUrl ?? env.KATCLOUD_BASE_URL ?? DEFAULT_BASE_URL).replace(/\/+$/, '');
    this.timeoutMs = options.timeoutMs ?? 30_000;
    this.maxRetries = Math.max(0, options.maxRetries ?? 2);
    this._sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    this._fetch = options.fetch ?? globalThis.fetch;
    if (typeof this._fetch !== 'function') throw new Error('global fetch not found (Node 18+ required)');
  }

  /**
   * Low-level request. Returns parsed, unwrapped JSON (undefined for 204).
   * Use it for documented endpoints without a dedicated method (chat rooms, manuals, tools, ...).
   * @param {string} method
   * @param {string} path
   * @param {{ query?: Record<string, any>, body?: any, headers?: Record<string, string>, rawBody?: any }} [opts]
   */
  async request(method, path, opts = {}) {
    /** @type {Record<string, string>} */
    const headers = { accept: 'application/json' };
    let body = opts.rawBody;
    if (opts.body !== undefined && opts.rawBody === undefined) {
      body = JSON.stringify(opts.body);
      headers['content-type'] = 'application/json';
    }
    Object.assign(headers, opts.headers ?? {});
    const res = await this._send(method, this._url(path, opts.query), headers, body, true);
    const parsed = parseText(await res.text());
    if (!res.ok) throw KatError.fromResponse(res.status, parsed);
    return unwrap(parsed);
  }

  /** @param {string} path @param {Record<string, any>} [query] */
  _url(path, query) {
    let url = this.baseUrl + path;
    if (query) {
      const qs = new URLSearchParams();
      for (const [k, v] of Object.entries(clean(query))) qs.append(k, String(v));
      const s = qs.toString();
      if (s) url += '?' + s;
    }
    return url;
  }

  /**
   * fetch with retries. Retries only what is safe: 429 for every method (the server refused,
   * nothing ran); network errors and 502/503/504 for GET only (a POST may have run).
   * `withKey` false is for presigned storage URLs, which must not get the API key.
   */
  async _send(method, url, extraHeaders, body, withKey) {
    /** @type {Record<string, string>} */
    const headers = { 'user-agent': `katcloud-node/${VERSION}`, ...extraHeaders };
    if (withKey) headers['x-api-key'] = this.apiKey;
    let res;
    for (let attempt = 0; ; attempt++) {
      const canRetry = attempt < this.maxRetries;
      let delayMs = Math.min(8000, 500 * 2 ** attempt);
      try {
        res = await this._fetch(url, { method, headers, body, signal: AbortSignal.timeout(this.timeoutMs) });
      } catch (err) {
        if (canRetry && method === 'GET') {
          await this._sleep(delayMs);
          continue;
        }
        throw new KatError(0, 'NETWORK_ERROR', `${method} ${url} failed: ${err?.message ?? err}`);
      }
      const retryable = res.status === 429 || (method === 'GET' && [502, 503, 504].includes(res.status));
      if (!retryable || !canRetry) return res;
      const header = res.headers?.get?.('retry-after');
      const after = header ? Number(header) : NaN;
      if (Number.isFinite(after) && after >= 0) delayMs = Math.min(30_000, after * 1000);
      await this._sleep(delayMs);
    }
  }

  /** Like `request` but returns the raw bytes (audio files). */
  async _requestBytes(method, path, query) {
    const res = await this._send(method, this._url(path, query), { accept: '*/*' }, undefined, true);
    const bytes = Buffer.from(await res.arrayBuffer());
    if (!res.ok) throw KatError.fromResponse(res.status, parseText(bytes.toString('utf8')));
    return bytes;
  }

  // ---------------------------------------------------------------- auth

  /** `GET /auth-check` */
  authCheck() {
    return this.request('GET', '/auth-check');
  }

  // ---------------------------------------------------------------- groups / numbers

  /** `GET /group` — groups (each with its phone number) this key can access. */
  listGroups() {
    return this.request('GET', '/group');
  }

  /**
   * `POST /group` — create a group and issue a phone number.
   * TODO: KAT doc shows a bare id (`123`), Studio doc `{ groupId }`; the raw value is returned.
   * @param {{ groupTitle?: string, phoneNumber?: string, plan?: 'ECHO'|'BASIC'|'BUSINESS'|'PRO' }} [params]
   */
  createGroup(params = {}) {
    return this.request('POST', '/group', { body: clean(params) });
  }

  /** `DELETE /group/{groupId}` — delete and release the number. @param {number} groupId */
  async deleteGroup(groupId) {
    await this.request('DELETE', `/group/${seg(groupId)}`);
  }

  /** `GET /phone-number-pool/available` */
  checkAvailableNumber() {
    return this.request('GET', '/phone-number-pool/available');
  }

  /** `GET /group/{groupId}/channel` — the group's numbers (documented under AI agents; may 403 AG002). */
  listChannels(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/channel`);
  }

  // ---------------------------------------------------------------- messages

  /**
   * `POST /message/send` — SMS/LMS/MMS (type decided by the server). Returns the 32-char chatId.
   * `from` is required per the KAT doc. TODO: result is a bare string (KAT doc) or `{ chatId }` (Studio doc).
   * @param {{ to: string, content: string, from: string, subject?: string, imageList?: string[] }} params
   */
  sendMessage({ to, content, from, subject, imageList }) {
    return this.request('POST', '/message/send', {
      body: clean({
        toPhoneNumber: to,
        content,
        fromPhoneNumber: from,
        subject,
        imageList: imageList?.length ? imageList : undefined,
      }),
    });
  }

  /** `GET /message/send-result/{chatId}` — success when resultStatus is 4100, 6600 or 7000. */
  getMessageResult(chatId) {
    return this.request('GET', `/message/send-result/${seg(chatId)}`);
  }

  /**
   * `POST /message/media/upload` — multipart field `files`, up to 3. Returns `{ urls }`.
   * @param {Array<Blob | { name: string, data: Uint8Array | ArrayBuffer, type?: string }>} files
   */
  uploadMedia(files) {
    if (!files.length || files.length > 3) throw new Error('upload 1 to 3 files');
    const form = new FormData();
    for (const f of files) {
      if (f instanceof Blob) form.append('files', f, /** @type {any} */ (f).name ?? 'file');
      else form.append('files', new Blob([f.data], { type: f.type ?? 'application/octet-stream' }), f.name);
    }
    return this.request('POST', '/message/media/upload', { rawBody: form });
  }

  // ---------------------------------------------------------------- call history

  /**
   * `GET /call-history`. For polling pass `updatedAfter` and feed the last item's `updatedAt` back
   * (or use `iterateCallHistory`). `includeTracks: true` adds per-speaker recordings
   * (`recordingAI.customer` / `.agent`, same for `recordingDirect`).
   * @param {{ groupId: number, channelId?: number, phoneNumber?: string, keyword?: string, updatedAfter?: string, offset?: number, limit?: number, includeTracks?: boolean }} params
   */
  listCallHistory(params) {
    const { includeTracks, ...rest } = params;
    return this.request('GET', '/call-history', { query: { ...rest, includeTracks: includeTracks ? true : undefined } });
  }

  /**
   * `GET /call-history/{callHistoryId}?groupId=`. `includeTracks: true` adds per-speaker recordings.
   * @param {string} callHistoryId @param {number} groupId @param {{ includeTracks?: boolean }} [opts]
   */
  getCallHistory(callHistoryId, groupId, opts = {}) {
    return this.request('GET', `/call-history/${seg(callHistoryId)}`, {
      query: { groupId, includeTracks: opts.includeTracks ? true : undefined },
    });
  }

  /** @param {Pager} pager @param {string} path */
  async *_pages(pager, path) {
    for (let q = pager.nextQuery(); q; q = pager.nextQuery()) {
      yield* pager.take(await this.request('GET', path, { query: q }));
    }
  }

  /**
   * Every call history record, fetching pages as you go: `for await (const call of kat.iterateCallHistory({ groupId }))`.
   * Without `updatedAfter`: newest first, by offset. With `updatedAfter`: records changed after
   * that time, oldest change first (the polling order); keep the last `updatedAt` for next time.
   * @param {{ groupId: number, channelId?: number, phoneNumber?: string, keyword?: string, updatedAfter?: string, includeTracks?: boolean, pageSize?: number }} params
   */
  iterateCallHistory(params) {
    const { pageSize = 100, includeTracks, ...query } = params;
    const pager = new Pager('call_history', { ...query, includeTracks: includeTracks ? true : undefined }, pageSize);
    return this._pages(pager, '/call-history');
  }

  /** The call's transcript as one list (see `callTranscript`). Empty when not recorded or not ready yet. */
  async getCallTranscript(callHistoryId, groupId) {
    return callTranscript(await this.getCallHistory(callHistoryId, groupId));
  }

  /** The call's summary text, or null (not recorded, or not ready yet). */
  async getCallSummary(callHistoryId, groupId) {
    return (await this.getCallHistory(callHistoryId, groupId))?.summary || null;
  }

  /**
   * Download a call recording (WAV). Returns a Buffer, or writes `path` and returns it.
   * `source`: 'ai' | 'direct' | 'auto' (AI, else human). `track`: 'mixed' | 'customer' | 'agent'
   * (the AI on AI calls). Fetches the call for a fresh presigned URL; if that URL has expired
   * when used (403) the call is fetched once more. Throws KatError code NO_RECORDING when the
   * call has no such file. The API key is not sent to the storage URL.
   * @param {string} callHistoryId @param {number} groupId
   * @param {{ source?: 'auto'|'ai'|'direct', track?: 'mixed'|'customer'|'agent', path?: string }} [opts]
   */
  async downloadRecording(callHistoryId, groupId, opts = {}) {
    const { source = 'auto', track = 'mixed', path } = opts;
    for (let attempt = 0; ; attempt++) {
      const call = await this.getCallHistory(callHistoryId, groupId, { includeTracks: track !== 'mixed' });
      const rec = pickRecording(call, source, track);
      if (!rec) throw new KatError(404, 'NO_RECORDING', `call ${callHistoryId} has no ${source}/${track} recording`);
      const res = await this._send('GET', rec.url, {}, undefined, false);
      const bytes = Buffer.from(await res.arrayBuffer());
      if (res.ok) return writeOrReturn(bytes, path);
      if (![400, 403].includes(res.status) || attempt >= 1) {
        throw KatError.fromResponse(res.status, parseText(bytes.toString('utf8')));
      }
    }
  }

  // ---------------------------------------------------------------- agents

  /**
   * `GET /group/{groupId}/agent?direction=&status=`
   * @param {number} groupId
   * @param {{ direction?: 'INBOUND'|'OUTBOUND', status?: 'ACTIVE'|'DISABLED' }} [filter]
   */
  listAgents(groupId, filter = {}) {
    return this.request('GET', `/group/${seg(groupId)}/agent`, { query: filter });
  }

  /** `GET /group/{groupId}/agent/{agentId}` */
  getAgent(groupId, agentId) {
    return this.request('GET', `/group/${seg(groupId)}/agent/${seg(agentId)}`);
  }

  // ---------------------------------------------------------------- AI outbound

  /**
   * `POST /group/{groupId}/ai-outbound/calls` with `Idempotency-Key` — places a real (billable) call.
   * Reuse the same idempotencyKey on retry (random UUID if omitted).
   * TODO: body fields are not documented (MCP `list_outbound_agents` returns the input schema); passed through.
   * @param {number} groupId
   * @param {Record<string, any>} body
   * @param {{ idempotencyKey?: string }} [opts]
   */
  createAiOutboundCall(groupId, body, opts = {}) {
    return this.request('POST', `/group/${seg(groupId)}/ai-outbound/calls`, {
      body,
      headers: { 'Idempotency-Key': opts.idempotencyKey ?? randomUUID() },
    });
  }

  /** `GET /group/{groupId}/ai-outbound/calls/{requestId}` — call, analysis and settlement status. */
  getAiOutboundCall(groupId, requestId) {
    return this.request('GET', `/group/${seg(groupId)}/ai-outbound/calls/${seg(requestId)}`);
  }

  /**
   * `GET /group/{groupId}/ai-outbound/calls?cursor=&limit=&status=` — newest first,
   * `{ items, nextCursor, queuedCount }`. Pass `nextCursor` back as `cursor`. `limit` 1-100 (default 20).
   * `status: 'QUEUED'` lists only calls waiting for a line. Media stream calls appear with `agentId` 0.
   * @param {number} groupId
   * @param {{ cursor?: string, limit?: number, status?: string }} [page]
   */
  listAiOutboundCalls(groupId, page = {}) {
    return this.request('GET', `/group/${seg(groupId)}/ai-outbound/calls`, { query: page });
  }

  /**
   * Every AI outbound call of the group, newest first, following `nextCursor`.
   * @param {number} groupId @param {{ status?: string, pageSize?: number }} [opts]
   */
  iterateAiOutboundCalls(groupId, opts = {}) {
    const { pageSize = 100, status } = opts;
    return this._pages(new Pager('ai_outbound', { status }, pageSize), `/group/${seg(groupId)}/ai-outbound/calls`);
  }

  /**
   * Status, summary and transcript of one AI outbound call: reads the call and, when it has a
   * `callHistoryId`, that call's history. Returns `{ requestId, status, analysisStatus,
   * callHistoryId, summary, transcript, call }`. `analysisStatus` PENDING means not ready yet;
   * NOT_APPLICABLE means not recorded (no summary or transcript).
   */
  async getAiOutboundAnalysis(groupId, requestId) {
    const outbound = (await this.getAiOutboundCall(groupId, requestId)) ?? {};
    const historyId = outbound.callHistoryId ?? null;
    const call =
      historyId && outbound.analysisStatus !== 'NOT_APPLICABLE' ? await this.getCallHistory(historyId, groupId) : null;
    return {
      requestId: outbound.requestId ?? requestId,
      status: outbound.status ?? null,
      analysisStatus: outbound.analysisStatus ?? null,
      callHistoryId: historyId,
      summary: call?.summary || null,
      transcript: call ? callTranscript(call) : [],
      call,
    };
  }

  /**
   * `POST /group/{groupId}/ai-outbound/calls/{requestId}/termination` — cancel or end.
   * TODO: request body undocumented; passed through.
   */
  terminateAiOutboundCall(groupId, requestId, body = {}) {
    return this.request('POST', `/group/${seg(groupId)}/ai-outbound/calls/${seg(requestId)}/termination`, { body });
  }

  // ---------------------------------------------------------------- webhooks

  /** `GET /webhook` */
  listWebhooks() {
    return this.request('GET', '/webhook');
  }

  /** `POST /webhook` — one URL per event type. */
  createWebhook(eventType, url) {
    return this.request('POST', '/webhook', { body: { eventType, url } });
  }

  /** `PATCH /webhook/{webhookId}` */
  updateWebhook(webhookId, url) {
    return this.request('PATCH', `/webhook/${seg(webhookId)}`, { body: { url } });
  }

  /** `DELETE /webhook/{webhookId}` */
  async deleteWebhook(webhookId) {
    await this.request('DELETE', `/webhook/${seg(webhookId)}`);
  }

  /** `POST /webhook/{webhookId}/test` — signed test payload with `isTest: true`. */
  testWebhook(webhookId) {
    return this.request('POST', `/webhook/${seg(webhookId)}/test`);
  }

  /** `GET /webhook/secret` (created on first call) */
  getWebhookSecret() {
    return this.request('GET', '/webhook/secret');
  }

  /** `POST /webhook/secret/rotate` */
  rotateWebhookSecret() {
    return this.request('POST', '/webhook/secret/rotate');
  }

  // ================================================================= 0.2.0
  // One method per Studio API route. Bodies are plain objects with the field names
  // of the API docs, so a new server field needs no SDK release.

  // ------------------------------------------------------------ groups

  /** `GET /group/plans` — plans and prices. */
  listPlans() {
    return this.request('GET', '/group/plans');
  }

  /** `GET /group/{groupId}` */
  getGroup(groupId) {
    return this.request('GET', `/group/${seg(groupId)}`);
  }

  /** `PATCH /group/{groupId}` */
  updateGroup(groupId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}`, { body });
  }

  /** `GET /group/{groupId}/ai-usage` */
  getAiUsage(groupId, query = {}) {
    return this.request('GET', `/group/${seg(groupId)}/ai-usage`, { query });
  }

  /** `GET /group/{groupId}/call-forward` */
  getCallForward(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/call-forward`);
  }

  /** `PATCH /group/{groupId}/call-forward` */
  updateCallForward(groupId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}/call-forward`, { body });
  }

  /** `POST /group/{groupId}/member` */
  addMember(groupId, body) {
    return this.request('POST', `/group/${seg(groupId)}/member`, { body });
  }

  /** `DELETE /group/{groupId}/member/{groupMemberId}` */
  async removeMember(groupId, groupMemberId) {
    await this.request('DELETE', `/group/${seg(groupId)}/member/${seg(groupMemberId)}`);
  }

  /** `PATCH /group/{groupId}/member/{groupMemberId}/call-receive` */
  updateMemberCallReceive(groupId, groupMemberId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}/member/${seg(groupMemberId)}/call-receive`, { body });
  }

  /** `GET /group/{groupId}/budget` — monthly spending limit. */
  getBudget(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/budget`);
  }

  /** `PUT /group/{groupId}/budget` */
  setBudget(groupId, body) {
    return this.request('PUT', `/group/${seg(groupId)}/budget`, { body });
  }

  /** `GET /group/{groupId}/call-announcement` — recording notice settings. */
  getCallAnnouncement(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/call-announcement`);
  }

  /** `PUT /group/{groupId}/call-announcement` */
  setCallAnnouncement(groupId, body) {
    return this.request('PUT', `/group/${seg(groupId)}/call-announcement`, { body });
  }

  /**
   * `DELETE /group/{groupId}/call-announcement/audio?direction=` — remove the uploaded audio; a direction
   * using it goes back to the default text. `direction`: INBOUND | OUTBOUND | BOTH (omit = both).
   * Returns the announcement settings.
   * @param {number} groupId @param {{ direction?: 'INBOUND'|'OUTBOUND'|'BOTH' }} [opts]
   */
  deleteCallAnnouncementAudio(groupId, opts = {}) {
    return this.request('DELETE', `/group/${seg(groupId)}/call-announcement/audio`, {
      query: { direction: opts.direction },
    });
  }

  /**
   * `PUT /group/{groupId}/call-announcement/audio?direction=` (multipart field `file`) — upload or replace
   * the audio played when a call starts. WAV (16-bit PCM or u-law) or MP3, up to 5 MB and 20 seconds; used
   * right away for that direction. `direction`: INBOUND | OUTBOUND | BOTH (omit = both). `file`: Blob, bytes,
   * a file path or `{ name, data, type? }`. Returns the settings. Reaches the phone system within ~5 minutes.
   * @param {number} groupId @param {any} file @param {{ direction?: 'INBOUND'|'OUTBOUND'|'BOTH', filename?: string }} [opts]
   */
  async uploadCallAnnouncementAudio(groupId, file, opts = {}) {
    const [blob, name] = await toBlob(file, 'announcement.wav');
    const form = new FormData();
    form.append('file', blob, opts.filename ?? name);
    return this.request('PUT', `/group/${seg(groupId)}/call-announcement/audio`, {
      query: { direction: opts.direction },
      rawBody: form,
    });
  }

  /**
   * `GET /group/{groupId}/call-announcement/audio?direction=` — the audio that plays now (8 kHz 16-bit PCM WAV).
   * `direction`: INBOUND | OUTBOUND (omit = the one that is on). Returns a Buffer, or writes `path` and returns it.
   * @param {number} groupId @param {{ direction?: 'INBOUND'|'OUTBOUND', path?: string }} [opts]
   */
  async downloadCallAnnouncementAudio(groupId, opts = {}) {
    const bytes = await this._requestBytes('GET', `/group/${seg(groupId)}/call-announcement/audio`, {
      direction: opts.direction,
    });
    return writeOrReturn(bytes, opts.path);
  }

  // ------------------------------------------------------------ numbers

  /** `GET /group/{groupId}/numbers/quote` — price of one more number. */
  getNumberQuote(groupId, query = {}) {
    return this.request('GET', `/group/${seg(groupId)}/numbers/quote`, { query });
  }

  /** `POST /group/{groupId}/numbers` — add a number to the group (paid). */
  addNumber(groupId, body = {}, opts = {}) {
    // The server requires Idempotency-Key; reuse the same key on retry to get the same number back.
    const headers = { 'Idempotency-Key': opts.idempotencyKey ?? randomUUID() };
    return this.request('POST', `/group/${seg(groupId)}/numbers`, { body, headers });
  }

  /** `DELETE /group/{groupId}/numbers/{number}` — give a number back. Cannot be undone. */
  async releaseNumber(groupId, number) {
    await this.request('DELETE', `/group/${seg(groupId)}/numbers/${seg(number)}`);
  }

  /** `GET /group/{groupId}/numbers/{number}/routing` — where inbound calls go. */
  getNumberRouting(groupId, number) {
    return this.request('GET', `/group/${seg(groupId)}/numbers/${seg(number)}/routing`);
  }

  /** `PUT /group/{groupId}/numbers/{number}/routing` */
  setNumberRouting(groupId, number, body) {
    return this.request('PUT', `/group/${seg(groupId)}/numbers/${seg(number)}/routing`, { body });
  }

  /** `POST /group/{groupId}/numbers/{number}/routing/test` */
  testNumberRouting(groupId, number, body = {}) {
    return this.request('POST', `/group/${seg(groupId)}/numbers/${seg(number)}/routing/test`, { body });
  }

  // ------------------------------------------------------------ agents

  /** `POST /group/{groupId}/agent` */
  createAgent(groupId, body) {
    return this.request('POST', `/group/${seg(groupId)}/agent`, { body });
  }

  /** `PATCH /group/{groupId}/agent/{agentId}` */
  updateAgent(groupId, agentId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}/agent/${seg(agentId)}`, { body });
  }

  /** `DELETE /group/{groupId}/agent/{agentId}` */
  async deleteAgent(groupId, agentId) {
    await this.request('DELETE', `/group/${seg(groupId)}/agent/${seg(agentId)}`);
  }

  /** `GET /group/{groupId}/agent/{agentId}/revision` */
  listAgentRevisions(groupId, agentId, query = {}) {
    return this.request('GET', `/group/${seg(groupId)}/agent/${seg(agentId)}/revision`, { query });
  }

  /** `GET /group/{groupId}/voice-model` — voices an agent can use. */
  listVoiceModels(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/voice-model`);
  }

  /** `GET /group/{groupId}/agent/{agentId}/channel` — numbers this agent answers. */
  listAgentChannels(groupId, agentId) {
    return this.request('GET', `/group/${seg(groupId)}/agent/${seg(agentId)}/channel`);
  }

  /** `PUT /group/{groupId}/agent/{agentId}/channel` */
  setAgentChannels(groupId, agentId, body) {
    return this.request('PUT', `/group/${seg(groupId)}/agent/${seg(agentId)}/channel`, { body });
  }

  /** `GET /group/{groupId}/agent/{agentId}/manual` */
  listAgentManuals(groupId, agentId) {
    return this.request('GET', `/group/${seg(groupId)}/agent/${seg(agentId)}/manual`);
  }

  /** `POST /group/{groupId}/agent/{agentId}/manual` */
  createAgentManual(groupId, agentId, body) {
    return this.request('POST', `/group/${seg(groupId)}/agent/${seg(agentId)}/manual`, { body });
  }

  /** `PATCH /group/{groupId}/agent/{agentId}/manual/{manualId}` */
  updateAgentManual(groupId, agentId, manualId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}/agent/${seg(agentId)}/manual/${seg(manualId)}`, { body });
  }

  /** `DELETE /group/{groupId}/agent/{agentId}/manual/{manualId}` */
  async deleteAgentManual(groupId, agentId, manualId) {
    await this.request('DELETE', `/group/${seg(groupId)}/agent/${seg(agentId)}/manual/${seg(manualId)}`);
  }

  /** `GET /group/{groupId}/agent/{agentId}/tool` */
  listAgentTools(groupId, agentId) {
    return this.request('GET', `/group/${seg(groupId)}/agent/${seg(agentId)}/tool`);
  }

  /** `POST /group/{groupId}/agent/{agentId}/tool` */
  createAgentTool(groupId, agentId, body) {
    return this.request('POST', `/group/${seg(groupId)}/agent/${seg(agentId)}/tool`, { body });
  }

  /** `PATCH /group/{groupId}/agent/{agentId}/tool/{toolId}` */
  updateAgentTool(groupId, agentId, toolId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}/agent/${seg(agentId)}/tool/${seg(toolId)}`, { body });
  }

  /** `POST /group/{groupId}/agent/{agentId}/tool/{toolId}/refresh` */
  refreshAgentTool(groupId, agentId, toolId) {
    return this.request('POST', `/group/${seg(groupId)}/agent/${seg(agentId)}/tool/${seg(toolId)}/refresh`);
  }

  /** `POST /group/{groupId}/agent/{agentId}/tool/{toolId}/test` */
  testAgentTool(groupId, agentId, toolId, body = {}) {
    return this.request('POST', `/group/${seg(groupId)}/agent/${seg(agentId)}/tool/${seg(toolId)}/test`, { body });
  }

  /** `DELETE /group/{groupId}/agent/{agentId}/tool/{toolId}` */
  async deleteAgentTool(groupId, agentId, toolId) {
    await this.request('DELETE', `/group/${seg(groupId)}/agent/${seg(agentId)}/tool/${seg(toolId)}`);
  }

  // ------------------------------------------------------------ calls

  /** `POST /group/{groupId}/ai-outbound/calls/{requestId}/recording/stop` */
  stopAiOutboundRecording(groupId, requestId) {
    return this.request('POST', `/group/${seg(groupId)}/ai-outbound/calls/${seg(requestId)}/recording/stop`);
  }

  /** `GET /group/{groupId}/calls/{callId}/events` — timeline of one call. */
  listCallEvents(groupId, callId, query = {}) {
    return this.request('GET', `/group/${seg(groupId)}/calls/${seg(callId)}/events`, { query });
  }

  /** `DELETE /group/{groupId}/call-history/{callHistoryId}` — cannot be undone. */
  async deleteCallHistory(groupId, callHistoryId) {
    await this.request('DELETE', `/group/${seg(groupId)}/call-history/${seg(callHistoryId)}`);
  }

  /** `POST /group/{groupId}/call-history/counterpart-erasure` — erase one caller's records. */
  eraseCounterpartRecords(groupId, body) {
    return this.request('POST', `/group/${seg(groupId)}/call-history/counterpart-erasure`, { body });
  }

  /** `GET /group/{groupId}/call-record-privacy` — recording, masking and retention settings. */
  getCallRecordPrivacy(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/call-record-privacy`);
  }

  /** `PUT /group/{groupId}/call-record-privacy` */
  setCallRecordPrivacy(groupId, body) {
    return this.request('PUT', `/group/${seg(groupId)}/call-record-privacy`, { body });
  }

  /** `GET /group/{groupId}/message-retention` */
  getMessageRetention(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/message-retention`);
  }

  /** `PUT /group/{groupId}/message-retention` */
  setMessageRetention(groupId, body) {
    return this.request('PUT', `/group/${seg(groupId)}/message-retention`, { body });
  }

  // ------------------------------------------------------------ media stream

  /** `POST /group/{groupId}/media-stream/calls` — outbound call whose audio goes to your WebSocket. */
  createMediaStreamCall(groupId, body, opts = {}) {
    // The server requires Idempotency-Key; reuse the same key on retry so the call is not placed twice.
    const headers = { 'Idempotency-Key': opts.idempotencyKey ?? randomUUID() };
    return this.request('POST', `/group/${seg(groupId)}/media-stream/calls`, { body, headers });
  }

  /** `GET /group/{groupId}/media-stream/calls/{callId}` */
  getMediaStreamCall(groupId, callId) {
    return this.request('GET', `/group/${seg(groupId)}/media-stream/calls/${seg(callId)}`);
  }

  /** `POST /group/{groupId}/media-stream/calls/{callId}/termination` */
  terminateMediaStreamCall(groupId, callId) {
    return this.request('POST', `/group/${seg(groupId)}/media-stream/calls/${seg(callId)}/termination`);
  }

  /** `POST /group/{groupId}/media-stream/calls/{callId}/transfer` */
  transferMediaStreamCall(groupId, callId, body) {
    return this.request('POST', `/group/${seg(groupId)}/media-stream/calls/${seg(callId)}/transfer`, { body });
  }

  /** `GET /group/{groupId}/media-stream/inbound` — numbers whose inbound audio is streamed. */
  listMediaStreamInbound(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/media-stream/inbound`);
  }

  /** `PUT /group/{groupId}/media-stream/inbound/{number}` */
  setMediaStreamInbound(groupId, number, body) {
    return this.request('PUT', `/group/${seg(groupId)}/media-stream/inbound/${seg(number)}`, { body });
  }

  /** `DELETE /group/{groupId}/media-stream/inbound/{number}` */
  async deleteMediaStreamInbound(groupId, number) {
    await this.request('DELETE', `/group/${seg(groupId)}/media-stream/inbound/${seg(number)}`);
  }

  // ------------------------------------------------------------ SIP trunks

  /** `GET /group/{groupId}/sip-trunks` */
  listSipTrunks(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/sip-trunks`);
  }

  /** `POST /group/{groupId}/sip-trunks` — the password is shown only in this response. */
  createSipTrunk(groupId, body) {
    return this.request('POST', `/group/${seg(groupId)}/sip-trunks`, { body });
  }

  /** `PATCH /group/{groupId}/sip-trunks/{trunkId}` */
  updateSipTrunk(groupId, trunkId, body) {
    return this.request('PATCH', `/group/${seg(groupId)}/sip-trunks/${seg(trunkId)}`, { body });
  }

  /** `POST /group/{groupId}/sip-trunks/{trunkId}/credential/reissue` — the old password stops working. */
  reissueSipTrunkCredential(groupId, trunkId) {
    return this.request('POST', `/group/${seg(groupId)}/sip-trunks/${seg(trunkId)}/credential/reissue`);
  }

  /** `DELETE /group/{groupId}/sip-trunks/{trunkId}` */
  async deleteSipTrunk(groupId, trunkId) {
    await this.request('DELETE', `/group/${seg(groupId)}/sip-trunks/${seg(trunkId)}`);
  }

  // ------------------------------------------------------------ group webhooks

  /** `GET /group/{groupId}/webhook` — webhooks of one group (project). */
  listGroupWebhooks(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/webhook`);
  }

  /** `PUT /group/{groupId}/webhook` — create or replace the URL of one event type. */
  setGroupWebhook(groupId, body) {
    return this.request('PUT', `/group/${seg(groupId)}/webhook`, { body });
  }

  /** `DELETE /group/{groupId}/webhook/{eventType}` */
  async deleteGroupWebhook(groupId, eventType) {
    await this.request('DELETE', `/group/${seg(groupId)}/webhook/${seg(eventType)}`);
  }

  /** `POST /group/{groupId}/webhook/test` */
  testGroupWebhook(groupId, body) {
    return this.request('POST', `/group/${seg(groupId)}/webhook/test`, { body });
  }

  /** `GET /group/{groupId}/webhook/secret` */
  getGroupWebhookSecret(groupId) {
    return this.request('GET', `/group/${seg(groupId)}/webhook/secret`);
  }

  /** `POST /group/{groupId}/webhook/secret/rotate` */
  rotateGroupWebhookSecret(groupId) {
    return this.request('POST', `/group/${seg(groupId)}/webhook/secret/rotate`);
  }

  // ------------------------------------------------------------ Kakao

  /** `GET /message/kakao/templates` — AlimTalk templates you can send. */
  listKakaoTemplates(query = {}) {
    return this.request('GET', '/message/kakao/templates', { query });
  }

  /** `POST /message/kakao/send` — send an AlimTalk (paid). */
  sendKakaoMessage(body) {
    return this.request('POST', '/message/kakao/send', { body });
  }

  /** `GET /message/kakao/send-result/{chatId}` */
  getKakaoMessageResult(chatId, query = {}) {
    return this.request('GET', `/message/kakao/send-result/${seg(chatId)}`, { query });
  }

  /**
   * `GET /message/kakao/messages` — `{ total, items }`, newest first. Query: `groupId`, `resultStatus`
   * (PENDING | SUCCESS | FAILED), `from` / `to` (ISO 8601), `offset`, `limit` (default 50, max 100).
   */
  listKakaoMessages(query = {}) {
    return this.request('GET', '/message/kakao/messages', { query });
  }

  /**
   * Every AlimTalk send record, newest first, by offset. Without `groupId` every group of the key.
   * @param {{ groupId?: number, resultStatus?: 'PENDING'|'SUCCESS'|'FAILED', from?: string, to?: string, pageSize?: number }} [query]
   */
  iterateKakaoMessages(query = {}) {
    const { pageSize = 100, groupId, resultStatus, from, to } = query;
    return this._pages(new Pager('kakao', { groupId, resultStatus, from, to }, pageSize), '/message/kakao/messages');
  }

  // ------------------------------------------------------------ chat

  /** `GET /chat` — messages of a chat room. */
  listChats(query = {}) {
    return this.request('GET', '/chat', { query });
  }

  /** `POST /chat` */
  sendChat(body) {
    return this.request('POST', '/chat', { body });
  }

  /**
   * `POST /chat/media/upload` — multipart field `files`, 1 to 3 images, 10 MB each (re-encoded as JPEG).
   * Returns `{ urls }` (storage keys) for the chat message's `imageList`.
   * @param {Array<any>} files Blob, bytes, file path or `{ name, data, type? }`
   */
  async uploadChatMedia(files) {
    if (!files?.length || files.length > 3) throw new Error('upload 1 to 3 files');
    const form = new FormData();
    for (const [i, f] of files.entries()) {
      const [blob, name] = await toBlob(f, `image${i + 1}.jpg`);
      form.append('files', blob, name);
    }
    return this.request('POST', '/chat/media/upload', { rawBody: form });
  }

  /** `GET /chat-room` */
  listChatRooms(groupId, query = {}) {
    return this.request('GET', '/chat-room', { query: { groupId, ...query } });
  }

  /** `GET /chat-room/{chatRoomId}` */
  getChatRoom(chatRoomId, query = {}) {
    return this.request('GET', `/chat-room/${seg(chatRoomId)}`, { query });
  }

  /** `POST /chat-room` */
  createChatRoom(body) {
    return this.request('POST', '/chat-room', { body });
  }

  /** `DELETE /chat-room/{chatRoomId}` */
  async deleteChatRoom(chatRoomId) {
    await this.request('DELETE', `/chat-room/${seg(chatRoomId)}`);
  }

  /** `PUT /web-chat/suggestions` */
  setWebChatSuggestions(body) {
    return this.request('PUT', '/web-chat/suggestions', { body });
  }

  // ------------------------------------------------------------ billing

  /** `GET /payment/credit/summary` — remaining credit. */
  getCreditSummary() {
    return this.request('GET', '/payment/credit/summary');
  }

  /** `GET /payment/credit/history` */
  listCreditHistory(query = {}) {
    return this.request('GET', '/payment/credit/history', { query });
  }

  /** `GET /payment/group/{groupId}/usage` — calls, messages and AI usage of one group. */
  getGroupUsage(groupId, query = {}) {
    return this.request('GET', `/payment/group/${seg(groupId)}/usage`, { query });
  }
}

// -------------------------------------------------------------------- webhook verification

/** @param {string|Uint8Array} raw */
const toBuffer = (raw) => (typeof raw === 'string' ? Buffer.from(raw, 'utf8') : Buffer.from(raw));

/**
 * `v1=` + hex(HMAC-SHA256(secret, "<timestamp>.<raw body>")). The secret is the full `whsec_...` string.
 * @param {string} secret
 * @param {string|number} timestamp
 * @param {string|Uint8Array} rawBody
 */
export function computeSignature(secret, timestamp, rawBody) {
  return 'v1=' + createHmac('sha256', secret).update(`${timestamp}.`).update(toBuffer(rawBody)).digest('hex');
}

/**
 * Verify a webhook against the raw request bytes (never re-serialised JSON).
 * `secret` may be an array (new + previous while rotating).
 * @param {{ rawBody: string|Uint8Array, timestamp?: string|null, signature?: string|null, secret: string|string[], toleranceSeconds?: number, now?: number }} p
 * @returns {boolean}
 */
export function verifyWebhookSignature({ rawBody, timestamp, signature, secret, toleranceSeconds = DEFAULT_TOLERANCE_SECONDS, now }) {
  if (!timestamp || !signature) return false;
  const tsStr = String(timestamp).trim();
  if (!/^\d+$/.test(tsStr)) return false;
  const current = now ?? Math.floor(Date.now() / 1000);
  if (Math.abs(current - Number(tsStr)) > toleranceSeconds) return false;
  const given = Buffer.from(String(signature).trim());
  let ok = false;
  for (const s of Array.isArray(secret) ? secret : [secret]) {
    if (!s) continue;
    const expected = Buffer.from(computeSignature(s, tsStr, rawBody));
    if (expected.length === given.length && timingSafeEqual(expected, given)) ok = true;
  }
  return ok;
}

/** @param {any} headers @param {string} name */
function getHeader(headers, name) {
  if (!headers) return undefined;
  if (typeof headers.get === 'function') return headers.get(name) ?? undefined; // fetch Headers
  const lower = name.toLowerCase();
  for (const [k, v] of Object.entries(headers)) if (k.toLowerCase() === lower) return Array.isArray(v) ? v[0] : v;
  return undefined;
}

export class WebhookSignatureError extends Error {
  constructor(message = 'invalid or expired webhook signature') {
    super(message);
    this.name = 'WebhookSignatureError';
  }
}

/**
 * Verify then parse. Throws WebhookSignatureError.
 * @param {string|Uint8Array} rawBody
 * @param {Record<string, any> | Headers} headers node IncomingMessage.headers, fetch Headers, or a plain object
 * @param {string|string[]} secret
 * @param {{ toleranceSeconds?: number, now?: number }} [opts]
 */
export function constructWebhookEvent(rawBody, headers, secret, opts = {}) {
  const ok = verifyWebhookSignature({
    rawBody,
    timestamp: getHeader(headers, TIMESTAMP_HEADER),
    signature: getHeader(headers, SIGNATURE_HEADER),
    secret,
    ...opts,
  });
  if (!ok) throw new WebhookSignatureError();
  return JSON.parse(toBuffer(rawBody).toString('utf8'));
}

// -------------------------------------------------------------------- CALL_INCOMING answers

/** How long KAT Cloud waits for the answer to a `CALL_INCOMING` webhook with `decide: true`. */
export const INCOMING_CALL_TIMEOUT_MS = 5000;

const positiveId = (value, name) => {
  if (!Number.isInteger(value) || value <= 0) throw new Error(`${name} must be a positive integer`);
  return value;
};

function withCommon(answer, { statusCallbackUrl, metadata } = {}) {
  if (statusCallbackUrl !== undefined && statusCallbackUrl !== null) answer.statusCallbackUrl = statusCallbackUrl;
  if (metadata !== undefined && metadata !== null) {
    if (typeof metadata !== 'object' || Array.isArray(metadata)) throw new Error('metadata must be an object');
    if (Buffer.byteLength(JSON.stringify(metadata)) > 4096) throw new Error('metadata must be at most 4 KB as JSON');
    answer.metadata = metadata;
  }
  return answer;
}

/**
 * Bodies to answer a `CALL_INCOMING` webhook whose `data.decide` is true. Reply with HTTP 2xx and one of
 * these as JSON **within 5 seconds** (`INCOMING_CALL_TIMEOUT_MS`). A late, failed or malformed answer, or
 * one that cannot be used right now, sends the call to the number's fallback mode; the caller hears ringing
 * meanwhile and the webhook is not resent. With `decide` false the event is a notice only.
 * Each builder checks what it can locally and throws; the server checks the rest.
 */
export const IncomingCallAnswer = Object.freeze({
  /** An active inbound AI agent of this project (it need not be linked to the number). */
  aiAgent(agentId) {
    return { action: 'ai_agent', agentId: positiveId(agentId, 'agentId') };
  },
  /** The project's SIP trunk, or the given one. */
  sip(trunkId) {
    return trunkId === undefined || trunkId === null ? { action: 'sip' } : { action: 'sip', trunkId: positiveId(trunkId, 'trunkId') };
  },
  /**
   * Your WebSocket (`wss://`, public). `codec` PCMU (default) or PCMA; `metadata` (≤ 4 KB JSON) arrives in the
   * stream's `start` message. Needs the project's media stream feature.
   * @param {string} streamUrl @param {{ codec?: 'PCMU'|'PCMA', statusCallbackUrl?: string, metadata?: Record<string, any> }} [opts]
   */
  stream(streamUrl, opts = {}) {
    if (typeof streamUrl !== 'string' || !streamUrl.startsWith('wss://')) throw new Error('streamUrl must be a wss:// URL');
    const answer = { action: 'stream', streamUrl };
    if (opts.codec !== undefined) {
      if (!['PCMU', 'PCMA'].includes(opts.codec)) throw new Error('codec must be "PCMU" or "PCMA"');
      answer.codec = opts.codec;
    }
    return withCommon(answer, opts);
  },
  /**
   * Ring numbers in order without answering. `targets`: up to 5 of `'01012345678'`, `['01012345678', 20]` or
   * `{ number, timeoutSec }`; `timeoutSec` 5-60 (server default 30), at most 180 in total.
   * @param {Array<string | [string, number] | { number: string, timeoutSec?: number }>} targets
   * @param {{ statusCallbackUrl?: string, metadata?: Record<string, any> }} [opts]
   */
  forward(targets, opts = {}) {
    if (!Array.isArray(targets) || targets.length === 0) throw new Error('targets must be a non-empty array');
    if (targets.length > 5) throw new Error('at most 5 targets');
    let total = 0;
    const out = targets.map((t) => {
      const item = typeof t === 'string' ? { number: t } : Array.isArray(t) ? { number: t[0], timeoutSec: t[1] } : { ...t };
      if (typeof item.number !== 'string' || !item.number.trim()) throw new Error('each target needs a number');
      if (item.timeoutSec === undefined) delete item.timeoutSec;
      else if (!Number.isInteger(item.timeoutSec) || item.timeoutSec < 5 || item.timeoutSec > 60)
        throw new Error('timeoutSec must be an integer 5-60');
      total += item.timeoutSec ?? 30;
      return item;
    });
    if (total > 180) throw new Error('timeoutSec adds up to at most 180');
    return withCommon({ action: 'forward', targets: out }, opts);
  },
  /** People: the number's direct line, staff distribution or ARS (one must be set up). */
  human() {
    return { action: 'human' };
  },
  /** Hang up without answering. `{ busy: true }` sends a busy signal instead of a rejection. */
  reject(opts = {}) {
    return opts.busy ? { action: 'reject', reason: 'busy' } : { action: 'reject' };
  },
});

export default KatClient;
