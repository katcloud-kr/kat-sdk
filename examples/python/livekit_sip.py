"""KAT Cloud 070 번호를 LiveKit Agents 앱에 SIP 로 잇기.

    pip install livekit-api            # 이 예제만 씁니다. katcloud SDK 는 의존성이 없습니다
    set KATCLOUD_API_KEY=zpa...
    set LIVEKIT_URL=wss://<project>.livekit.cloud
    set LIVEKIT_API_KEY=...  &  set LIVEKIT_API_SECRET=...
    set LIVEKIT_SIP_HOST=<subdomain>.sip.livekit.cloud     # LiveKit 프로젝트 설정의 SIP URI 에서 sip: 를 뺀 값
    set LIVEKIT_AGENT_NAME=my-agent                        # 에이전트를 agent_name 으로 띄웠다면

    python examples/python/livekit_sip.py inbound  <groupId> 07012345678
    python examples/python/livekit_sip.py outbound <groupId> 07012345678 [--reissue]
    python examples/python/livekit_sip.py call     <LiveKit 발신 트렁크 ID> 01012345678

- inbound: KAT 번호로 걸려 온 전화 -> KAT SIP 트렁크(상대 SIP 서버 = LiveKit) -> LiveKit 수신 트렁크
  -> 디스패치 규칙(통화마다 방 하나, 에이전트 배정).
- outbound: LiveKit 발신 트렁크가 KAT Cloud(pbx.zerocall.kr, TLS)에 KAT 트렁크 계정으로 겁니다.
- call: LiveKit 이 그 발신 트렁크로 전화를 걸어 방에 넣고, 에이전트를 같은 방에 배정합니다.

실제 설정을 만들고, call 은 실제 전화를 걸어 요금이 생길 수 있습니다. 키와 비밀번호는 화면에 찍지 않습니다.
확인한 것과 가정한 것은 python/README.md 의 "LiveKit 에 잇기" 에 적었습니다.
"""

import asyncio
import os
import secrets
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud import Client, KatError  # noqa: E402

try:
    from livekit import api  # pip install livekit-api
except ImportError:
    sys.exit("pip install livekit-api 를 먼저 하세요")

KAT_SIP_HOST = "pbx.zerocall.kr"  # KAT Cloud 문서: 내 SIP 서버가 KAT Cloud 로 걸 때 TLS 5061
PEER_TRANSPORT = os.environ.get("KAT_PEER_TRANSPORT", "TCP")  # KAT -> LiveKit 수신: TLS·TCP·UDP
PEER_PORT = int(os.environ.get("KAT_PEER_PORT", "5060"))
# KAT 트렁크는 허용 IP 가 하나 이상 있어야 만들어집니다. LiveKit Cloud 의 SIP 고정 IP 대역
# (https://docs.livekit.io/deploy/admin/regions/endpoints.md 「Static IPs」). 직접 운영하는 LiveKit 이면
# KAT_ALLOWED_CIDRS 에 쉼표로 적습니다
ALLOWED_CIDRS = os.environ.get("KAT_ALLOWED_CIDRS", "143.223.88.0/21,161.115.160.0/19,153.57.128.0/18").split(",")


def e164(number: str) -> str:
    """07012345678 -> +827012345678 (이미 + 로 시작하면 그대로)."""
    digits = number.replace("-", "").strip()
    return digits if digits.startswith("+") else "+82" + digits.lstrip("0")


def kat_trunk(kat: Client, group_id: int):
    trunks = kat.list_sip_trunks(group_id)
    return trunks[0] if trunks else None  # 프로젝트당 1개


async def inbound(group_id: int, number: str) -> None:
    host = os.environ.get("LIVEKIT_SIP_HOST") or sys.exit("LIVEKIT_SIP_HOST 가 필요합니다")
    username, password = "kat-" + secrets.token_hex(4), secrets.token_urlsafe(24)
    kat = Client()

    lk = api.LiveKitAPI()  # LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET
    try:
        trunk = await lk.sip.create_inbound_trunk(
            api.CreateSIPInboundTrunkRequest(
                trunk=api.SIPInboundTrunkInfo(
                    name="KAT Cloud " + number,
                    numbers=[e164(number)],  # KAT 은 요청 URI 에 +8270... 꼴 착신번호를 넣습니다
                    auth_username=username,
                    auth_password=password,
                )
            )
        )
        print("LiveKit 수신 트렁크:", trunk.sip_trunk_id)
        info = api.SIPDispatchRuleInfo(
            name="KAT Cloud " + number,
            trunk_ids=[trunk.sip_trunk_id],
            rule=api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix="kat-")),
        )
        agent = os.environ.get("LIVEKIT_AGENT_NAME")
        if agent:  # 통화마다 생기는 방에 이 이름으로 띄운 에이전트를 배정
            info.room_config.CopyFrom(api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=agent)]))
        rule = await lk.sip.create_dispatch_rule(api.CreateSIPDispatchRuleRequest(dispatch_rule=info))
        print("LiveKit 디스패치 규칙:", rule.sip_dispatch_rule_id)
    finally:
        await lk.aclose()

    peer = {
        "peerHost": host,
        "peerPort": PEER_PORT,
        "peerTransport": PEER_TRANSPORT,
        "peerAuthUsername": username,
        "peerAuthPassword": password,
    }
    existing = kat_trunk(kat, group_id)
    if existing:
        kat.update_sip_trunk(group_id, existing["id"], peer)
        print("KAT SIP 트렁크 고침:", existing["id"])
    else:
        created = kat.create_sip_trunk(group_id, {"name": "LiveKit", "allowedCidrs": ALLOWED_CIDRS, **peer})
        print("KAT SIP 트렁크 만듦:", created["id"], "(발신 계정이 필요하면 outbound --reissue)")
    try:
        kat.set_number_routing(group_id, number, {"mode": "SIP"})
        print(number, "-> SIP 트렁크 -> LiveKit")
    except KatError as e:
        print("번호별 받는 곳을 저장하지 못했습니다:", e.status, e.code, e.message)
        print("콘솔 전화번호 > 번호 상세 > 받는 곳 에서 「SIP 트렁크」를 고르거나, 트렁크의 inboundEnabled 를 켜면")
        print("받는 곳을 정하지 않은 번호가 모두 이 트렁크로 갑니다.")


async def outbound(group_id: int, number: str, reissue: bool) -> None:
    kat = Client()
    existing = kat_trunk(kat, group_id)
    if existing and not reissue:
        sys.exit("이 프로젝트에 KAT SIP 트렁크가 이미 있습니다. 비밀번호는 만들 때만 보이므로 --reissue 로 새로 받으세요(옛 비밀번호는 바로 무효).")
    if existing:
        cred = kat.reissue_sip_trunk_credential(group_id, existing["id"])
    else:
        cred = kat.create_sip_trunk(group_id, {"name": "LiveKit", "allowedCidrs": ALLOWED_CIDRS})
    lk = api.LiveKitAPI()
    try:
        trunk = await lk.sip.create_outbound_trunk(
            api.CreateSIPOutboundTrunkRequest(
                trunk=api.SIPOutboundTrunkInfo(
                    name="KAT Cloud " + number,
                    address=KAT_SIP_HOST,
                    transport=api.SIPTransport.SIP_TRANSPORT_TLS,
                    numbers=[e164(number)],  # 내 KAT 번호만 발신번호로 쓸 수 있습니다
                    auth_username=cred["sipUsername"],
                    auth_password=cred["sipPassword"],
                )
            )
        )
    finally:
        await lk.aclose()
    print("LiveKit 발신 트렁크:", trunk.sip_trunk_id, "(KAT 계정:", cred["sipUsername"] + ")")


async def call(trunk_id: str, to: str) -> None:
    room = "kat-out-" + secrets.token_hex(4)
    lk = api.LiveKitAPI()
    try:
        agent = os.environ.get("LIVEKIT_AGENT_NAME")
        if agent:  # 에이전트를 먼저 방에 배정
            await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(agent_name=agent, room=room))
        joined = await lk.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(
                sip_trunk_id=trunk_id,
                sip_call_to=to,  # 0 으로 시작하는 꼴과 +82 꼴 모두 KAT 이 받습니다
                room_name=room,
                participant_identity="phone",
                wait_until_answered=True,
            )
        )
        print("받았습니다:", room, joined.sip_call_id)
    finally:
        await lk.aclose()


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    try:
        if len(args) == 3 and args[0] == "inbound":
            asyncio.run(inbound(int(args[1]), args[2]))
        elif len(args) == 3 and args[0] == "outbound":
            asyncio.run(outbound(int(args[1]), args[2], "--reissue" in sys.argv))
        elif len(args) == 3 and args[0] == "call":
            asyncio.run(call(args[1], args[2]))
        else:
            sys.exit(__doc__)
    except KatError as e:
        sys.exit(f"{e.status} {e.code}: {e.message} {e.errors}")


if __name__ == "__main__":
    main()
