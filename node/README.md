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
