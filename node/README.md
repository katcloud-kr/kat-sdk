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
