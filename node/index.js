// KAT Cloud (한국에이아이통신) Node SDK — zero dependencies, Node 18+ (global fetch).
// Docs: https://katcloud.kr/docs/api
// Endpoints come only from the KAT Cloud API doc and the Studio API doc. Where a
// request/response body is not documented the method takes/returns a plain object
// (marked TODO) instead of guessing field names.

import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';

export const VERSION = '0.1.1';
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

export class KatClient {
  /**
   * @param {{ apiKey?: string, baseUrl?: string, timeoutMs?: number, fetch?: typeof fetch }} [options]
   */
  constructor(options = {}) {
    const env = typeof process !== 'undefined' ? process.env : {};
    const apiKey = options.apiKey ?? env.KATCLOUD_API_KEY ?? env.KAT_API_KEY;
    if (!apiKey) throw new Error('apiKey is required (or set KATCLOUD_API_KEY or KAT_API_KEY)');
    this.apiKey = apiKey;
    this.baseUrl = (options.baseUrl ?? env.KATCLOUD_BASE_URL ?? DEFAULT_BASE_URL).replace(/\/+$/, '');
    this.timeoutMs = options.timeoutMs ?? 30_000;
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
    let url = this.baseUrl + path;
    if (opts.query) {
      const qs = new URLSearchParams();
      for (const [k, v] of Object.entries(clean(opts.query))) qs.append(k, String(v));
      const s = qs.toString();
      if (s) url += '?' + s;
    }
    /** @type {Record<string, string>} */
    const headers = {
      'x-api-key': this.apiKey,
      accept: 'application/json',
      'user-agent': `katcloud-node/${VERSION}`,
    };
    let body = opts.rawBody;
    if (opts.body !== undefined && opts.rawBody === undefined) {
      body = JSON.stringify(opts.body);
      headers['content-type'] = 'application/json';
    }
    Object.assign(headers, opts.headers ?? {});

    let res;
    try {
      res = await this._fetch(url, { method, headers, body, signal: AbortSignal.timeout(this.timeoutMs) });
    } catch (err) {
      throw new KatError(0, 'NETWORK_ERROR', `${method} ${url} failed: ${err?.message ?? err}`);
    }
    const text = await res.text();
    let parsed;
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = text;
      }
    }
    if (!res.ok) throw KatError.fromResponse(res.status, parsed);
    return unwrap(parsed);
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
   * `GET /call-history`. For polling pass `updatedAfter` and feed the last item's `updatedAt` back.
   * @param {{ groupId: number, channelId?: number, phoneNumber?: string, keyword?: string, updatedAfter?: string, offset?: number, limit?: number }} params
   */
  listCallHistory(params) {
    return this.request('GET', '/call-history', { query: params });
  }

  /** `GET /call-history/{callHistoryId}?groupId=` */
  getCallHistory(callHistoryId, groupId) {
    return this.request('GET', `/call-history/${seg(callHistoryId)}`, { query: { groupId } });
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
   * `GET /group/{groupId}/ai-outbound/calls?cursor=&limit=`. TODO: response shape undocumented; raw JSON.
   * @param {number} groupId
   * @param {{ cursor?: string, limit?: number }} [page]
   */
  listAiOutboundCalls(groupId, page = {}) {
    return this.request('GET', `/group/${seg(groupId)}/ai-outbound/calls`, { query: page });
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

export default KatClient;
