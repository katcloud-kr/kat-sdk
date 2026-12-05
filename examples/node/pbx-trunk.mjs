// 내 Asterisk · FreeSWITCH 교환기를 KAT Cloud 070 번호에 SIP 트렁크로 잇기
//   KATCLOUD_API_KEY=zpa...
//
//   node examples/node/pbx-trunk.mjs asterisk   <groupId> 07012345678 --public-ip 203.0.113.7
//   node examples/node/pbx-trunk.mjs freeswitch <groupId> 07012345678 --public-ip 203.0.113.7 \
//       --peer-host pbx.example.com [--peer-transport TLS|TCP|UDP] [--peer-port 5081] [--extension 1000] \
//       [--out kat-pbx] [--reissue]
//   node examples/node/pbx-trunk.mjs render asterisk|freeswitch [--out kat-pbx]   # 서버에 묻지 않고 틀만 채움
//
// - 거는 전화: 내 교환기(--public-ip 에서 나감) -> KAT Cloud(pbx.zerocall.kr, TLS 5061) -> 상대 전화.
//   트렁크의 허용 IP 에 --public-ip 를 넣고, 받은 계정·비밀번호를 설정 파일에 채웁니다.
// - 받는 전화(--peer-host 를 줄 때): KAT 번호로 걸려 온 전화 -> KAT Cloud -> 내 교환기(--peer-host).
//   그 번호의 받는 곳을 「SIP 트렁크」로 정합니다.
// - 설정 파일은 examples/pbx/<asterisk|freeswitch> 의 틀을 채워 --out 에 씁니다. 비밀번호는 화면에 찍지 않고
//   파일에만 씁니다. 트렁크가 이미 있으면 비밀번호는 만들 때만 보이므로 --reissue 로 새로 받습니다(옛 비밀번호는 바로 무효).
//
// 확인한 것과 가정한 것은 examples/pbx/README.md 에 적었습니다.
import { chmodSync, mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { KatClient, KatError } from '../../node/index.js';

const TEMPLATES = join(dirname(fileURLToPath(import.meta.url)), '..', 'pbx');
// 받는 전화를 받을 내 교환기 포트의 기본값 (Asterisk 는 pjsip.conf 의 transport, FreeSWITCH 는 external 프로필)
const DEFAULT_PEER_PORT = {
  asterisk: { TLS: 5061, TCP: 5060, UDP: 5060 },
  freeswitch: { TLS: 5081, TCP: 5080, UDP: 5080 },
};
const NAMES = { asterisk: 'Asterisk', freeswitch: 'FreeSWITCH' };

function files(dir) {
  return readdirSync(dir)
    .sort()
    .flatMap((name) => {
      const path = join(dir, name);
      return statSync(path).isDirectory() ? files(path) : [path];
    });
}

/** examples/pbx/<kind> 의 틀을 values 로 채워 out 에 씁니다. 쓴 파일 목록을 돌려줍니다. */
function render(kind, out, values) {
  const src = join(TEMPLATES, kind);
  return files(src).map((path) => {
    const original = readFileSync(path, 'utf8');
    let text = original;
    for (const [key, value] of Object.entries(values)) text = text.replaceAll(key, value);
    const target = join(out, relative(src, path));
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, text);
    if (original.includes('__SIP_PASSWORD__')) chmodSync(target, 0o600); // 비밀번호가 든 파일은 나만 읽게
    return target;
  });
}

async function connect(kind, groupId, number, opts) {
  const kat = new KatClient();
  const cidr = opts['public-ip'].includes('/') ? opts['public-ip'] : `${opts['public-ip']}/32`;
  const body = { allowedCidrs: [cidr] };
  if (opts['peer-host']) {
    const transport = opts['peer-transport'].toUpperCase();
    Object.assign(body, {
      peerHost: opts['peer-host'],
      peerTransport: transport,
      peerPort: Number(opts['peer-port'] ?? DEFAULT_PEER_PORT[kind][transport]),
    });
  }

  const trunks = await kat.listSipTrunks(groupId);
  const existing = trunks[0]; // 프로젝트당 1개
  let username;
  let password;
  if (existing) {
    await kat.updateSipTrunk(groupId, existing.id, body);
    username = existing.sipUsername;
    console.log('KAT SIP 트렁크 고침:', existing.id);
    if (opts.reissue) {
      const cred = await kat.reissueSipTrunkCredential(groupId, existing.id);
      ({ sipUsername: username, sipPassword: password } = cred);
      console.log('비밀번호를 새로 받았습니다(옛 비밀번호는 이제 무효)');
    }
  } else {
    const created = await kat.createSipTrunk(groupId, { name: NAMES[kind], ...body });
    ({ sipUsername: username, sipPassword: password } = created);
    console.log('KAT SIP 트렁크 만듦:', created.id);
  }

  const values = { __KAT_NUMBER__: number, __EXTENSION__: opts.extension };
  if (username) values.__SIP_USERNAME__ = username;
  if (password) values.__SIP_PASSWORD__ = password;
  for (const path of render(kind, opts.out, values)) console.log('설정 파일:', path);
  if (!password) {
    console.log('비밀번호 칸(__SIP_PASSWORD__)은 비워 두었습니다. 알고 있으면 직접 넣고, 모르면 --reissue 로 새로 받습니다.');
  }

  if (opts['peer-host']) {
    try {
      await kat.setNumberRouting(groupId, number, { mode: 'SIP' });
      console.log(number, '-> SIP 트렁크 ->', opts['peer-host']);
    } catch (e) {
      if (!(e instanceof KatError)) throw e;
      console.log('번호별 받는 곳을 저장하지 못했습니다:', e.status, e.code, e.message);
      console.log('콘솔 전화번호 > 번호 상세 > 받는 곳 에서 「SIP 트렁크」를 고르거나, 트렁크의 inboundEnabled 를 켜면');
      console.log('받는 곳을 정하지 않은 번호가 모두 이 트렁크로 갑니다.');
    }
  }
}

const { values: opts, positionals: args } = parseArgs({
  allowPositionals: true,
  options: {
    'public-ip': { type: 'string' },
    'peer-host': { type: 'string' },
    'peer-transport': { type: 'string', default: 'TLS' },
    'peer-port': { type: 'string' },
    extension: { type: 'string', default: '1000' },
    out: { type: 'string', default: 'kat-pbx' },
    reissue: { type: 'boolean', default: false },
  },
});

const usage = () => {
  console.error(readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\nimport ')[0]);
  process.exit(1);
};

if (args[0] === 'render' && NAMES[args[1]]) {
  const sample = {
    __SIP_USERNAME__: 'tk_example',
    __SIP_PASSWORD__: 'example-password',
    __KAT_NUMBER__: '07012345678',
    __EXTENSION__: '1000',
  };
  for (const path of render(args[1], opts.out, sample)) console.log('설정 파일:', path);
} else if (args.length === 3 && NAMES[args[0]] && opts['public-ip']) {
  try {
    await connect(args[0], Number(args[1]), args[2], opts);
  } catch (e) {
    if (!(e instanceof KatError)) throw e;
    console.error(`${e.status} ${e.code}: ${e.message}`, e.errors ?? '');
    process.exit(1);
  }
} else {
  usage();
}
