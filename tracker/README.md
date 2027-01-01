# 자체 접속 기록 (tracker)

k-apts.co.kr 방문자의 **접속 IP, 접속 일시, 본 페이지, 누른 메뉴**를 직접 기록하고, 운영자만 비밀번호로 보는 관리자 화면.
외부 통계 서비스 없이 이 폴더의 코드만으로 돈다. 서버는 Cloudflare Workers(무료), 저장은 D1(무료).

| 파일 | 역할 |
|---|---|
| `worker.js` | `POST /e` 기록 받기(IP·시각은 서버가 기록), `GET /admin` 관리자 화면, `GET /admin.csv` 내려받기, 매일 1년 지난 기록 삭제 |
| `schema.sql` | D1 테이블 |
| `../ads.py` `tracker_head()` | 사이트 모든 페이지에 들어가는 전송 코드(페이지 열람 1회 + 사이트 안 링크 클릭, 광고 클릭은 제외) |

## 설치 (한 번)
1. Cloudflare 대시보드 → Storage & Databases → D1 → 데이터베이스 `kapts_log` 만들기 → Console에 `schema.sql` 붙여 넣고 실행.
2. Workers & Pages → Create → Worker `kapts-log` → 코드 편집에 `worker.js` 붙여 넣고 Deploy.
3. Worker → Settings
   - Bindings: D1 database, 이름 `DB`, 데이터베이스 `kapts_log`
   - Variables and Secrets: Secret `ADMIN_PASSWORD`(운영자가 직접 입력)
   - Trigger events(Cron): `0 18 * * *` (매일 03:00 KST, 1년 지난 기록 삭제)
4. GitHub 저장소 Variables에 `TRACKER_URL` = `https://kapts-log.jeombbang-f9a7acf6.workers.dev` → site 워크플로 다시 실행.
5. 관리자 화면: `https://kapts-log.jeombbang-f9a7acf6.workers.dev/admin` (아이디 `adm`, 비밀번호 = ADMIN_PASSWORD)

## 기준
- 쿠키 없음. 사이트(k-apts.co.kr)에서 온 요청만 받는다(Origin 확인). 한 번에 1KB 넘는 기록은 잘라 낸다.
- 개인정보처리방침의 '접속 기록 수집' 문단은 `TRACKER_URL`이 설정되면 자동으로 들어간다(보관 1년).
- 비밀번호(ADMIN_PASSWORD)가 없거나 8자 미만이면 관리자 화면은 아무도 열 수 없다.


## 텔레그램 새 IP 알림
1. 텔레그램에서 @BotFather → /newbot 으로 봇을 만들고 토큰을 받는다.
2. Cloudflare 대시보드 > kapts-log > 설정 > 변수 및 시크릿에 `TELEGRAM_BOT_TOKEN`(비밀)으로 넣고 배포.
3. 텔레그램에서 만든 봇에게 /start 를 보낸다.
4. 관리자 화면 위쪽 "텔레그램 새 IP 알림"의 [연결] 버튼을 누른다 → 확인 메시지가 오면 끝.
처음 보는 IP가 들어올 때만 알림(위치·통신사 추정 포함), 하루 50건까지.
