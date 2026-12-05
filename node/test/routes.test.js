// Route table test: every 0.2.0 method hits the documented method and path. No network.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { KatClient, KatError } from '../index.js';

function fakeFetch(...responses) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, ...init });
    const [status, body] = responses.shift() ?? [200, undefined];
    const text = body === undefined ? '' : typeof body === 'string' ? body : JSON.stringify(body);
    return { ok: status >= 200 && status < 300, status, text: async () => text, headers: { get: () => null } };
  };
  fn.calls = calls;
  return fn;
}

const make = (...r) => {
  const f = fakeFetch(...r);
  const kat = new KatClient({ apiKey: 'zpa.1.secret', baseUrl: 'https://api.test/', fetch: f });
  const waits = [];
  kat._sleep = async (ms) => void waits.push(ms);
  return [kat, f, waits];
};

// [method, path args, kind (b = body, ob = optional body, q = query), HTTP method, path]
const ROUTES = [
  ['listPlans', [], '', 'GET', '/group/plans'],
  ['getGroup', [7], '', 'GET', '/group/7'],
  ['updateGroup', [7], 'b', 'PATCH', '/group/7'],
  ['getAiUsage', [7], 'q', 'GET', '/group/7/ai-usage'],
  ['getCallForward', [7], '', 'GET', '/group/7/call-forward'],
  ['updateCallForward', [7], 'b', 'PATCH', '/group/7/call-forward'],
  ['addMember', [7], 'b', 'POST', '/group/7/member'],
  ['removeMember', [7, 8], '', 'DELETE', '/group/7/member/8'],
  ['updateMemberCallReceive', [7, 8], 'b', 'PATCH', '/group/7/member/8/call-receive'],
  ['getBudget', [7], '', 'GET', '/group/7/budget'],
  ['setBudget', [7], 'b', 'PUT', '/group/7/budget'],
  ['getCallAnnouncement', [7], '', 'GET', '/group/7/call-announcement'],
  ['setCallAnnouncement', [7], 'b', 'PUT', '/group/7/call-announcement'],
  ['deleteCallAnnouncementAudio', [7], '', 'DELETE', '/group/7/call-announcement/audio'],
  ['getNumberQuote', [7], 'q', 'GET', '/group/7/numbers/quote'],
  ['addNumber', [7], 'ob', 'POST', '/group/7/numbers'],
  ['releaseNumber', [7, '07012345678'], '', 'DELETE', '/group/7/numbers/07012345678'],
  ['getNumberRouting', [7, '07012345678'], '', 'GET', '/group/7/numbers/07012345678/routing'],
  ['setNumberRouting', [7, '07012345678'], 'b', 'PUT', '/group/7/numbers/07012345678/routing'],
  ['testNumberRouting', [7, '07012345678'], 'ob', 'POST', '/group/7/numbers/07012345678/routing/test'],
  ['createAgent', [7], 'b', 'POST', '/group/7/agent'],
  ['updateAgent', [7, 3], 'b', 'PATCH', '/group/7/agent/3'],
  ['deleteAgent', [7, 3], '', 'DELETE', '/group/7/agent/3'],
  ['listAgentRevisions', [7, 3], 'q', 'GET', '/group/7/agent/3/revision'],
  ['listVoiceModels', [7], '', 'GET', '/group/7/voice-model'],
  ['listAgentChannels', [7, 3], '', 'GET', '/group/7/agent/3/channel'],
  ['setAgentChannels', [7, 3], 'b', 'PUT', '/group/7/agent/3/channel'],
  ['listAgentManuals', [7, 3], '', 'GET', '/group/7/agent/3/manual'],
  ['createAgentManual', [7, 3], 'b', 'POST', '/group/7/agent/3/manual'],
  ['updateAgentManual', [7, 3, 4], 'b', 'PATCH', '/group/7/agent/3/manual/4'],
  ['deleteAgentManual', [7, 3, 4], '', 'DELETE', '/group/7/agent/3/manual/4'],
  ['listAgentTools', [7, 3], '', 'GET', '/group/7/agent/3/tool'],
  ['createAgentTool', [7, 3], 'b', 'POST', '/group/7/agent/3/tool'],
  ['updateAgentTool', [7, 3, 5], 'b', 'PATCH', '/group/7/agent/3/tool/5'],
  ['refreshAgentTool', [7, 3, 5], '', 'POST', '/group/7/agent/3/tool/5/refresh'],
  ['testAgentTool', [7, 3, 5], 'ob', 'POST', '/group/7/agent/3/tool/5/test'],
  ['deleteAgentTool', [7, 3, 5], '', 'DELETE', '/group/7/agent/3/tool/5'],
  ['stopAiOutboundRecording', [7, 'req-1'], '', 'POST', '/group/7/ai-outbound/calls/req-1/recording/stop'],
  ['listCallEvents', [7, 'call-1'], 'q', 'GET', '/group/7/calls/call-1/events'],
  ['deleteCallHistory', [7, 'h-1'], '', 'DELETE', '/group/7/call-history/h-1'],
  ['eraseCounterpartRecords', [7], 'b', 'POST', '/group/7/call-history/counterpart-erasure'],
  ['getCallRecordPrivacy', [7], '', 'GET', '/group/7/call-record-privacy'],
  ['setCallRecordPrivacy', [7], 'b', 'PUT', '/group/7/call-record-privacy'],
  ['getMessageRetention', [7], '', 'GET', '/group/7/message-retention'],
  ['setMessageRetention', [7], 'b', 'PUT', '/group/7/message-retention'],
  ['createMediaStreamCall', [7], 'b', 'POST', '/group/7/media-stream/calls'],
  ['getMediaStreamCall', [7, 'call-1'], '', 'GET', '/group/7/media-stream/calls/call-1'],
  ['terminateMediaStreamCall', [7, 'call-1'], '', 'POST', '/group/7/media-stream/calls/call-1/termination'],
  ['transferMediaStreamCall', [7, 'call-1'], 'b', 'POST', '/group/7/media-stream/calls/call-1/transfer'],
  ['listMediaStreamInbound', [7], '', 'GET', '/group/7/media-stream/inbound'],
  ['setMediaStreamInbound', [7, '07012345678'], 'b', 'PUT', '/group/7/media-stream/inbound/07012345678'],
  ['deleteMediaStreamInbound', [7, '07012345678'], '', 'DELETE', '/group/7/media-stream/inbound/07012345678'],
  ['listSipTrunks', [7], '', 'GET', '/group/7/sip-trunks'],
  ['createSipTrunk', [7], 'b', 'POST', '/group/7/sip-trunks'],
  ['updateSipTrunk', [7, 6], 'b', 'PATCH', '/group/7/sip-trunks/6'],
  ['reissueSipTrunkCredential', [7, 6], '', 'POST', '/group/7/sip-trunks/6/credential/reissue'],
  ['deleteSipTrunk', [7, 6], '', 'DELETE', '/group/7/sip-trunks/6'],
  ['listGroupWebhooks', [7], '', 'GET', '/group/7/webhook'],
  ['setGroupWebhook', [7], 'b', 'PUT', '/group/7/webhook'],
  ['deleteGroupWebhook', [7, 'CALL_COMPLETED'], '', 'DELETE', '/group/7/webhook/CALL_COMPLETED'],
  ['testGroupWebhook', [7], 'b', 'POST', '/group/7/webhook/test'],
  ['getGroupWebhookSecret', [7], '', 'GET', '/group/7/webhook/secret'],
  ['rotateGroupWebhookSecret', [7], '', 'POST', '/group/7/webhook/secret/rotate'],
  ['listKakaoTemplates', [], 'q', 'GET', '/message/kakao/templates'],
  ['sendKakaoMessage', [], 'b', 'POST', '/message/kakao/send'],
  ['getKakaoMessageResult', ['c1'], 'q', 'GET', '/message/kakao/send-result/c1'],
  ['listKakaoMessages', [], 'q', 'GET', '/message/kakao/messages'],
  ['listChats', [], 'q', 'GET', '/chat'],
  ['sendChat', [], 'b', 'POST', '/chat'],
  ['listChatRooms', [7], 'q', 'GET', '/chat-room'],
  ['getChatRoom', [9], 'q', 'GET', '/chat-room/9'],
  ['createChatRoom', [], 'b', 'POST', '/chat-room'],
  ['deleteChatRoom', [9], '', 'DELETE', '/chat-room/9'],
  ['setWebChatSuggestions', [], 'b', 'PUT', '/web-chat/suggestions'],
  ['getCreditSummary', [], '', 'GET', '/payment/credit/summary'],
  ['listCreditHistory', [], 'q', 'GET', '/payment/credit/history'],
  ['getGroupUsage', [7], 'q', 'GET', '/payment/group/7/usage'],
];

test('every 0.2.0 route', async () => {
  assert.equal(ROUTES.length, 77);
  for (const [name, args, kind, http, path] of ROUTES) {
    const [kat, f] = make([200, { code: '0', message: 'Success', result: { ok: true } }]);
    const extra = kind === 'b' || kind === 'ob' ? [{ a: 1 }] : kind === 'q' ? [{ page: 2 }] : [];
    const out = await kat[name](...args, ...extra);
    const call = f.calls[0];
    assert.equal(call.method, http, name);
    assert.equal(call.url.split('?')[0], 'https://api.test' + path, name);
    if (kind === 'b' || kind === 'ob') assert.equal(call.body, '{"a":1}', name);
    if (kind === 'q') assert.ok(call.url.split('?')[1].split('&').includes('page=2'), name);
    if (name === 'addNumber' || name === 'createMediaStreamCall') assert.ok(call.headers['Idempotency-Key'], name);
    if (name === 'listChatRooms') assert.ok(call.url.includes('groupId=7'), name);
    if (http === 'DELETE' && name !== 'deleteCallAnnouncementAudio') assert.equal(out, undefined, name);
    else assert.deepEqual(out, { ok: true }, name);
  }
});

test('GET retries 503 then succeeds', async () => {
  const [kat, f, waits] = make([503, 'busy'], [200, [{ id: 1 }]]);
  assert.deepEqual(await kat.listGroups(), [{ id: 1 }]);
  assert.equal(f.calls.length, 2);
  assert.deepEqual(waits, [500]);
});

test('POST is not retried on 503 but is on 429', async () => {
  const [kat, f] = make([503, 'busy'], [200, 'c1']);
  await assert.rejects(() => kat.sendMessage({ to: '01012345678', content: 'hi', from: '07012345678' }), KatError);
  assert.equal(f.calls.length, 1);

  const [kat2, f2] = make([429, { message: 'slow down' }], [200, 'c1']);
  assert.equal(await kat2.sendMessage({ to: '01012345678', content: 'hi', from: '07012345678' }), 'c1');
  assert.equal(f2.calls.length, 2);
});

test('gives up after maxRetries', async () => {
  const [kat, f, waits] = make([503, 'x'], [503, 'x'], [503, 'x'], [200, []]);
  await assert.rejects(() => kat.listGroups(), (e) => e instanceof KatError && e.status === 503);
  assert.equal(f.calls.length, 3);
  assert.deepEqual(waits, [500, 1000]);
});
