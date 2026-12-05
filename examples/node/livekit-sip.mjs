// KAT Cloud 070 번호를 LiveKit Agents 앱에 SIP 로 잇기
//   npm install livekit-server-sdk @livekit/protocol   # 이 예제만 씁니다. @katcloud/sdk 는 의존성이 없습니다
//   KATCLOUD_API_KEY=zpa... LIVEKIT_URL=wss://<project>.livekit.cloud LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=...
//   LIVEKIT_SIP_HOST=<subdomain>.sip.livekit.cloud   # LiveKit 프로젝트 설정의 SIP URI 에서 sip: 를 뺀 값
//   LIVEKIT_AGENT_NAME=my-agent                      # 에이전트를 agent_name 으로 띄웠다면
//
//   node examples/node/livekit-sip.mjs inbound  <groupId> 07012345678
//   node examples/node/livekit-sip.mjs outbound <groupId> 07012345678 [--reissue]
//   node examples/node/livekit-sip.mjs call     <LiveKit 발신 트렁크 ID> 01012345678
//
// - inbound: KAT 번호로 걸려 온 전화 -> KAT SIP 트렁크(상대 SIP 서버 = LiveKit) -> LiveKit 수신 트렁크
//   -> 디스패치 규칙(통화마다 방 하나, 에이전트 배정).
// - outbound: LiveKit 발신 트렁크가 KAT Cloud(pbx.zerocall.kr, TLS)에 KAT 트렁크 계정으로 겁니다.
// - call: LiveKit 이 그 발신 트렁크로 전화를 걸어 방에 넣고, 에이전트를 같은 방에 배정합니다.
//
// 실제 설정을 만들고, call 은 실제 전화를 걸어 요금이 생길 수 있습니다. 키와 비밀번호는 화면에 찍지 않습니다.
// 확인한 것과 가정한 것은 node/README.md 의 "LiveKit 에 잇기" 에 적었습니다.
import { randomBytes } from 'node:crypto';
import { KatClient, KatError } from '../../node/index.js';

let lk;
let protocol;
try {
  lk = await import('livekit-server-sdk');
  protocol = await import('@livekit/protocol');
} catch {
  console.error('npm install livekit-server-sdk @livekit/protocol 를 먼저 하세요');
  process.exit(1);
}
const { AgentDispatchClient, RoomAgentDispatch, RoomConfiguration, SipClient } = lk;
const { SIPTransport } = protocol;

const KAT_SIP_HOST = 'pbx.zerocall.kr'; // KAT Cloud 문서: 내 SIP 서버가 KAT Cloud 로 걸 때 TLS 5061
const PEER_TRANSPORT = process.env.KAT_PEER_TRANSPORT ?? 'TCP'; // KAT -> LiveKit 수신: TLS·TCP·UDP
const PEER_PORT = Number(process.env.KAT_PEER_PORT ?? 5060);
// KAT 트렁크는 허용 IP 가 하나 이상 있어야 만들어집니다. LiveKit Cloud 의 SIP 고정 IP 대역
// (https://docs.livekit.io/deploy/admin/regions/endpoints.md 「Static IPs」). 직접 운영하는 LiveKit 이면
// KAT_ALLOWED_CIDRS 에 쉼표로 적습니다
const ALLOWED_CIDRS = (process.env.KAT_ALLOWED_CIDRS ?? '143.223.88.0/21,161.115.160.0/19,153.57.128.0/18').split(',');

const { LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, LIVEKIT_AGENT_NAME: agent } = process.env;
const sip = () => new SipClient(LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET);

/** 07012345678 -> +827012345678 (이미 + 로 시작하면 그대로). */
const e164 = (number) => {
  const digits = number.replace(/-/g, '').trim();
  return digits.startsWith('+') ? digits : `+82${digits.replace(/^0+/, '')}`;
};

const katTrunk = async (kat, groupId) => (await kat.listSipTrunks(groupId))[0]; // 프로젝트당 1개

async function inbound(groupId, number) {
  const host = process.env.LIVEKIT_SIP_HOST;
  if (!host) throw new Error('LIVEKIT_SIP_HOST 가 필요합니다');
  const username = `kat-${randomBytes(4).toString('hex')}`;
  const password = randomBytes(18).toString('base64url');
  const kat = new KatClient();

  const trunk = await sip().createSipInboundTrunk(`KAT Cloud ${number}`, [e164(number)], {
    authUsername: username, // KAT 은 요청 URI 에 +8270... 꼴 착신번호를 넣습니다
    authPassword: password,
  });
  console.log('LiveKit 수신 트렁크:', trunk.sipTrunkId);
  const rule = await sip().createSipDispatchRule(
    { type: 'individual', roomPrefix: 'kat-' },
    {
      name: `KAT Cloud ${number}`,
      trunkIds: [trunk.sipTrunkId],
      // 통화마다 생기는 방에 이 이름으로 띄운 에이전트를 배정
      ...(agent ? { roomConfig: new RoomConfiguration({ agents: [new RoomAgentDispatch({ agentName: agent })] }) } : {}),
    },
  );
  console.log('LiveKit 디스패치 규칙:', rule.sipDispatchRuleId);

  const peer = { peerHost: host, peerPort: PEER_PORT, peerTransport: PEER_TRANSPORT, peerAuthUsername: username, peerAuthPassword: password };
  const existing = await katTrunk(kat, groupId);
  if (existing) {
    await kat.updateSipTrunk(groupId, existing.id, peer);
    console.log('KAT SIP 트렁크 고침:', existing.id);
  } else {
    const created = await kat.createSipTrunk(groupId, { name: 'LiveKit', allowedCidrs: ALLOWED_CIDRS, ...peer });
    console.log('KAT SIP 트렁크 만듦:', created.id, '(발신 계정이 필요하면 outbound --reissue)');
  }
  try {
    await kat.setNumberRouting(groupId, number, { mode: 'SIP' });
    console.log(number, '-> SIP 트렁크 -> LiveKit');
  } catch (err) {
    if (!(err instanceof KatError)) throw err;
    console.log('번호별 받는 곳을 저장하지 못했습니다:', err.status, err.code, err.message);
    console.log('콘솔 전화번호 > 번호 상세 > 받는 곳 에서 「SIP 트렁크」를 고르거나, 트렁크의 inboundEnabled 를 켜면');
    console.log('받는 곳을 정하지 않은 번호가 모두 이 트렁크로 갑니다.');
  }
}

async function outbound(groupId, number, reissue) {
  const kat = new KatClient();
  const existing = await katTrunk(kat, groupId);
  if (existing && !reissue) {
    throw new Error('이 프로젝트에 KAT SIP 트렁크가 이미 있습니다. 비밀번호는 만들 때만 보이므로 --reissue 로 새로 받으세요(옛 비밀번호는 바로 무효).');
  }
  const cred = existing
    ? await kat.reissueSipTrunkCredential(groupId, existing.id)
    : await kat.createSipTrunk(groupId, { name: 'LiveKit', allowedCidrs: ALLOWED_CIDRS });
  const trunk = await sip().createSipOutboundTrunk(`KAT Cloud ${number}`, KAT_SIP_HOST, [e164(number)], {
    transport: SIPTransport.SIP_TRANSPORT_TLS,
    authUsername: cred.sipUsername,
    authPassword: cred.sipPassword,
  });
  console.log('LiveKit 발신 트렁크:', trunk.sipTrunkId, `(KAT 계정: ${cred.sipUsername})`);
}

async function call(trunkId, to) {
  const room = `kat-out-${randomBytes(4).toString('hex')}`;
  if (agent) {
    // 에이전트를 먼저 방에 배정
    await new AgentDispatchClient(LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET).createDispatch(room, agent);
  }
  // 0 으로 시작하는 꼴과 +82 꼴 모두 KAT 이 받습니다
  const joined = await sip().createSipParticipant(trunkId, to, room, { participantIdentity: 'phone', waitUntilAnswered: true });
  console.log('받았습니다:', room, joined.sipCallId);
}

const flags = process.argv.slice(2).filter((a) => a.startsWith('--'));
const [command, a, b] = process.argv.slice(2).filter((a) => !a.startsWith('--'));
try {
  if (command === 'inbound' && b) await inbound(Number(a), b);
  else if (command === 'outbound' && b) await outbound(Number(a), b, flags.includes('--reissue'));
  else if (command === 'call' && b) await call(a, b);
  else {
    console.error('사용법: node livekit-sip.mjs inbound|outbound <groupId> <070번호> | call <트렁크 ID> <받는 번호>');
    process.exitCode = 1;
  }
} catch (err) {
  if (err instanceof KatError) console.error(err.status, err.code, err.message, err.errors);
  else console.error(err.message);
  process.exitCode = 1;
}
