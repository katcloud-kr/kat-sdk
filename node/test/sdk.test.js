// node --test test/   (built-in runner, no dependencies, uses a fake fetch — no network)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { KatClient, KatError, computeSignature, verifyWebhookSignature, constructWebhookEvent } from '../index.js';

function fakeFetch(...responses) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, ...init });
    const [status, body] = responses.shift() ?? [200, undefined];
    const text = body === undefined ? '' : typeof body === 'string' ? body : JSON.stringify(body);
    return { ok: status >= 200 && status < 300, status, text: async () => text };
  };
  fn.calls = calls;
  return fn;
}

const make = (...r) => {
  const f = fakeFetch(...r);
  return [new KatClient({ apiKey: 'zpa.1.secret', baseUrl: 'https://api.test/', fetch: f }), f];
};

test('auth header and unwrap envelope', async () => {
  const [kat, f] = make([200, { code: '0', message: 'Success', result: [{ id: 1 }] }]);
  assert.deepEqual(await kat.listGroups(), [{ id: 1 }]);
  assert.equal(f.calls[0].url, 'https://api.test/group');
  assert.equal(f.calls[0].headers['x-api-key'], 'zpa.1.secret');
});

test('sendMessage body', async () => {
  const [kat, f] = make([200, { code: '0', message: 'Success', result: 'x'.repeat(32) }]);
  assert.equal(await kat.sendMessage({ to: '01098765432', content: 'hi', from: '07012345678' }), 'x'.repeat(32));
  assert.deepEqual(JSON.parse(f.calls[0].body), { toPhoneNumber: '01098765432', content: 'hi', fromPhoneNumber: '07012345678' });
});

test('call history query', async () => {
  const [kat, f] = make([200, { data: [] }]);
  await kat.listCallHistory({ groupId: 1, updatedAfter: '2026-03-12T00:00:00.000Z', limit: 100 });
  const u = new URL(f.calls[0].url);
  assert.equal(u.pathname, '/call-history');
  assert.equal(u.searchParams.get('groupId'), '1');
  assert.equal(u.searchParams.get('limit'), '100');
});

test('ai outbound idempotency', async () => {
  const [kat, f] = make([200, { requestId: 'r1' }], [200, {}]);
  await kat.createAiOutboundCall(1, { agentId: 9 }, { idempotencyKey: 'k1' });
  assert.equal(f.calls[0].url, 'https://api.test/group/1/ai-outbound/calls');
  assert.equal(f.calls[0].headers['Idempotency-Key'], 'k1');
  await kat.terminateAiOutboundCall(1, 'r1');
  assert.ok(f.calls[1].url.endsWith('/group/1/ai-outbound/calls/r1/termination'));
});

test('KatError from documented error body', async () => {
  const [kat] = make([403, { status: 403, code: 'AU017', message: 'BUSINESS only' }]);
  await assert.rejects(kat.listGroups(), (e) => e instanceof KatError && e.status === 403 && e.code === 'AU017' && e.message === 'BUSINESS only');
});

test('webhook signature', () => {
  const secret = 'whsec_' + 'ab'.repeat(32);
  const body = '{"eventId":"e1","eventType":"INTAKE","data":{}}';
  const ts = '1793512800';
  const expected = 'v1=' + createHmac('sha256', secret).update(`${ts}.${body}`).digest('hex');
  assert.equal(computeSignature(secret, ts, body), expected);
  assert.ok(verifyWebhookSignature({ rawBody: body, timestamp: ts, signature: expected, secret, now: 1793512800 }));
  assert.ok(!verifyWebhookSignature({ rawBody: body + ' ', timestamp: ts, signature: expected, secret, now: 1793512800 }));
  assert.ok(!verifyWebhookSignature({ rawBody: body, timestamp: ts, signature: expected, secret, now: 1793512800 + 301 }));
  assert.ok(verifyWebhookSignature({ rawBody: body, timestamp: ts, signature: expected, secret: ['whsec_new', secret], now: 1793512800 }));
  const ev = constructWebhookEvent(body, { 'x-webhook-timestamp': ts, 'x-webhook-signature': expected }, secret, { now: 1793512800 });
  assert.equal(ev.eventId, 'e1');
});
