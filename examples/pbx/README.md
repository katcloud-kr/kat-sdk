# Asterisk · FreeSWITCH 를 KAT Cloud 번호에 잇기

이미 쓰고 있는 교환기는 그대로 두고, 바깥으로 나가고 들어오는 전화만 KAT Cloud 070 번호로 보냅니다. 연결은 표준 SIP 트렁크입니다. 연결 정보와 문제 해결은 [SIP 트렁크 연결 가이드](https://katcloud.kr/docs/sip)에 더 자세히 있습니다.

| 폴더 | 넣을 곳 |
|---|---|
| `asterisk/pjsip.conf` · `asterisk/extensions.conf` | `/etc/asterisk/` (chan_pjsip) |
| `freeswitch/sip_profiles/external/kat.xml` | `conf/sip_profiles/external/` (게이트웨이 `kat`) |
| `freeswitch/dialplan/default/kat-outbound.xml` | `conf/dialplan/default/` (내선에서 9 + 번호로 걸기) |
| `freeswitch/dialplan/public/kat.xml` | `conf/dialplan/public/` (KAT 번호로 온 전화를 내선으로) |

## 한 번에 만들기

트렁크를 만들고 설정 파일의 계정 · 비밀번호 · 번호 칸을 채워 `kat-pbx/` 에 씁니다. 비밀번호는 화면에 찍지 않고 파일에만 씁니다.

```bash
export KATCLOUD_API_KEY=zpa...

# 거는 전화만: 내 교환기가 인터넷으로 나갈 때 쓰는 공인 IP 를 허용 IP 로 넣습니다
python examples/python/pbx_trunk.py asterisk <groupId> 07012345678 --public-ip 203.0.113.7

# 받는 전화도: KAT 번호로 온 전화를 내 교환기 주소로 보냅니다
python examples/python/pbx_trunk.py freeswitch <groupId> 07012345678 --public-ip 203.0.113.7 \
    --peer-host pbx.example.com --peer-transport UDP --extension 1000

# Node 도 같은 인자입니다
node examples/node/pbx-trunk.mjs asterisk <groupId> 07012345678 --public-ip 203.0.113.7
```

- 트렁크는 프로젝트당 1개입니다. 이미 있으면 허용 IP · 상대 주소만 고칩니다. 비밀번호는 만들 때만 보이므로, 모르면 `--reissue` 로 새로 받습니다(옛 비밀번호는 바로 무효).
- 받는 전화의 포트 기본값은 Asterisk TLS 5061 · TCP/UDP 5060, FreeSWITCH external 프로필 TLS 5081 · TCP/UDP 5080 입니다. 다르면 `--peer-port` 로 줍니다.
- 번호별 받는 곳 저장이 `503 KC160` 이면 점검 등으로 서버에서 잠시 꺼 둔 것입니다. 그동안은 콘솔에서 번호의 받는 곳을 「SIP 트렁크」로 고르거나 트렁크의 `inboundEnabled` 를 켭니다.
- 서버에 묻지 않고 틀만 채워 보려면 `render asterisk` · `render freeswitch` 를 씁니다(예시 값).

## 꼭 맞춰야 하는 것

- **등록(REGISTER)을 쓰지 않습니다.** 거는 전화는 통화마다 digest 인증을 합니다. Asterisk 는 `outbound_auth`, FreeSWITCH 는 `register=false`.
- **코덱은 G.711(μ-law · A-law)만** 켭니다. G.729 · G.722 · Opus 만 켜 두면 488 로 끊깁니다.
- **TLS 로 받는 전화는 SRTP(SDES)로만 옵니다.** Asterisk 는 `media_encryption=sdes`, FreeSWITCH 는 `rtp_secure_media=optional`. 인증서 없이 받으려면 트렁크를 UDP · TCP 로 두고 그 포트를 엽니다.
- **발신번호는 이 프로젝트의 번호**여야 그대로 나갑니다. 아니면 프로젝트 대표번호로 바뀝니다.
- **방화벽**: SIP 신호는 `pbx.zerocall.kr`, 음성은 콘솔 사용법 › SIP 트렁크 연결에 적힌 미디어 IP 와 UDP 10000–40000 을 양방향으로 엽니다. NAT 뒤라면 Asterisk 는 `external_*_address`, FreeSWITCH 는 `ext-rtp-ip` · `ext-sip-ip` 를 공인 IP 로 둡니다.

## 확인한 것과 하지 않은 것

- 확인함: Asterisk 설정은 공개 문서(katcloud.kr/docs/sip)의 예시와 같은 값이고, CI 에서 실제 Asterisk(Ubuntu 패키지)가 이 파일을 읽어 엔드포인트 `kat` 과 다이얼플랜을 만드는 것까지 봅니다. FreeSWITCH 파일은 CI 에서 XML 형식만 검사합니다. 두 스크립트(Python · Node)는 같은 파일을 만듭니다.
- 하지 않음: 이 예제 파일 그대로 실제 KAT 번호로 건 통화 시험. FreeSWITCH 는 실제 FreeSWITCH 로 읽어 보지 않았습니다. 처음 연결할 때는 시험 전화로 거는 전화 · 받는 전화 · 키패드를 한 번씩 확인하십시오.
