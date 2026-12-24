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
  referrer TEXT                       -- 열람 시 들어온 곳
);
CREATE INDEX IF NOT EXISTS hits_ts ON hits (ts);
CREATE INDEX IF NOT EXISTS hits_ip_ts ON hits (ip, ts);
