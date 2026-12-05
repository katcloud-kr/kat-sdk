#!/usr/bin/env node
// kat — KAT Cloud CLI. Zero dependencies; built on @katcloud/sdk.
import { parseArgs } from 'node:util';
import { readFileSync, writeFileSync, mkdirSync, existsSync, rmSync, chmodSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { createInterface } from 'node:readline/promises';
// Uses the published SDK; inside this repo the npm workspace links it to ../node.
import { KatClient, KatError, verifyWebhookSignature, DEFAULT_BASE_URL } from '@katcloud/sdk';

const CONFIG_DIR = process.env.KATCLOUD_CONFIG_DIR ?? join(homedir(), '.katcloud');
const CONFIG_FILE = join(CONFIG_DIR, 'config.json');

const HELP = `kat — KAT Cloud CLI (https://katcloud.kr/docs/api)

사용법:
  kat login [--api-key <키>] [--base-url <url>] [--no-verify]
  kat logout
  kat whoami                                   API 키 확인 (GET /auth-check)

  kat numbers list [--group <id>]              그룹·번호 목록 (--group 이면 그 그룹의 번호들)
  kat numbers available                        발급 가능 번호 확인
  kat numbers create [--title <이름>] [--number <번호>] [--plan BASIC|BUSINESS|PRO|ECHO]

  kat sms send --from <발신번호> --to <수신번호> --text <내용> [--subject <제목>] [--image <key>...]
  kat sms result <chatId>

  kat calls list --group <id> [--limit N] [--offset N] [--updated-after ISO] [--phone N] [--keyword K] [--channel id]
  kat calls get <callHistoryId> --group <id> [--tracks]
  kat calls transcript <callHistoryId> --group <id>       대화 내용 (--json 이면 JSON)
  kat calls recording <callHistoryId> --group <id> -o <파일.wav> [--track mixed|customer|agent] [--source auto|ai|direct]

  kat call ai --group <id> --data '<JSON>' | --data-file <path> [--idempotency-key <키>]
  kat call ai status <requestId> --group <id>
  kat call ai list --group <id> [--cursor C] [--limit N]
  kat call ai cancel <requestId> --group <id>
  kat agents list --group <id> [--direction INBOUND|OUTBOUND] [--status ACTIVE|DISABLED]

  kat webhook verify --secret <whsec_...> --timestamp <초> --signature <v1=...> (--body-file <path> | stdin)
  kat webhook list | secret

공통 옵션: --api-key, --base-url, --json(기본 출력이 JSON)
환경 변수: KATCLOUD_API_KEY, KATCLOUD_BASE_URL, KATCLOUD_CONFIG_DIR
설정 파일: ${CONFIG_FILE}`;

const OPTIONS = {
  'api-key': { type: 'string' },
  'base-url': { type: 'string' },
  'no-verify': { type: 'boolean' },
  json: { type: 'boolean' },
  help: { type: 'boolean', short: 'h' },
  group: { type: 'string', short: 'g' },
  title: { type: 'string' },
  number: { type: 'string' },
  plan: { type: 'string' },
  from: { type: 'string' },
  to: { type: 'string' },
  text: { type: 'string' },
  subject: { type: 'string' },
  image: { type: 'string', multiple: true },
  limit: { type: 'string' },
  offset: { type: 'string' },
  cursor: { type: 'string' },
  'updated-after': { type: 'string' },
  phone: { type: 'string' },
  keyword: { type: 'string' },
  channel: { type: 'string' },
  direction: { type: 'string' },
  status: { type: 'string' },
  data: { type: 'string' },
  'data-file': { type: 'string' },
  'idempotency-key': { type: 'string' },
  secret: { type: 'string', multiple: true },
  timestamp: { type: 'string' },
  signature: { type: 'string' },
  'body-file': { type: 'string' },
  output: { type: 'string', short: 'o' },
  track: { type: 'string' },
  source: { type: 'string' },
  tracks: { type: 'boolean' },
};

class UsageError extends Error {}

function loadConfig() {
  if (!existsSync(CONFIG_FILE)) return {};
  try {
    return JSON.parse(readFileSync(CONFIG_FILE, 'utf8'));
  } catch {
    return {};
  }
}

function saveConfig(cfg) {
  mkdirSync(CONFIG_DIR, { recursive: true, mode: 0o700 });
  writeFileSync(CONFIG_FILE, JSON.stringify(cfg, null, 2) + '\n', { mode: 0o600 });
  try {
    chmodSync(CONFIG_FILE, 0o600); // no-op on Windows
  } catch {}
}

function client(values) {
  const cfg = loadConfig();
  const apiKey = values['api-key'] ?? process.env.KATCLOUD_API_KEY ?? process.env.KAT_API_KEY ?? cfg.apiKey;
  if (!apiKey) throw new UsageError('API 키가 없습니다. 먼저 `kat login` 을 실행하거나 KATCLOUD_API_KEY 를 설정하세요.');
  const baseUrl = values['base-url'] ?? process.env.KATCLOUD_BASE_URL ?? cfg.baseUrl ?? DEFAULT_BASE_URL;
  return new KatClient({ apiKey, baseUrl });
}

const print = (v) => process.stdout.write((v === undefined ? 'OK' : JSON.stringify(v, null, 2)) + '\n');

function need(values, name) {
  if (values[name] === undefined || values[name] === '') throw new UsageError(`--${name} 이(가) 필요합니다.`);
  return values[name];
}

function int(v, name) {
  if (v === undefined) return undefined;
  const n = Number(v);
  if (!Number.isInteger(n)) throw new UsageError(`--${name} 은(는) 정수여야 합니다: ${v}`);
  return n;
}

function arg(positionals, i, label) {
  if (!positionals[i]) throw new UsageError(`${label} 이(가) 필요합니다.`);
  return positionals[i];
}

async function readStdin() {
  const chunks = [];
  for await (const c of process.stdin) chunks.push(c);
  return Buffer.concat(chunks);
}

async function login(values) {
  let apiKey = values['api-key'];
  if (!apiKey) {
    const rl = createInterface({ input: process.stdin, output: process.stderr });
    apiKey = (await rl.question('KAT Cloud API 키 (zpa.…): ')).trim();
    rl.close();
  }
  if (!apiKey) throw new UsageError('API 키가 비어 있습니다.');
  const cfg = { ...loadConfig(), apiKey };
  if (values['base-url']) cfg.baseUrl = values['base-url'];
  if (!values['no-verify']) {
    const info = await new KatClient({ apiKey, baseUrl: cfg.baseUrl }).authCheck();
    process.stderr.write(`확인됨: ${info?.name ?? ''} (groups: ${(info?.groupIdList ?? []).join(', ')})\n`);
  }
  saveConfig(cfg);
  process.stderr.write(`저장했습니다: ${CONFIG_FILE}\n`);
}

async function main(argv) {
  const { values, positionals } = parseArgs({ args: argv, options: OPTIONS, allowPositionals: true, strict: true });
  const [cmd, sub, ...rest] = positionals;
  if (values.help || !cmd || cmd === 'help') return void process.stdout.write(HELP + '\n');

  switch (cmd) {
    case 'login':
      return login(values);
    case 'logout':
      if (existsSync(CONFIG_FILE)) rmSync(CONFIG_FILE);
      return void process.stderr.write('로그아웃했습니다.\n');
    case 'whoami':
      return print(await client(values).authCheck());

    case 'numbers': {
      const kat = client(values);
      if (sub === 'list') return print(values.group ? await kat.listChannels(int(values.group, 'group')) : await kat.listGroups());
      if (sub === 'available') return print(await kat.checkAvailableNumber());
      if (sub === 'create')
        return print(await kat.createGroup({ groupTitle: values.title, phoneNumber: values.number, plan: values.plan }));
      break;
    }

    case 'sms': {
      const kat = client(values);
      if (sub === 'send')
        return print(
          await kat.sendMessage({
            from: need(values, 'from'),
            to: need(values, 'to'),
            content: need(values, 'text'),
            subject: values.subject,
            imageList: values.image,
          }),
        );
      if (sub === 'result') return print(await kat.getMessageResult(arg(rest, 0, 'chatId')));
      break;
    }

    case 'calls': {
      const kat = client(values);
      const groupId = int(need(values, 'group'), 'group');
      if (sub === 'list')
        return print(
          await kat.listCallHistory({
            groupId,
            channelId: int(values.channel, 'channel'),
            phoneNumber: values.phone,
            keyword: values.keyword,
            updatedAfter: values['updated-after'],
            offset: int(values.offset, 'offset'),
            limit: int(values.limit, 'limit'),
          }),
        );
      if (sub === 'get')
        return print(await kat.getCallHistory(arg(rest, 0, 'callHistoryId'), groupId, { includeTracks: values.tracks }));
      if (sub === 'transcript') {
        const lines = await kat.getCallTranscript(arg(rest, 0, 'callHistoryId'), groupId);
        if (values.json) return print(lines);
        if (!lines.length) return void process.stderr.write('대화 내용이 없습니다 (녹음하지 않았거나 아직 처리 중).\n');
        for (const l of lines) process.stdout.write(`[${l.source}] ${l.role ?? '?'}: ${l.text ?? ''}\n`);
        return;
      }
      if (sub === 'recording') {
        const path = await kat.downloadRecording(arg(rest, 0, 'callHistoryId'), groupId, {
          path: need(values, 'output'),
          track: values.track ?? 'mixed',
          source: values.source ?? 'auto',
        });
        return void process.stderr.write(`저장했습니다: ${path}\n`);
      }
      break;
    }

    case 'call': {
      if (sub !== 'ai') break;
      const kat = client(values);
      const groupId = int(need(values, 'group'), 'group');
      const [action] = rest;
      if (!action || action === 'create') {
        // TODO: request body fields are not documented — pass the JSON through as-is.
        const raw = values['data-file'] ? readFileSync(values['data-file'], 'utf8') : need(values, 'data');
        let body;
        try {
          body = JSON.parse(raw);
        } catch (e) {
          throw new UsageError(`--data 가 올바른 JSON 이 아닙니다: ${e.message}`);
        }
        const idempotencyKey = values['idempotency-key'] ?? randomUUID();
        process.stderr.write(`Idempotency-Key: ${idempotencyKey} (재시도할 때 같은 값을 쓰세요)\n`);
        return print(await kat.createAiOutboundCall(groupId, body, { idempotencyKey }));
      }
      if (action === 'status') return print(await kat.getAiOutboundCall(groupId, arg(rest, 1, 'requestId')));
      if (action === 'list')
        return print(await kat.listAiOutboundCalls(groupId, { cursor: values.cursor, limit: int(values.limit, 'limit') }));
      if (action === 'cancel') return print(await kat.terminateAiOutboundCall(groupId, arg(rest, 1, 'requestId')));
      break;
    }

    case 'agents': {
      if (sub !== 'list') break;
      const kat = client(values);
      return print(
        await kat.listAgents(int(need(values, 'group'), 'group'), { direction: values.direction, status: values.status }),
      );
    }

    case 'webhook': {
      if (sub === 'verify') {
        const secret = values.secret ?? (process.env.KATCLOUD_WEBHOOK_SECRET ? [process.env.KATCLOUD_WEBHOOK_SECRET] : undefined);
        if (!secret) throw new UsageError('--secret 또는 KATCLOUD_WEBHOOK_SECRET 이 필요합니다.');
        const rawBody = values['body-file'] ? readFileSync(values['body-file']) : await readStdin();
        const ok = verifyWebhookSignature({
          rawBody,
          timestamp: need(values, 'timestamp'),
          signature: need(values, 'signature'),
          secret,
        });
        process.stdout.write(ok ? 'valid\n' : 'INVALID (서명 불일치 또는 5분 넘게 지난 timestamp)\n');
        process.exitCode = ok ? 0 : 1;
        return;
      }
      const kat = client(values);
      if (sub === 'list') return print(await kat.listWebhooks());
      if (sub === 'secret') return print(await kat.getWebhookSecret());
      break;
    }
  }
  throw new UsageError(`알 수 없는 명령: ${positionals.join(' ')}\n\n${HELP}`);
}

main(process.argv.slice(2)).catch((err) => {
  if (err instanceof KatError) {
    process.stderr.write(`오류 ${err.status}${err.code ? ' ' + err.code : ''}: ${err.message}\n`);
    for (const e of err.errors) if (e?.reason) process.stderr.write(`  - ${e.field ?? ''} ${e.reason}\n`);
  } else if (err instanceof UsageError || err?.code === 'ERR_PARSE_ARGS_UNKNOWN_OPTION') {
    process.stderr.write(`${err.message}\n`);
  } else {
    process.stderr.write(`${err?.stack ?? err}\n`);
  }
  process.exitCode = 1;
});
