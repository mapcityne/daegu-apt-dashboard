// k-apts 자체 접속 기록 서버 (Cloudflare Workers + D1)
//
//   POST /e       사이트가 보내는 기록(페이지 열람·메뉴 클릭). IP·시각은 여기서 서버가 기록한다.
//   GET  /admin   운영자 전용 화면 (HTTP 기본 인증: 아이디 adm, 비밀번호 = ADMIN_PASSWORD)
//   POST /admin/note  IP별 메모(추정 이름) 저장·삭제 (같은 인증)
//   POST /admin/tg    텔레그램 연결 (봇에게 말을 건 내 대화방을 찾아 저장) — 새 IP가 오면 알림
//   Secret TELEGRAM_BOT_TOKEN (선택, @BotFather에서 받은 봇 토큰)
//   매일 1회      1년 지난 기록 자동 삭제 (개인정보처리방침의 보관 기간)
//
// 설정(Cloudflare 대시보드 > Workers > 이 Worker > Settings)
//   D1 바인딩  DB              (schema.sql로 만든 데이터베이스)
//   Secret     ADMIN_PASSWORD  (관리자 비밀번호, 12자 이상 권장)
//   Variable   ALLOWED_ORIGINS (선택, 기본 "https://k-apts.co.kr,https://www.k-apts.co.kr")
//   Cron       0 18 * * *      (매일 03:00 KST, 오래된 기록 삭제)

const KEEP_DAYS = 365;
const MAX_BODY = 1024;

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (url.pathname === "/e") return collect(req, env, ctx);
    if (url.pathname === "/admin" || url.pathname === "/admin.csv" || url.pathname === "/admin/note" || url.pathname === "/admin/tg") {
      if (!authorized(req, env)) {
        return new Response("로그인이 필요합니다.", {
          status: 401, headers: { "WWW-Authenticate": 'Basic realm="k-apts admin", charset="UTF-8"' } });
      }
      if (url.pathname === "/admin/note") return note(req, url, env);
      if (url.pathname === "/admin/tg") return tgSetup(req, url, env);
      return url.pathname === "/admin.csv" ? csv(url, env) : admin(req, url, env);
    }
    return new Response("not found", { status: 404 });
  },
  async scheduled(_ev, env) {
    await env.DB.prepare("DELETE FROM hits WHERE ts < ?").bind(Date.now() - KEEP_DAYS * 864e5).run();
    await env.DB.prepare("DELETE FROM seen_ips WHERE ts < ?").bind(Date.now() - KEEP_DAYS * 864e5).run();
  },
};

// ───────────── 수집 ─────────────
async function collect(req, env, ctx) {
  const origins = (env.ALLOWED_ORIGINS || "https://k-apts.co.kr,https://www.k-apts.co.kr").split(",");
  const origin = req.headers.get("Origin") || "";
  const cors = { "Access-Control-Allow-Origin": origins.includes(origin) ? origin : origins[0] };
  if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors });
  if (req.method !== "POST" || !origins.includes(origin)) return new Response(null, { status: 204, headers: cors });
  const text = (await req.text()).slice(0, MAX_BODY);
  let d;
  try { d = JSON.parse(text); } catch { return new Response(null, { status: 204, headers: cors }); }
  const kind = d.t === "click" ? "click" : "view";
  const s = (v, n) => (typeof v === "string" ? v.slice(0, n) : "");
  const cf = req.cf || {};
  const n = (v) => (typeof v === "number" && isFinite(v) ? v : undefined);
  const info = JSON.stringify({
    co: cf.country, rg: cf.region, ci: cf.city, po: cf.postalCode, tz: cf.timezone,
    la: cf.latitude, lo: cf.longitude, asn: cf.asn, isp: cf.asOrganization, colo: cf.colo,
    ua: (req.headers.get("User-Agent") || "").slice(0, 300),
    al: (req.headers.get("Accept-Language") || "").slice(0, 60),
    sc: s(d.sc, 20), vp: s(d.vp, 20), dpr: n(d.dpr), ctz: s(d.tz, 40), cl: s(d.l, 20), tp: n(d.tp),
  });
  await env.DB.prepare(
    "INSERT INTO hits (ts, ip, kind, page, section, label, target, referrer, info) VALUES (?,?,?,?,?,?,?,?,?)")
    .bind(Date.now(), req.headers.get("CF-Connecting-IP") || "", kind, s(d.p, 200),
          kind === "click" ? s(d.s, 40) : "", kind === "click" ? s(d.x, 60) : "",
          kind === "click" ? s(d.u, 200) : "", kind === "view" ? s(d.r, 200) : "", info)
    .run();
  const ip = req.headers.get("CF-Connecting-IP") || "";
  if (ip && env.TELEGRAM_BOT_TOKEN) ctx.waitUntil(newIpAlert(env, ip, req.cf || {}, s(d.p, 200), s(d.r, 200)).catch(() => {}));
  return new Response(null, { status: 204, headers: cors });
}

// ───────────── 텔레그램 알림 ─────────────
async function setting(env, k) {
  const r = await env.DB.prepare("SELECT v FROM settings WHERE k = ?").bind(k).first();
  return r ? r.v : "";
}
async function tgSend(env, chat, text) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN.trim()}/sendMessage`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: chat, text, disable_web_page_preview: true }) });
  return r.ok;
}
async function newIpAlert(env, ip, cf, page, ref) {
  // 처음 보는 IP만: seen_ips에 새로 들어간 경우에만 알림 (동시에 와도 한 번)
  const r = await env.DB.prepare("INSERT OR IGNORE INTO seen_ips (ip, ts) VALUES (?, ?)").bind(ip, Date.now()).run();
  if (!r.meta || !r.meta.changes) return;
  const chat = await setting(env, "tg_chat");
  if (!chat) return;
  // 하루 알림 상한 (봇·크롤러가 몰려도 폭주하지 않게)
  const day = new Date(Date.now() + KST).toISOString().slice(0, 10);
  const c = await env.DB.prepare("SELECT COUNT(*) n FROM seen_ips WHERE ts >= ?").bind(dayStart(day)).first();
  const n = c ? c.n : 0;
  const LIMIT = 50;
  if (n > LIMIT + 1) return;
  if (n === LIMIT + 1) return tgSend(env, chat, `오늘 새 IP가 ${LIMIT}개를 넘어 알림을 멈춥니다. 관리자 화면에서 확인하세요.`);
  const where = [cf.city, cf.region, cf.country].filter(Boolean).join(", ");
  await tgSend(env, chat, [
    `🆕 새 IP 접속 (오늘 ${n}번째)`,
    `IP: ${ip}`,
    `위치(추정): ${where || "알 수 없음"}`,
    `통신사: ${cf.asOrganization || "알 수 없음"}`,
    `시각: ${fmt(Date.now())}`,
    `페이지: ${page || "/"}`,
    ref ? `들어온 곳: ${ref}` : "",
  ].filter(Boolean).join("\n"));
}
async function tgSetup(req, url, env) {
  if (req.method !== "POST" || req.headers.get("Origin") !== url.origin) return new Response("bad request", { status: 400 });
  const page = (msg) => new Response(`<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><body style="font:15px sans-serif;padding:24px">${esc(msg)}<p><a href="/admin">관리자 화면으로</a></p>`,
    { headers: { "Content-Type": "text/html; charset=utf-8" } });
  if (!env.TELEGRAM_BOT_TOKEN) return page("TELEGRAM_BOT_TOKEN 시크릿이 아직 없습니다.");
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN.trim()}/getUpdates`);
  const j = await r.json().catch(() => ({}));
  if (!j.ok) return page("봇 토큰이 맞지 않습니다. 토큰을 다시 확인해 주세요.");
  const msgs = (j.result || []).map((u) => u.message).filter((m) => m && m.chat && m.chat.type === "private");
  if (!msgs.length) return page("봇에게 온 메시지가 없습니다. 텔레그램에서 내 봇을 열고 /start 를 보낸 뒤 다시 눌러 주세요.");
  const chat = String(msgs[msgs.length - 1].chat.id);
  await env.DB.prepare("INSERT INTO settings (k, v) VALUES ('tg_chat', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v").bind(chat).run();
  const sent = await tgSend(env, chat, "✅ k-apts 알림이 연결됐습니다. 이제 처음 보는 IP가 들어오면 여기로 알려 드립니다.");
  return page(sent ? "연결됐습니다. 텔레그램에 확인 메시지를 보냈습니다." : "대화방은 저장했지만 메시지 보내기에 실패했습니다.");
}

// ───────────── 인증 ─────────────
function authorized(req, env) {
  const pw = (env.ADMIN_PASSWORD || "").trim(); // 앞뒤 공백·줄바꿈은 무시
  if (pw.length < 8) return false; // 비밀번호를 설정하기 전에는 아무도 못 들어감
  const h = req.headers.get("Authorization") || "";
  if (!h.startsWith("Basic ")) return false;
  let dec = "";
  try { dec = new TextDecoder().decode(Uint8Array.from(atob(h.slice(6)), (c) => c.charCodeAt(0))); } catch { return false; }
  const i = dec.indexOf(":");
  return dec.slice(0, i) === (env.ADMIN_USER || "adm") && safeEqual(dec.slice(i + 1).trim(), pw);
}
function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}

// ───────────── 관리자 화면 ─────────────
const KST = 9 * 3600e3;
const fmt = (ts) => new Date(ts + KST).toISOString().replace("T", " ").slice(0, 19);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const dayStart = (ymd) => Date.parse(ymd + "T00:00:00+09:00");

function filters(url) {
  const today = new Date(Date.now() + KST).toISOString().slice(0, 10);
  const from = /^\d{4}-\d{2}-\d{2}$/.test(url.searchParams.get("from") || "") ? url.searchParams.get("from") : today;
  const to = /^\d{4}-\d{2}-\d{2}$/.test(url.searchParams.get("to") || "") ? url.searchParams.get("to") : today;
  const ip = (url.searchParams.get("ip") || "").trim().slice(0, 64);
  const kind = ["view", "click"].includes(url.searchParams.get("kind")) ? url.searchParams.get("kind") : "";
  const all = url.searchParams.get("all") === "1";
  let where = "ts >= ? AND ts < ?";
  const args = [dayStart(from), dayStart(to) + 864e5];
  if (ip) { where += " AND ip = ?"; args.push(ip); }
  else if (!all) where += " AND ip NOT IN (SELECT ip FROM ip_notes WHERE hide = 1)";
  if (kind) { where += " AND kind = ?"; args.push(kind); }
  return { today, from, to, ip, kind, all, where, args };
}

// ───────────── IP 메모 ─────────────
async function notes(env) {
  const { results } = await env.DB.prepare("SELECT ip, name, hide FROM ip_notes").all();
  return Object.fromEntries(results.map((r) => [r.ip, { name: r.name, hide: !!r.hide }]));
}
async function note(req, url, env) {
  // 다른 사이트에서 몰래 보내는 요청 차단: 이 관리자 화면에서 보낸 것만 받음
  if (req.method !== "POST" || req.headers.get("Origin") !== url.origin) return new Response("bad request", { status: 400 });
  const fd = await req.formData();
  const ip = String(fd.get("ip") || "").trim().slice(0, 64);
  const name = String(fd.get("name") || "").trim().slice(0, 40);
  const hide = fd.get("hide") ? 1 : 0;
  if (!ip) return new Response("bad request", { status: 400 });
  if (name || hide) await env.DB.prepare("INSERT INTO ip_notes (ip, name, hide, updated) VALUES (?,?,?,?) ON CONFLICT(ip) DO UPDATE SET name=excluded.name, hide=excluded.hide, updated=excluded.updated").bind(ip, name, hide, Date.now()).run();
  else await env.DB.prepare("DELETE FROM ip_notes WHERE ip = ?").bind(ip).run();
  const back = String(fd.get("back") || "");
  return new Response(null, { status: 303, headers: { Location: back.startsWith("/admin?") ? back : "/admin" } });
}

// User-Agent → 'Android · 삼성 인터넷' 같은 짧은 이름. 검색엔진 수집기는 '봇'.
function device(ua) {
  ua = ua || "";
  if (/bot|crawl|spider|slurp|yeti|daum|facebookexternalhit|headless|python|curl|wget|go-http|axios|java\//i.test(ua)) {
    const m = ua.match(/(Googlebot|bingbot|Yeti|Daum\w*|AhrefsBot|SemrushBot|GPTBot|ClaudeBot|Applebot|YandexBot|facebookexternalhit|HeadlessChrome|python[\w.-]*|curl|Go-http-client)/i);
    return "봇" + (m ? " · " + m[1] : "");
  }
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android"
    : /Windows/.test(ua) ? "Windows" : /Mac OS X|Macintosh/.test(ua) ? "Mac" : /CrOS/.test(ua) ? "ChromeOS" : /Linux/.test(ua) ? "Linux" : "기타";
  const br = /NAVER\(inapp/.test(ua) ? "네이버앱" : /KAKAOTALK/i.test(ua) ? "카카오톡" : /SamsungBrowser/.test(ua) ? "삼성 인터넷"
    : /Whale/.test(ua) ? "웨일" : /Edg\//.test(ua) ? "Edge" : /Instagram/.test(ua) ? "인스타그램" : /FBAN|FBAV/.test(ua) ? "페이스북"
    : /CriOS|Chrome\//.test(ua) ? "Chrome" : /FxiOS|Firefox/.test(ua) ? "Firefox" : /Safari/.test(ua) ? "Safari" : "기타";
  return os + " · " + br;
}
function pinfo(t) { try { return JSON.parse(t || "{}") || {}; } catch { return {}; } }
function place(i) { return [i.ci, i.rg, i.co].filter(Boolean).join(", "); }
const LABEL = { co: "국가", rg: "지역", ci: "도시", po: "우편번호", tz: "시간대(IP)", la: "위도(대략)", lo: "경도(대략)", asn: "ASN",
  isp: "통신사", colo: "Cloudflare 거점", ua: "User-Agent", al: "언어(헤더)", sc: "화면", vp: "창 크기", dpr: "화면 배율",
  ctz: "시간대(기기)", cl: "언어(기기)", tp: "터치 지점 수" };

async function admin(req, url, env) {
  const f = filters(url);
  const nm = await notes(env);
  const tgOn = !!env.TELEGRAM_BOT_TOKEN && !!(await setting(env, "tg_chat"));
  const me = req.headers.get("CF-Connecting-IP") || "";
  const back = "/admin" + (url.search || "?");
  // IP 칸: IP를 누르면 이름 메모 입력, 메모는 IP 옆에 표시, 🔍는 그 IP 기록만 보기
  const ipCell = (ip) => { const o = nm[ip] || {};
    return `<a href="#" class="ip" data-ip="${esc(ip)}" data-n="${esc(o.name || "")}" data-h="${o.hide ? 1 : ""}" title="눌러서 이름 메모·숨기기">${esc(ip)}</a>${o.name ? ` <b class="nm">${esc(o.name)}</b>` : ""}${o.hide ? ' <span class="hd">숨김</span>' : ""} <a class="f" href="${qs({ ip })}" title="이 IP 기록만 보기">🔍</a>`; };
  const q = (sql, ...a) => env.DB.prepare(sql).bind(...a);
  const [sum, rows, menus, pages, ips] = await env.DB.batch([
    q(`SELECT SUM(kind='view') v, SUM(kind='click') c, COUNT(DISTINCT ip) u FROM hits WHERE ${f.where}`, ...f.args),
    q(`SELECT ts, ip, kind, page, section, label, target, referrer, info FROM hits WHERE ${f.where} ORDER BY ts DESC LIMIT 500`, ...f.args),
    q(`SELECT section, label, target, COUNT(*) n FROM hits WHERE ${f.where} AND kind='click' GROUP BY section, label, target ORDER BY n DESC LIMIT 20`, ...f.args),
    q(`SELECT page, COUNT(*) n, COUNT(DISTINCT ip) u FROM hits WHERE ${f.where} AND kind='view' GROUP BY page ORDER BY n DESC LIMIT 20`, ...f.args),
    q(`SELECT ip, COUNT(*) n, MIN(ts) a, MAX(ts) b, MAX(info) i FROM hits WHERE ${f.where} GROUP BY ip ORDER BY n DESC LIMIT 30`, ...f.args),
  ]);
  const s = sum.results[0] || {};
  const qs = (o) => "?" + new URLSearchParams({ from: f.from, to: f.to, ip: f.ip, kind: f.kind, all: f.all ? "1" : "", ...o }).toString();
  const hidden = Object.values(nm).filter((o) => o.hide).length;
  const tbl = (head, body) => `<div class="t"><table><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr>${body}</table></div>`;
  const html = `<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>k-apts 접속 기록</title><style>
:root{--ink:#1C2A4A;--mut:#687387;--line:#E4E9F2;--bg:#F6F8FC;--blue:#3B6FD8}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif}
.w{max-width:1200px;margin:0 auto;padding:16px}h1{font-size:20px;margin:8px 0 12px}h2{font-size:15px;margin:22px 0 6px}
form{display:flex;flex-wrap:wrap;gap:8px;align-items:end;background:#fff;border:1px solid var(--line);border-radius:12px;padding:12px}
label{font-size:12px;color:var(--mut);display:flex;flex-direction:column;gap:2px}input,select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:8px}
button,.b{background:var(--blue);color:#fff;border:0;border-radius:8px;padding:7px 14px;font:inherit;text-decoration:none}
.k{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:12px 0}.k div{background:#fff;border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.k b{display:block;font-size:22px}.k span{color:var(--mut);font-size:12px}
.g{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:12px}
.t{overflow-x:auto;background:#fff;border:1px solid var(--line);border-radius:12px}table{border-collapse:collapse;width:100%}
th,td{padding:6px 10px;border-bottom:1px solid #EEF1F6;text-align:left;white-space:nowrap;font-size:13px}th{color:var(--mut);font-weight:600;background:#FAFBFD}
.nm{color:#1F7A4D;background:#E8F5EE;border-radius:6px;padding:1px 6px;font-size:12px}.f{text-decoration:none;font-size:11px}.me{background:#fff;border:1px solid var(--line);border-radius:12px;padding:8px 12px;margin:10px 0;font-size:13px}
.hd{color:#7A5A00;background:#FFF4D6;border-radius:6px;padding:1px 6px;font-size:11px}
details summary{cursor:pointer;color:var(--blue);font-size:12px}details dl{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin:6px 0;font-size:12px;white-space:normal;max-width:520px}details dt{color:var(--mut)}details dd{margin:0;word-break:break-all}
#ed{position:fixed;left:50%;top:20px;transform:translateX(-50%);background:#fff;border:1px solid var(--line);border-radius:14px;box-shadow:0 8px 30px rgba(0,0,0,.15);padding:14px 16px;z-index:9;display:none;flex-direction:column;gap:10px;min-width:300px}
#ed label{flex-direction:row;align-items:center;gap:6px;font-size:14px;color:var(--ink)}
td.l{white-space:normal;max-width:360px;word-break:break-all}a{color:var(--blue)}.c{color:#B8423A}.mut{color:var(--mut)}
</style></head><body><div class="w"><h1>k-apts 접속 기록 <span class="mut" style="font-size:13px;font-weight:400">(시각은 한국 시간, 1년 지나면 자동 삭제)</span></h1>
<form><label>시작일<input type="date" name="from" value="${f.from}"></label><label>종료일<input type="date" name="to" value="${f.to}"></label>
<label>IP<input name="ip" value="${esc(f.ip)}" placeholder="전체"></label>
<label>종류<select name="kind"><option value="">전체</option><option value="view"${f.kind === "view" ? " selected" : ""}>페이지 열람</option><option value="click"${f.kind === "click" ? " selected" : ""}>메뉴 클릭</option></select></label>
<label style="flex-direction:row;align-items:center;gap:4px"><input type="checkbox" name="all" value="1"${f.all ? " checked" : ""}>숨긴 IP 포함${hidden ? ` (${hidden}개)` : ""}</label>
<button>보기</button><a class="b" href="${qs({ from: f.today, to: f.today, ip: "", kind: "" })}">오늘</a><a class="b" href="/admin.csv${qs({})}">CSV 받기</a></form>
<div class="me">지금 이 화면을 연 IP: ${ipCell(me)} ${nm[me] && nm[me].hide ? "" : '<span class="mut">← IP를 눌러 이름을 적고 "통계에서 숨기기"를 켜면 내 접속이 기록·숫자에서 빠집니다.</span>'}
<form method="post" action="/admin/tg" style="display:inline;background:none;border:0;padding:0;margin-left:8px"><span class="mut">텔레그램 새 IP 알림: ${tgOn ? "켜짐" : env.TELEGRAM_BOT_TOKEN ? "봇에게 /start 보낸 뒤 →" : "봇 토큰 미설정"}</span> ${env.TELEGRAM_BOT_TOKEN ? `<button style="padding:3px 10px">${tgOn ? "다시 연결" : "연결"}</button>` : ""}</form></div>
<div class="k"><div><b>${s.u || 0}</b><span>접속 IP 수</span></div><div><b>${s.v || 0}</b><span>페이지 열람</span></div><div><b>${s.c || 0}</b><span>메뉴·링크 클릭</span></div></div>
<div class="g"><div><h2>많이 누른 메뉴</h2>${tbl(["위치", "메뉴", "횟수"], menus.results.map((r) =>
    `<tr><td>${esc(r.section)}</td><td class="l">${esc(r.label)} <span class="mut">${esc(r.target)}</span></td><td>${r.n}</td></tr>`).join(""))}</div>
<div><h2>많이 본 페이지</h2>${tbl(["페이지", "열람", "IP"], pages.results.map((r) =>
    `<tr><td class="l">${esc(r.page)}</td><td>${r.n}</td><td>${r.u}</td></tr>`).join(""))}</div>
</div>
<h2>접속 많은 IP</h2>${tbl(["IP", "기록", "처음", "마지막", "지역", "통신사", "기기"], ips.results.map((r) => { const i = pinfo(r.i);
    return `<tr><td>${ipCell(r.ip)}</td><td>${r.n}</td><td>${fmt(r.a).slice(5, 16)}</td><td>${fmt(r.b).slice(5, 16)}</td><td>${esc(place(i))}</td><td>${esc(i.isp || "")}</td><td>${esc(i.ua ? device(i.ua) : "")}</td></tr>`; }).join(""))}
<h2>접속 기록 (최근 500건)</h2>${tbl(["일시", "IP", "지역", "통신사", "기기", "종류", "페이지", "누른 메뉴", "이동한 곳 / 들어온 곳", "상세"], rows.results.map((r) => { const i = pinfo(r.info);
    const dl = Object.keys(LABEL).filter((k) => i[k] !== undefined && i[k] !== "" && i[k] !== null).map((k) => `<dt>${LABEL[k]}</dt><dd>${esc(i[k])}</dd>`).join("");
    return `<tr><td>${fmt(r.ts)}</td><td>${ipCell(r.ip)}</td><td>${esc(place(i))}</td><td>${esc(i.isp || "")}</td><td>${esc(i.ua ? device(i.ua) : "")}</td>
<td>${r.kind === "click" ? '<span class="c">클릭</span>' : "열람"}</td>
<td class="l">${esc(r.page)}</td><td class="l">${r.kind === "click" ? esc((r.section ? r.section + " › " : "") + r.label) : ""}</td>
<td class="l mut">${esc(r.kind === "click" ? r.target : r.referrer)}</td><td>${dl ? `<details><summary>보기</summary><dl>${dl}</dl></details>` : ""}</td></tr>`; }).join(""))}
<form id="ed" method="post" action="/admin/note"><b id="edip"></b><input type="hidden" name="ip"><input type="hidden" name="back" value="${esc(back)}">
<label>이름(추정) <input name="name" maxlength="40" placeholder="예: 나, 아내, 회사" style="flex:1"></label>
<label><input type="checkbox" name="hide" value="1"> 통계에서 숨기기 (내 접속 등)</label>
<div style="display:flex;gap:8px;justify-content:flex-end"><button type="button" id="edx" style="background:#E4E9F2;color:var(--ink)">취소</button><button>저장</button></div>
<span class="mut" style="font-size:12px">이름을 비우고 숨기기도 끄면 메모가 지워집니다.</span></form>
<script>var ed=document.getElementById("ed");document.addEventListener("click",function(e){var a=e.target.closest("a.ip");if(!a)return;e.preventDefault();
ed.ip.value=a.dataset.ip;ed.name.value=a.dataset.n;ed.hide.checked=!!a.dataset.h;document.getElementById("edip").textContent=a.dataset.ip;ed.style.display="flex";ed.name.focus();});
document.getElementById("edx").onclick=function(){ed.style.display="none";};</script>
</div></body></html>`;
  return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex" } });
}

async function csv(url, env) {
  const f = filters(url);
  const nm = await notes(env);
  const { results } = await env.DB.prepare(
    `SELECT ts, ip, kind, page, section, label, target, referrer, info FROM hits WHERE ${f.where} ORDER BY ts LIMIT 50000`).bind(...f.args).all();
  const cell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const keys = Object.keys(LABEL);
  const lines = [["일시", "IP", "이름(메모)", "기기", "종류", "페이지", "위치", "메뉴", "이동한 곳", "들어온 곳", ...keys.map((k) => LABEL[k])].join(",")]
    .concat(results.map((r) => { const i = pinfo(r.info);
      return [fmt(r.ts), r.ip, (nm[r.ip] || {}).name || "", i.ua ? device(i.ua) : "", r.kind === "click" ? "클릭" : "열람", r.page, r.section, r.label, r.target, r.referrer,
        ...keys.map((k) => i[k])].map(cell).join(","); }));
  return new Response("\uFEFF" + lines.join("\n"), { headers: {
    "Content-Type": "text/csv; charset=utf-8", "Content-Disposition": `attachment; filename="k-apts-log-${f.from}_${f.to}.csv"`, "Cache-Control": "no-store" } });
}
