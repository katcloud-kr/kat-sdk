# @katcloud/cli

한국에이아이통신(주) KAT Cloud 를 터미널에서 쓰는 `kat` 명령입니다. Node 18.17 이상.

```bash
npm install -g @katcloud/cli
# 또는 macOS·Linux Homebrew: brew install katcloud-kr/tap/kat
kat login
kat numbers list
kat sms send --from 07012345678 --to 01098765432 --text "안녕하세요"
kat calls list --group 1 --limit 5
kat calls transcript <통화ID> --group 1          # 대화 내용
kat calls recording <통화ID> --group 1 -o call.wav   # 녹음 받기 (--track customer|agent)
```

- API 키: `kat login` 으로 저장하거나 환경 변수 `KATCLOUD_API_KEY`(또는 `KAT_API_KEY`)를 씁니다.
- API 문서: https://katcloud.kr/docs/api
- 저장소: https://github.com/katcloud-kr/kat-sdk
