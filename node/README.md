# @katcloud/sdk

한국에이아이통신(주) KAT Cloud API 용 Node.js SDK 입니다. ESM, 의존성 없음, Node 18.17 이상.

```bash
npm install @katcloud/sdk
```

```js
import { KatClient } from '@katcloud/sdk';

const kat = new KatClient({ apiKey: process.env.KATCLOUD_API_KEY });
console.log(await kat.authCheck());
```

- API 키: 콘솔(https://app.katcloud.kr) 「개발자」 > 「API 키」에서 발급합니다. 환경 변수 `KATCLOUD_API_KEY`(또는 `KAT_API_KEY`)를 읽습니다.
- 기본 주소: `https://api.katcloud.kr` (`KATCLOUD_BASE_URL` 로 바꿀 수 있습니다)
- API 문서: https://katcloud.kr/docs/api
- 전체 사용법과 예제: https://github.com/katcloud-kr/kat-sdk

## 음성 에이전트 만들기

KAT Cloud 미디어 스트림은 통화 음성을 WebSocket 으로 내 서버에 이어 줍니다. `@katcloud/sdk/voice` 가 그 서버 쪽을 처리합니다. 추가 패키지는 없습니다.

```js
import { MediaStreamServer } from '@katcloud/sdk/voice';

const server = new MediaStreamServer(async (call) => {
  console.log(call.direction, call.from, call.to);
  for await (const event of call) {
    if (event.type === 'media') call.sendAudio(event.audio);   // 들은 소리를 그대로 돌려줍니다
    else if (event.type === 'dtmf') console.log('누른 키', event.digit);
  }
}, { port: 8080, secret: 'whsec_...' });
await server.start();
```

- 받는 것: `media`(상대 음성, G.711 8kHz, 20ms 에 160바이트), `dtmf`, `mark`, `transfer.*`, `stop`
- 보내는 것: `call.sendAudio(buffer)`, `call.sendPcm16(pcm, sampleRate)`, `call.mark(name)`, `call.clear()`(끼어들기), `call.sendDtmf('1#')`, `call.transfer(['01012345678'], { onFail: 'resume' })`, `call.bridgeTransfer()`·`call.cancelTransfer()`(안내 후 넘기기, 아래), `call.hangup()`
- 음성 변환: `ulawToPcm16`, `pcm16ToUlaw`, `alawToPcm16`, `pcm16ToAlaw`, `resamplePcm16`
- 통화마다 접속이 따로 오고, 서버는 통화마다 처리기를 따로 실행합니다. 동시에 여러 통화가 와도 서로 기다리지 않습니다. 통화별 상태는 처리기 안의 지역 변수에 두세요(모듈 전역 변수에 두면 통화끼리 섞입니다).
- 함수가 끝나면 전화를 끊습니다. `secret` 을 넣으면 KAT Cloud 서명이 없는 접속은 거절합니다.

KAT Cloud 는 공인 `wss://` 주소로만 접속합니다. 서버 앞에 TLS 프록시를 두거나 `tls: { key, cert }` 를 넣습니다.

음성 모델 연결 처리기는 `openaiRealtime`, `geminiLive`, `elevenlabsAgent`, `deepgramAgent` 네 가지입니다.

```js
import { MediaStreamServer, openaiRealtime } from '@katcloud/sdk/voice';

await new MediaStreamServer(
  openaiRealtime({
    apiKey: process.env.OPENAI_API_KEY,
    instructions: '당신은 병원 예약 상담원입니다. 짧고 공손하게 답합니다.',
    greeting: '안녕하세요, 예약 상담입니다. 무엇을 도와드릴까요?',
  }),
  { port: 8080, secret: 'whsec_...' },
).start();
```

### 도구, 끊기, 사람에게 넘기기

네 처리기 모두 같은 옵션을 받습니다.

```js
const handler = openaiRealtime({
  apiKey: '...',
  instructions: '가게 상담원입니다.',
  tools: [
    {
      name: 'check_order',
      description: '주문 상태를 확인한다.',
      parameters: { type: 'object', properties: { order_id: { type: 'string' } }, required: ['order_id'] },
      handler: async ({ order_id }, call) => '배송 완료',
    },
  ],
  transferTo: ['01012345678'], // 받는 전화에서 사람에게 넘기기
});
```

- `tools`: 모델이 부를 내 함수입니다. `handler` 가 돌려준 값은 모델에게 전달되고, 오류가 나면 그 내용을 모델이 듣습니다.
- 끊기: 모델이 통화를 스스로 끊습니다(기본 켜짐, `hangup: false` 로 끔). 작별 인사가 다 재생된 뒤 끊습니다.
- `transferTo`: 받는 전화에서 모델이 사람에게 통화를 넘깁니다. 아무도 받지 않으면 모델에게 돌아옵니다.
- ElevenLabs 는 도구 정의를 ElevenLabs 화면의 에이전트(client tool)에 두고, 여기서는 같은 이름의 `handler` 가 실행만 합니다.
- Deepgram 과 조립형(pipeline)은 글 모델이 답하므로 `hang_up`·`transfer_call` 도구가 마지막 말(`message`)을 함께 받습니다. 모델이 말없이 도구만 부르면 SDK 가 그 말을 먼저 하게 한 뒤(Deepgram 은 `InjectAgentMessage`) 끊거나 넘깁니다.
- Deepgram 음성 합성(`deepgramTts`, `deepgramAgent` 의 기본 aura 목소리)에는 2026년 12월 현재 한국어 목소리가 없습니다(Deepgram `/v1/models` 의 합성 언어는 de, en, es, fr, it, ja, nl). Deepgram 음성 인식은 한국어를 지원합니다. `deepgramAgent` 로 한국어로 말하게 하려면 `speak` 에 다른 회사의 음성 합성을 지정합니다.

### 키패드 번호 누르기

`dtmf: true` 를 주면 모델이 `send_dtmf` 도구로 키패드 번호를 누릅니다(기본 꺼짐). 거는 전화에서 상대 회사의 ARS 메뉴를 지나가거나 번호 입력을 요구받을 때 씁니다.

```js
const handler = openaiRealtime({
  apiKey: '...',
  instructions: '병원 ARS 에 전화해 예약 창구로 연결한 뒤 예약을 확인합니다.',
  dtmf: true,
});
```

- 누를 수 있는 키는 `0-9`, `*`, `#` 이고 한 번에 20개까지입니다. 쉼표(`,`)는 0.5초 쉽니다. 그 밖의 글자는 누르지 않고 오류를 모델에게 돌려줍니다.
- 번호를 누른 뒤에는 모델이 따로 말하지 않고 메뉴 안내를 기다립니다. 누른 번호는 기록(로그·span)에 남기지 않고 개수만 남깁니다.
- 상대가 누른 키는 설정과 관계없이 모델에게 `(The caller pressed 1 on the keypad.)` 같은 사용자 메시지로 전달됩니다. OpenAI Realtime 과 조립형(pipeline)은 말하던 중이면 말을 멈춥니다. OpenAI Realtime 은 대화 항목, Gemini Live 는 `clientContent`, ElevenLabs 는 `user_message`, Deepgram 은 `InjectUserMessage` 로 보냅니다.
- ElevenLabs 는 다른 도구처럼 에이전트에 `send_dtmf` client tool(인자 `digits`, 문자열)을 직접 추가해야 합니다.

### MCP 서버의 도구 쓰기

MCP 서버(HTTP)가 가진 도구를 그대로 통화 중 도구로 쓸 수 있습니다. 프로그램을 시작할 때 한 번 불러옵니다.

```js
import { mcpTools, openaiRealtime } from '@katcloud/sdk/voice';

const tools = await mcpTools('https://api.katcloud.kr/mcp', {
  headers: { Authorization: `Bearer ${katKey}` },
  only: ['send_message', 'list_agents'], // 통화에 필요한 것만
});
const handler = openaiRealtime({ apiKey, instructions: '...', tools: [...tools, checkOrder] });
```

### 음성 인식 + 글 모델 + 음성 합성으로 조립하기

음성 모델 하나에 맡기는 대신 세 부분을 골라 조립할 수 있습니다. 모델이 쓴 글이 그대로 읽히므로 인사말이나 고지 문구를 글자 그대로 말하게 할 수 있고, 글 모델은 OpenAI 호환 주소를 가진 곳이면 어디든 쓸 수 있습니다.

```js
import { MediaStreamServer, pipeline, openaiStt, openaiChat, openaiTts } from '@katcloud/sdk/voice';

const handler = pipeline({
  stt: openaiStt({ apiKey }),                       // 또는 deepgramStt({ apiKey })
  llm: openaiChat({ apiKey, model: 'gpt-4o-mini' }), // baseUrl 로 다른 회사 지정
  tts: openaiTts({ apiKey, voice: 'alloy' }),        // 또는 elevenlabsTts({ apiKey, voiceId })
  instructions: '가게 상담원입니다. 한 문장씩 짧게 답합니다.',
  greeting: '안녕하세요, 가게입니다.',               // 글자 그대로 읽습니다
  tools: [checkOrder],
});
await new MediaStreamServer(handler, { port: 8765 }).start();
```

- 상대가 말을 시작하면 하던 말을 멈추고(끼어들기) 새로 들은 말에 답합니다.
- `tools`, 끊기(`hangup`), `transferTo` 는 위와 같습니다. 끊거나 넘길 때 할 말은 모델이 도구 인자로 넘기고, 그 말이 다 재생된 뒤 실행합니다.
- `onEvent(call, event)` 로 `transcript`(들은 말), `dtmf`(상대가 누른 키, `digit`), `speech`(한 말), `tool_call`, `error` 를 받습니다.
- `dtmf: true` 와 상대가 누른 키는 위 "키패드 번호 누르기" 와 같습니다.
- Gemini 글 모델: `openaiChat({ apiKey: GEMINI_KEY, baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai', model: 'gemini-flash-lite-latest' })`. 도구 호출에 붙는 Gemini 서명은 SDK 가 그대로 돌려줍니다.
- 음성 합성: `openaiTts`, `elevenlabsTts`, `deepgramTts`(Deepgram Aura, `model` 로 목소리·언어), `googleTts`(Google Cloud, 기본 `ko-KR`). `googleTts` 는 `apiKey` 또는 `accessToken`(토큰이나 토큰을 돌려주는 함수, 사용자 계정이면 `project` 도)을 받습니다. 함수가 돌려준 토큰은 5분 동안 다시 쓰고, 그 뒤나 401 을 받으면 새로 받아 한 번 더 시도합니다.
- `typecastTts`: Typecast(한국어 목소리가 많은 음성 합성). 아래처럼 씁니다.
- `anthropicChat()`: 글 모델로 Claude 를 씁니다. 이 부품만 Anthropic 공식 패키지가 필요합니다: `npm install @anthropic-ai/sdk`. 키는 `apiKey` 또는 환경 변수 `ANTHROPIC_API_KEY`, 기본 모델은 `claude-haiku-5-5`, `effort`(기본 `'low'`)로 답하기 전에 생각하는 정도를 정합니다. 전화에서 상대 말이 끝난 뒤 첫 동작까지 Opus 5.5 는 약 11초, Haiku 5.5 는 약 4~6초여서 Haiku 가 기본입니다. Opus 를 쓰려면 `model: 'claude-opus-5-5'` 를 넘깁니다.

#### Typecast 음성 합성

```js
import { typecastTts } from '@katcloud/sdk/voice';

const tts = typecastTts({
  apiKey: process.env.TYPECAST_API_KEY,
  voiceId: 'tc_...',                                   // Typecast 목소리 ID
  language: 'kor',                                     // ISO 639-3, 빼면 자동 판별
  prompt: { emotion_type: 'preset', emotion_preset: 'happy', emotion_intensity: 1 },
  output: { audio_tempo: 1.1, audio_pitch: 0 },
});
```

- Typecast 의 스트리밍 주소(`/v1/text-to-speech/stream`)로 받아, 오는 대로 8 kHz 로 바꿔 통화 코덱(PCMU·PCMA)으로 보냅니다. 별도 패키지는 필요 없습니다.
- `model` 기본값은 `'ssfm-v30'` 입니다(`'ssfm-v31'`, `'ssfm-v21'` 도 됨). 목소리 ID 는 Typecast 콘솔이나 Typecast 의 목소리 목록 API 에서 찾습니다. 모델마다 쓸 수 있는 목소리·감정이 다릅니다.
- `prompt` 는 `{ emotion_type: 'smart' }`(앞뒤 문장으로 감정 추정)나 `{ emotion_type: 'preset', emotion_preset }` 입니다. `output` 의 `audio_format` 은 늘 `wav` 로 보냅니다. `options` 로 요청 본문에 칸을 더할 수 있습니다.
- 실제 Typecast 키로는 시험하지 않았습니다(Typecast 공개 API 문서와 가짜 서버로 확인). 잘 안 되면 이슈로 알려 주세요.

### LiveKit 에 잇기

LiveKit Agents 로 만든 에이전트에 KAT Cloud 070 번호를 SIP 트렁크로 이을 수 있습니다. `examples/node/livekit-sip.mjs` 가 양쪽 설정을 만듭니다(`npm install livekit-server-sdk @livekit/protocol`, SDK 자체에는 의존성이 늘지 않습니다).

- 받는 전화(`inbound <groupId> <070번호>`): LiveKit 에 수신 트렁크(번호 `+8270…`, 아이디·비밀번호 인증)와 디스패치 규칙(통화마다 방 하나, `LIVEKIT_AGENT_NAME` 이 있으면 그 에이전트 배정)을 만들고, KAT 프로젝트 SIP 트렁크의 상대 SIP 서버를 LiveKit SIP 주소(`LIVEKIT_SIP_HOST`, 프로젝트 설정의 SIP URI 에서 `sip:` 를 뺀 값)로 정한 뒤 번호의 받는 곳을 `SIP` 로 바꿉니다.
- 거는 전화(`outbound <groupId> <070번호>`): KAT 트렁크 계정으로 LiveKit 발신 트렁크(주소 `pbx.zerocall.kr`, TLS)를 만듭니다. 트렁크가 이미 있으면 비밀번호를 다시 받아야 하므로 `--reissue` 를 붙입니다(옛 비밀번호는 바로 무효).
- 걸기(`call <발신 트렁크 ID> <받는 번호>`): 에이전트를 새 방에 배정하고, LiveKit 이 그 방으로 전화를 겁니다.
- 방화벽·주소는 KAT Cloud 문서(콘솔 사용법의 SIP 트렁크 연결)를 따릅니다: SIP 신호는 `pbx.zerocall.kr`(TLS 5061), 음성은 문서의 미디어 IP 와 UDP 10000–40000.
- 확인한 것: Python 예제(`examples/python/livekit_sip.py`)로 실제 LiveKit Cloud 프로젝트와 KAT 070 번호를 이어 받는 전화·거는 전화를 모두 시험했습니다(2026-12-05, 양방향 음성 확인). 이 Node 예제는 같은 순서·값을 쓰지만 실제로 돌려 보지는 않았습니다. 받는 전화는 예제 기본값(TCP 5060)으로 들어왔고, 음성 암호화(SRTP)는 따로 켜지 않아도 됐습니다.
- 허용 IP: KAT 트렁크는 허용 IP 가 하나 이상 있어야 만들어집니다. 예제는 LiveKit Cloud 의 SIP 고정 IP 대역(143.223.88.0/21, 161.115.160.0/19, 153.57.128.0/18, [LiveKit 문서](https://docs.livekit.io/deploy/admin/regions/endpoints.md) 「Static IPs」)을 넣습니다. 직접 운영하는 LiveKit 이면 `KAT_ALLOWED_CIDRS` 에 쉼표로 적습니다.
- 번호별 받는 곳: 점검 등으로 서버에서 번호별 받는 곳 저장을 잠시 꺼 두면 `503 KC160` 이 나옵니다. 이때는 트렁크의 `inboundEnabled` 를 켜면 받는 곳을 정하지 않은 번호가 모두 이 트렁크로 갑니다(에이전트를 배정한 번호도 넘어갈 수 있으니 콘솔에서 번호별 받는 곳을 확인하세요).
- 번호별 받는 곳 저장이 `503 KC160` 으로 막히면 예제가 안내를 찍습니다. 콘솔 전화번호 › 번호 상세 › 받는 곳에서 「SIP 트렁크」를 고르거나, 트렁크의 `inboundEnabled` 를 켜면 받는 곳을 정하지 않은 번호가 모두 이 트렁크로 갑니다.

### 안내 후 넘기기 (warm transfer)

사람에게 넘길 때 바로 잇지 않고, 직원이 받으면 직원에게만 먼저 용건을 알려 준 뒤 손님과 연결할 수 있습니다. 그동안 손님은 대기음을 듣습니다. 받는 전화에서만 됩니다.

조립형(pipeline)에서는 `warmTransfer: true` 만 주면 됩니다.

```js
const handler = pipeline({
  stt: openaiStt({ apiKey: KEY }), llm: openaiChat({ apiKey: KEY }), tts: openaiTts({ apiKey: KEY }),
  instructions: '가게 상담원입니다.',
  transferTo: ['01012345678'],
  warmTransfer: true,     // 직원에게 요약을 들려준 뒤 연결
  bridgeTimeoutSec: 30,   // 선택, 1~120초(기본 30). 그때까지 연결하지 않으면 KAT 가 잇습니다
});
```

- `transfer_call` 도구가 손님에게 할 말(`message`)과 함께 직원에게 들려줄 요약(`summary`)을 받습니다. 직원이 받으면 요약을 직원에게만 읽어 주고, 다 재생되면 손님과 연결합니다.
- 연결 전에 직원이 끊으면 손님은 모델에게 돌아오고, 모델은 그 사실을 듣고 손님에게 알립니다. 아무도 받지 않을 때도 지금처럼 모델에게 돌아옵니다.
- 모델이 요약 없이 넘기면 바로 넘기기로 처리합니다. 직원의 말은 모델에게 보내지 않습니다. `onEvent` 로 직원에게 한 말이 `briefing` 으로, 연결되면 `{ type: 'transfer.bridged', reason: 'request' }` 가 옵니다.

음성 모델 처리기(`openaiRealtime`, `geminiLive`, `elevenlabsAgent`, `deepgramAgent`)도 같은 옵션을 받습니다.

```js
const handler = openaiRealtime({
  apiKey: KEY, instructions: '가게 상담원입니다.',
  transferTo: ['01012345678'],
  warmTransfer: true,
  bridgeTimeoutSec: 30, // 선택
});
```

- `transfer_call` 도구에 요약(`summary`)이 더해집니다. 손님에게 할 말은 지금처럼 모델이 직접 말합니다(`deepgramAgent` 는 조립형처럼 `message` 도 받습니다). 요약이 없으면 바로 넘기기입니다.
- 직원이 받으면 직원 목소리와 대기 중인 손님 소리는 모델에게 보내지 않고, 모델이 요약을 직원에게만 말하게 합니다. 그 말이 다 재생되면 손님과 연결합니다.
- 연결 전에 직원이 끊으면 아직 재생되지 않은 안내를 지우고(`clear`), 모델에게 그 사실을 알려 손님과 다시 이야기하게 합니다.
- 요약을 말하게 하는 방법은 모델마다 다릅니다.
  - `deepgramAgent`: `InjectAgentMessage` 로 요약을 그대로 말하게 하고, `AgentAudioDone` 뒤에 연결합니다. 거절되면(`InjectionRefused`) 안내 없이 연결합니다.
  - `openaiRealtime`: 요약을 그대로 말하라는 지시를 담아 응답을 하나 요청합니다(도구 호출 없음). 그 응답이 끝나면(`response.done`) 연결합니다.
  - `geminiLive`: 같은 지시를 사용자 메시지로 보내고, 그 차례가 끝나면(`turnComplete`) 연결합니다.
  - `elevenlabsAgent`: 같은 지시를 `user_message` 로 보냅니다. 에이전트가 말을 마쳤다는 신호가 없어서, 말소리가 1.5초 끊기면 연결합니다(10초 동안 말이 없으면 그냥 연결). 에이전트의 `transfer_call` 클라이언트 도구에 `summary` 인자를 직접 추가해야 합니다.
  - `openaiRealtime`·`geminiLive`·`elevenlabsAgent` 는 지시로 말하게 하므로 글자 그대로라는 보장은 없습니다.
- 실제 모델 서비스로는 시험하지 않았습니다(가짜 모델 서버와 `FakePhone` 으로 확인).

필요하면 아래처럼 `call` 로 직접 합니다.

직접 다룰 때:

```js
async function handle(call) {
  call.transfer('01012345678', { onFail: 'resume', warm: true, bridgeTimeoutSec: 30 });
  for await (const event of call) {
    if (event.type === 'transfer.answered' && call.briefing) {
      call.sendAudio(briefingAudio); // 이제 직원에게만 들립니다
      call.mark('briefed');
    } else if (event.type === 'media' && event.track === 'agent') {
      // 직원의 목소리
    } else if (event.type === 'mark' && event.name === 'briefed') {
      call.bridgeTransfer(); // 손님과 연결
    } else if (event.type === 'transfer.bridged') {
      console.log(call.transferResult); // 'bridged:request', 곧 stop 이 옵니다
    } else if (event.type === 'transfer.failed') {
      // 손님이 돌아왔습니다(직원이 끊음 등)
    }
  }
}
```

- `call.transfer(targets, { warm: true, bridgeTimeoutSec })`: 직원이 받으면 `transfer.answered`(`mode: 'warm'`)가 오고 `call.briefing` 이 `true` 가 됩니다. 이때부터 보내는 소리는 직원에게만 들리고, 직원 목소리는 `track` 이 `'agent'` 인 `media` 로 옵니다. `call.audio()`·`call.pcm16()` 은 손님 소리만 줍니다.
- `call.bridgeTransfer()`: 손님과 직원을 잇습니다. 이어지면 `transfer.bridged`(`reason: 'request'`)가 오고, 이후는 바로 넘기기와 같습니다(`stop`). `transfer.answered` 전에 보내면 무시됩니다.
- `call.cancelTransfer()`: 직원 쪽만 끊고 손님은 이 스트림으로 돌아옵니다.
- 손님이 돌아오면 `transfer.failed` 가 옵니다. `transfer.reason` 은 `CANCELLED`(취소), `AGENT_HANGUP`(연결 전 직원이 끊음), `WARM_FAILED`(KAT 쪽에서 안내 구간을 만들지 못함)이고 `resumed` 는 `true` 입니다. `onFail` 과 상관없이 돌아옵니다.
- `bridgeTimeoutSec` 안에 연결하지 않으면 KAT 가 자동으로 연결하고 `transfer.bridged`(`reason: 'timeout'`)를 보냅니다. 처리기 접속이 끊겨도 연결합니다(이때는 알림이 없습니다).
- `call.transferResult`: 마지막 넘기기 결과. `null` → `'answered'`(바로 넘기기)·`'briefing'`(안내 중) → `'bridged:request'`·`'bridged:timeout'` 또는 `'failed:AGENT_HANGUP'` 같은 `'failed:<reason>'`. OpenTelemetry 를 쓰면 통화 span 속성 `katcloud.transfer_result` 로도 남습니다(번호는 남기지 않음).

### 전화 없이 시험하기

`FakePhone` 은 KAT Cloud 쪽 역할을 대신해 내 `MediaStreamServer` 에 로컬(127.0.0.1)로 접속합니다. 공개 주소, 터널, 실제 전화 없이 처리기를 단위 테스트할 수 있습니다.

```js
import { FakePhone, MediaStreamServer } from '@katcloud/sdk/voice';

const server = await new MediaStreamServer(handle, { host: '127.0.0.1', port: 0 }).start();
const phone = await new FakePhone(server, { from: '01012345678' }).connect();
await phone.sendFile('hello.wav');                // 20 ms 씩 실제 통화 속도로
await phone.waitForAudio(0.5);                    // 처리기가 0.5초 이상 말할 때까지
await phone.press('1');
assert.equal(await phone.waitClosed(), 1000);     // 처리기가 통화를 끝냄
await phone.hangup();
await server.close();
```

- 접속하면 `connected`, `start` 를 보내고, 처리기가 보낸 메시지는 `phone.messages` 에 순서대로 쌓입니다. 재생한 소리는 `phone.audio`(G.711)·`phone.pcm16`, 누른 키는 `phone.dtmf` 입니다.
- 소리 보내기: `sendAudio(G.711 Buffer)`, `sendPcm16(pcm, sampleRate)`, `sendFile(경로)`(WAV 16비트 PCM 아무 주파수나 8 kHz G.711, 모노, 또는 G.711 원본), `silence(초)`. `{ realtime: false }` 면 기다리지 않고 한 번에 보냅니다.
- `press('12#')` 로 키를 누르고, `sendEvent('transfer.failed', {...})` 로 그 밖의 이벤트를 보냅니다. `hangup()` 은 `stop` 을 보내고 끊습니다.
- 안내 후 넘기기: `answerTransfer({ number: '01012345678', warm: true })` 로 직원이 받은 것처럼 하고, `sendAudio(..., { track: 'agent' })` 로 직원 목소리를 보냅니다. `bridged('request')` 는 `transfer.bridged` 와 `stop` 을 보냅니다. 처리기가 보낸 `transfer.bridge`·`transfer.cancel` 은 `waitFor` 로 확인합니다.
- `mark` 는 바로 재생이 끝난 것으로 답합니다. 직접 답하려면 `new FakePhone(server, { autoMark: false })` 로 만들고 `ackMark(name)` 을 부릅니다.
- `waitFor('media')` 는 처리기가 보낸 다음 메시지를 기다립니다(이전에 돌려준 것 다음부터). 조건 함수도 받습니다.
- `codec: 'PCMA'`, `direction: 'outbound'`, `customParameters` 로 통화 조건을 바꾸고, 서버에 `secret` 을 걸었다면 같은 값을 `secret` 으로 주면 KAT Cloud 처럼 서명합니다.
- 음성 모델을 쓰는 처리기는 모델 회사에 실제로 접속합니다. 모델 없이 시험하려면 모델 주소(`url`, `baseUrl`)를 가짜 서버로 바꿉니다(저장소의 `node/test` 참고).

### 예제

`examples/node` 에 바로 돌려 볼 수 있는 짧은 예제가 있습니다. 키는 환경 변수에서만 읽습니다.

- `echo-server.mjs`: 받은 소리를 돌려주는 기본형, 1 을 누르면 끊기
- `echo.test.mjs`: 위 처리기를 `FakePhone` 으로 시험(`node --test examples/node/echo.test.mjs`)
- `realtime-agent.mjs`: OpenAI Realtime 상담원 + 주문 조회 도구 + 사람에게 넘기기
- `pipeline-agent.mjs`: OpenAI 음성 인식·글 모델·음성 합성 조립, 키패드 번호 누르기
- `livekit-sip.mjs`: KAT Cloud 번호를 LiveKit Agents 에 SIP 로 잇기(위 "LiveKit 에 잇기")

### 통화 기록과 추적

`new MediaStreamServer(handler, { logger: console })` 처럼 `logger`(console, pino 등)를 주거나 환경 변수 `KATCLOUD_DEBUG=1`(`info` 면 INFO 부터)을 켜면 통화 시작·끝, 도구 호출(걸린 시간·실패), 끊기·넘기기, 첫 응답까지 걸린 시간이 남습니다. 들은 말과 한 말은 debug 에만 나옵니다.

`@opentelemetry/api` 가 깔려 있으면 통화마다 `katcloud.call` span 이 생기고, 그 안에 대화 차례(`katcloud.turn`)와 도구 실행(`katcloud.tool`) span 이 붙습니다. 내보내기는 내 프로그램의 OpenTelemetry 설정을 따릅니다. 전화번호, 도구 인자, 대화 내용은 span 에 넣지 않습니다.

## 0.2.0 에서 늘어난 것

공개 API 의 경로를 거의 모두 메서드로 부를 수 있습니다. 메서드 하나가 API 경로 하나입니다.

- 그룹: 요금제 목록, 그룹 조회·수정, 멤버, 예산 한도, 통화 안내멘트, 착신전환
- 번호: 추가 견적·추가·반납, 번호별 착신 경로 조회·변경·시험
- AI 에이전트: 만들기·수정·삭제, 변경 이력, 음성 목록, 번호 연결, 매뉴얼, 도구
- 통화: 통화 이벤트, 녹음 중지, 통화 기록 삭제, 상대방 기록 삭제, 녹음·마스킹·보관 설정
- 미디어 스트림: 발신·조회·종료·전환, 수신 번호 설정
- SIP 트렁크: 목록·만들기·수정·삭제·비밀번호 재발급
- 그룹별 웹훅, 카카오 알림톡, 채팅방, 크레딧·사용량 조회

요청 본문은 API 문서의 필드 이름 그대로 객체로 넘깁니다. 요금제나 설정에 따라 일부 경로는 403 으로 거절될 수 있습니다.

자동 재시도도 생겼습니다. 429(요청 제한)는 모든 요청을, 네트워크 오류와 502·503·504 는 조회(GET)만 다시 보냅니다. 전화 걸기나 문자 보내기 같은 요청은 두 번 실행될 수 있어 자동으로 다시 보내지 않습니다. 기본 2회이고 `new KatClient({ maxRetries: 0 })` 으로 끕니다.

## 통화 내용·녹음 받기

```js
const lines = await kat.getCallTranscript(callId, groupId);   // [{ source: 'AI', role: 'agent', text, timestamp }, ...]
const summary = await kat.getCallSummary(callId, groupId);    // 요약 글, 없으면 null

await kat.downloadRecording(callId, groupId, { path: 'call.wav' });                       // 두 사람 목소리가 섞인 녹음
await kat.downloadRecording(callId, groupId, { track: 'customer', path: 'customer.wav' }); // 손님 목소리만
const buf = await kat.downloadRecording(callId, groupId, { track: 'agent' });              // path 를 빼면 Buffer
```

- 대화 내용은 AI 가 받은 부분(`sttAI`)이 먼저, 사람이 이어받은 부분(`sttDirect`)이 뒤에 옵니다. 이미 받아 둔 통화 기록이 있으면 `callTranscript(call)` 로 같은 목록을 만듭니다.
- 녹음하지 않은 통화는 빈 목록·`null` 입니다. 받아쓰기와 요약은 통화가 끝나고 조금 뒤에 저장됩니다.
- 녹음 주소는 시간이 지나면 만료됩니다. `downloadRecording` 은 받을 때마다 통화 기록을 새로 읽고, 그사이 만료되면(403) 한 번 더 읽어 받습니다. 파일이 없으면 `KatError`(code `NO_RECORDING`). API 키는 녹음 저장소 주소로 보내지 않습니다.
- `source: 'ai' | 'direct'` 로 AI 부분·사람 부분을 고릅니다(기본 `'auto'`).
- 화자별 녹음 주소만 필요하면 `getCallHistory(id, groupId, { includeTracks: true })`·`listCallHistory({ groupId, includeTracks: true })` 를 씁니다. `recordingAI.customer`·`recordingAI.agent` 에 `url`·`expiresAt`·`contentLength`·`contentType` 이 붙습니다.

AI 발신 한 건의 결과: `await kat.getAiOutboundAnalysis(groupId, requestId)` → `{ status, analysisStatus, summary, transcript, call }`. `analysisStatus` 가 `PENDING` 이면 아직 처리 중, `NOT_APPLICABLE` 이면 녹음하지 않은 통화입니다.

## 목록 전부 돌기

```js
for await (const call of kat.iterateCallHistory({ groupId })) { /* 최신 순 */ }
for await (const call of kat.iterateCallHistory({ groupId, updatedAfter: last })) last = call.updatedAt; // 바뀐 통화, 오래된 변경부터
for await (const c of kat.iterateAiOutboundCalls(groupId, { status: 'QUEUED' })) { /* 대기 중인 AI 발신 */ }
for await (const m of kat.iterateKakaoMessages({ groupId, resultStatus: 'FAILED' })) { /* 실패한 알림톡 */ }
```

페이지는 필요할 때만 요청합니다(`pageSize` 기본 100). `updatedAfter` 로 읽을 때 같은 초에 바뀐 통화가 페이지 경계에 걸려도 빠지지 않고, 이미 준 통화는 다시 주지 않습니다.

## 통화 안내 음성 파일

```js
await kat.uploadCallAnnouncementAudio(groupId, 'hello.wav', { direction: 'INBOUND' });   // 경로·Buffer·Blob
await kat.downloadCallAnnouncementAudio(groupId, { direction: 'INBOUND', path: 'now.wav' });
await kat.deleteCallAnnouncementAudio(groupId, { direction: 'INBOUND' });                // 기본 문구로 돌아감
```

WAV(16비트 PCM·μ-law) 또는 MP3, 5MB·20초 이내. `direction` 을 빼면 받는 전화·거는 전화 둘 다입니다. 전화에 반영되기까지 최대 5분 걸립니다. 채팅 이미지는 `uploadChatMedia([...])`(이미지 1~3개, 개당 10MB)로 올리고 돌려받은 `urls` 를 채팅 메시지의 `imageList` 에 넣습니다.

## 걸려 온 전화를 웹훅으로 정하기

번호의 받는 방식이 「웹훅이 결정」이면 전화가 올 때 `CALL_INCOMING` 웹훅(`data.decide` 가 true)이 옵니다. **5초 안에** 받을 곳을 JSON 으로 답해야 합니다(`INCOMING_CALL_TIMEOUT_MS`). 늦거나 틀린 답이면 번호의 대체 방식으로 받고, 웹훅은 다시 오지 않습니다.

```js
import { constructWebhookEvent, IncomingCallAnswer } from '@katcloud/sdk';

const event = constructWebhookEvent(rawBody, req.headers, secret);
if (event.eventType === 'CALL_INCOMING' && event.data.decide) {
  const answer = event.data.from.startsWith('010')
    ? IncomingCallAnswer.aiAgent(12)
    : IncomingCallAnswer.forward(['01012345678', ['0212345678', 20]]);
  // 그 밖에: .sip(), .stream('wss://...', { codec: 'PCMU' }), .human(), .reject({ busy: true })
  res.writeHead(200, { 'content-type': 'application/json' }).end(JSON.stringify(answer));
}
```

웹훅 처리 안에서 오래 걸리는 일을 하지 말고 미리 정해 둔 규칙으로 바로 답하세요. 빌더는 서버가 거절할 값(5~60초 밖의 `timeoutSec`, 번호 6개 이상, `wss://` 가 아닌 주소, 4KB 넘는 `metadata`)을 미리 막습니다.
