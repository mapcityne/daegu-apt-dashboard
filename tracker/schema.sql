-- k-apts 접속 기록 (Cloudflare D1)
CREATE TABLE IF NOT EXISTS hits (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  ts       INTEGER NOT NULL,          -- 접속 시각 (UTC 밀리초, 화면에선 한국 시간으로 표시)
  ip       TEXT    NOT NULL,          -- 접속 IP
  kind     TEXT    NOT NULL,          -- view(페이지 열람) / click(메뉴·링크 클릭)
  page     TEXT,                      -- 열람한 페이지 또는 클릭이 일어난 페이지
  section  TEXT,                      -- 클릭한 메뉴의 위치(header, nav, 섹션 제목 등)
  label    TEXT,                      -- 클릭한 메뉴 글자
  target   TEXT,                      -- 클릭해서 이동한 주소
  referrer TEXT,                      -- 열람 시 들어온 곳
  info     TEXT DEFAULT ''            -- JSON: 대략적 위치·통신사·기기(User-Agent)·화면 크기·언어·시간대
);
CREATE INDEX IF NOT EXISTS hits_ts ON hits (ts);
CREATE INDEX IF NOT EXISTS hits_ip_ts ON hits (ip, ts);

-- IP별 메모(추정 이름). 관리자 화면에서 IP를 눌러 입력
CREATE TABLE IF NOT EXISTS ip_notes (
  ip      TEXT PRIMARY KEY,
  name    TEXT NOT NULL,
  hide    INTEGER NOT NULL DEFAULT 0,  -- 1이면 통계에서 숨김(내 IP 등)
  updated INTEGER NOT NULL
);

-- 한 번이라도 들어온 IP (새 IP 텔레그램 알림용)
CREATE TABLE IF NOT EXISTS seen_ips (ip TEXT PRIMARY KEY, ts INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS seen_ips_ts ON seen_ips(ts);
-- 설정값 (tg_chat: 알림 받을 텔레그램 대화방)
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT NOT NULL);
