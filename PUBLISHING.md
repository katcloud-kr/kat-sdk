# 공개 절차 (개발자용 체크리스트)

Python SDK 는 PyPI(`katcloud`)에 Release 로 게시한다. npm(`@katcloud/sdk`, `@katcloud/cli`)은 조직·토큰 준비 뒤 저장소 변수 `PUBLISH_NPM=true` 로 켠다.

## 1. 공개 전 확인
- [ ] 운영 API 로 한 번씩 호출해 응답 모양 확인: 그룹 생성(`POST /group` 응답이 숫자인지 `{groupId}`인지), 문자 발송 응답(`chatId` 형태), AI 발신 생성 요청 본문 필드.
- [ ] `python/src/katcloud/client.py`, `node/index.js` 의 `TODO` 주석 해결.
- [ ] 기본 주소(`studio-gateway.zerocall.kr`)를 그대로 쓸지, `api.katcloud.kr` 같은 전용 주소로 바꿀지 결정.
- [ ] 테스트: `cd python && python -m unittest discover -s tests`, `cd node && node --test test/sdk.test.js`.

## 2. 패키지 이름 확보 (한 번만)
- [ ] npm: 조직 `katcloud` 만들기 → `@katcloud/sdk`, `@katcloud/cli` 이름 사용 가능 확인.
- [ ] PyPI: 프로젝트 이름 `katcloud` 확인. PyPI 에서 이 저장소를 Trusted Publisher 로 등록(워크플로 `publish.yml`, 환경 없음).
- [ ] GitHub 저장소 Settings → Secrets → `NPM_TOKEN` (npm Automation 토큰) 추가.

## 3. 공개
- [ ] 각 package.json 의 `"private": true` 줄 삭제, 버전 `0.1.0` 확인.
- [ ] GitHub 저장소 Settings → Danger Zone → **Change visibility → Public**.
- [ ] Releases → `v0.1.0` 태그로 Release 생성 → `publish` 워크플로가 npm·PyPI 에 올린다.

## 4. 공개 후
- [ ] katcloud.kr 개발자 메뉴(`src/data/nav.ts`)에 GitHub · npm · PyPI 링크 추가, `/docs/quickstart` 에 설치 한 줄(`npm i @katcloud/sdk`, `pip install katcloud`) 추가.
- [ ] CLI 의 SDK 가져오기를 상대 경로에서 `@katcloud/sdk` 로 바꾸기(`cli/bin/kat.js` TODO).
