"""내 Asterisk · FreeSWITCH 교환기를 KAT Cloud 070 번호에 SIP 트렁크로 잇기.

    set KATCLOUD_API_KEY=zpa...

    python examples/python/pbx_trunk.py asterisk   <groupId> 07012345678 --public-ip 203.0.113.7
    python examples/python/pbx_trunk.py freeswitch <groupId> 07012345678 --public-ip 203.0.113.7 \\
        --peer-host pbx.example.com [--peer-transport TLS|TCP|UDP] [--peer-port 5081] [--extension 1000] \\
        [--out kat-pbx] [--reissue]
    python examples/python/pbx_trunk.py render asterisk|freeswitch [--out kat-pbx]   # 서버에 묻지 않고 틀만 채움

- 거는 전화: 내 교환기(--public-ip 에서 나감) -> KAT Cloud(pbx.zerocall.kr, TLS 5061) -> 상대 전화.
  트렁크의 허용 IP 에 --public-ip 를 넣고, 받은 계정·비밀번호를 설정 파일에 채웁니다.
- 받는 전화(--peer-host 를 줄 때): KAT 번호로 걸려 온 전화 -> KAT Cloud -> 내 교환기(--peer-host).
  그 번호의 받는 곳을 「SIP 트렁크」로 정합니다.
- 설정 파일은 examples/pbx/<asterisk|freeswitch> 의 틀을 채워 --out 에 씁니다. 비밀번호는 화면에 찍지 않고
  파일에만 씁니다. 트렁크가 이미 있으면 비밀번호는 만들 때만 보이므로 --reissue 로 새로 받습니다(옛 비밀번호는 바로 무효).

확인한 것과 가정한 것은 examples/pbx/README.md 에 적었습니다.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "python", "src"))

from katcloud import Client, KatError  # noqa: E402

TEMPLATES = Path(__file__).resolve().parent.parent / "pbx"
# 받는 전화를 받을 내 교환기 포트의 기본값 (Asterisk 는 위 pjsip.conf 의 transport, FreeSWITCH 는 external 프로필)
DEFAULT_PEER_PORT = {
    "asterisk": {"TLS": 5061, "TCP": 5060, "UDP": 5060},
    "freeswitch": {"TLS": 5081, "TCP": 5080, "UDP": 5080},
}
NAMES = {"asterisk": "Asterisk", "freeswitch": "FreeSWITCH"}


def render(kind: str, out: Path, values: dict) -> list:
    """examples/pbx/<kind> 의 틀을 values 로 채워 out 에 씁니다. 쓴 파일 목록을 돌려줍니다."""
    written = []
    src = TEMPLATES / kind
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8")
        for key, value in values.items():
            text = text.replace(key, value)
        target = out / path.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
        if "__SIP_PASSWORD__" in path.read_text(encoding="utf-8"):
            os.chmod(target, 0o600)  # 비밀번호가 든 파일은 나만 읽게
        written.append(target)
    return written


def connect(args) -> None:
    kat = Client()
    cidr = args.public_ip if "/" in args.public_ip else args.public_ip + "/32"
    body = {"allowedCidrs": [cidr]}
    if args.peer_host:
        transport = args.peer_transport.upper()
        body.update(
            peerHost=args.peer_host,
            peerTransport=transport,
            peerPort=args.peer_port or DEFAULT_PEER_PORT[args.kind][transport],
        )

    trunks = kat.list_sip_trunks(args.group_id)
    existing = trunks[0] if trunks else None  # 프로젝트당 1개
    username, password = None, None
    if existing:
        kat.update_sip_trunk(args.group_id, existing["id"], body)
        username = existing.get("sipUsername")
        print("KAT SIP 트렁크 고침:", existing["id"])
        if args.reissue:
            cred = kat.reissue_sip_trunk_credential(args.group_id, existing["id"])
            username, password = cred["sipUsername"], cred["sipPassword"]
            print("비밀번호를 새로 받았습니다(옛 비밀번호는 이제 무효)")
    else:
        created = kat.create_sip_trunk(args.group_id, {"name": NAMES[args.kind], **body})
        username, password = created["sipUsername"], created["sipPassword"]
        print("KAT SIP 트렁크 만듦:", created["id"])

    values = {"__KAT_NUMBER__": args.number, "__EXTENSION__": args.extension}
    if username:
        values["__SIP_USERNAME__"] = username
    if password:
        values["__SIP_PASSWORD__"] = password
    out = Path(args.out)
    for path in render(args.kind, out, values):
        print("설정 파일:", path)
    if not password:
        print("비밀번호 칸(__SIP_PASSWORD__)은 비워 두었습니다. 알고 있으면 직접 넣고, 모르면 --reissue 로 새로 받습니다.")

    if args.peer_host:
        try:
            kat.set_number_routing(args.group_id, args.number, {"mode": "SIP"})
            print(args.number, "-> SIP 트렁크 ->", args.peer_host)
        except KatError as e:
            print("번호별 받는 곳을 저장하지 못했습니다:", e.status, e.code, e.message)
            print("콘솔 전화번호 > 번호 상세 > 받는 곳 에서 「SIP 트렁크」를 고르거나, 트렁크의 inboundEnabled 를 켜면")
            print("받는 곳을 정하지 않은 번호가 모두 이 트렁크로 갑니다.")


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "render":
        p = argparse.ArgumentParser(prog="pbx_trunk.py render")
        p.add_argument("kind", choices=sorted(NAMES))
        p.add_argument("--out", default="kat-pbx")
        a = p.parse_args(sys.argv[2:])
        sample = {
            "__SIP_USERNAME__": "tk_example",
            "__SIP_PASSWORD__": "example-password",
            "__KAT_NUMBER__": "07012345678",
            "__EXTENSION__": "1000",
        }
        for path in render(a.kind, Path(a.out), sample):
            print("설정 파일:", path)
        return

    p = argparse.ArgumentParser(prog="pbx_trunk.py", description="내 교환기를 KAT Cloud 번호에 SIP 트렁크로 잇기")
    p.add_argument("kind", choices=sorted(NAMES))
    p.add_argument("group_id", type=int)
    p.add_argument("number", help="내 KAT 번호, 예: 07012345678")
    p.add_argument("--public-ip", required=True, help="내 교환기가 인터넷으로 나갈 때 쓰는 공인 IP(또는 CIDR)")
    p.add_argument("--peer-host", help="받는 전화를 받을 내 교환기의 공인 호스트 이름이나 IP")
    p.add_argument("--peer-transport", default="TLS", choices=["TLS", "TCP", "UDP", "tls", "tcp", "udp"])
    p.add_argument("--peer-port", type=int)
    p.add_argument("--extension", default="1000", help="받는 전화를 울릴 내선")
    p.add_argument("--out", default="kat-pbx")
    p.add_argument("--reissue", action="store_true")
    args = p.parse_args()
    try:
        connect(args)
    except KatError as e:
        sys.exit(f"{e.status} {e.code}: {e.message} {e.errors}")


if __name__ == "__main__":
    main()
