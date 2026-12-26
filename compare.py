"""부동산원 주간 시세와 실거래가를 같은 기간 기준으로 나란히 비교하는 부분 + 시군구 색칠 지도.

기간을 맞춘다: 이번 주 · 1개월 · 3개월 · 1년
- 부동산원: 주간 지수의 1주·4주·13주·52주 변동률
- 실거래: 이번 주·1개월 = 최근 7일·30일 계약을 바로 앞 같은 길이 기간과 같은 단지·같은 면적끼리 비교한 변동률의 중위값
          3개월·1년 = 월간 동일단지 가격지수의 '최근 3개월 평균 ÷ 3개월 전(12개월 전) 3개월 평균 − 1'
                      (analysis.index_change, 기준월은 신고기한 전 잠정)
모든 숫자 옆에 ? 설명을 달고, 표 머리에 기준 구간을 적는다.
"""
import json
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

PERIODS = [("1주", "이번 주", 7, 1), ("1개월", "1개월", 30, 4), ("3개월", "3개월", None, 13), ("1년", "1년", None, 52)]
MIN_PAIRS = 30
GEO_FILE = Path(__file__).with_name("site_geo") / "sgg.json"
GEO_NOTE = ("지도 경계: 통계청 SGIS 행정동 경계(공공누리 제1유형)를 "
            '<a href="https://github.com/vuski/admdongkor" rel="nofollow">vuski/admdongkor</a>(CC BY 4.0)에서 받아 시군구로 합침.')


def e(x):
    return escape(str(x))


# ───────────────────────── 숫자 만들기 ─────────────────────────
def _pairs(b, end, days):
    """최근 days일과 바로 앞 같은 길이 기간의 같은 단지·면적 중위가 변동률(평형키별 Series)."""
    cs = end - pd.Timedelta(days=days - 1)
    pe = cs - pd.Timedelta(days=1)
    ps = pe - pd.Timedelta(days=days - 1)
    cur = b[(b["계약일자"] >= cs) & (b["계약일자"] <= end)]
    prv = b[(b["계약일자"] >= ps) & (b["계약일자"] <= pe)]
    m1 = cur.groupby("평형키", observed=True)["거래금액"].median()
    m0 = prv.groupby("평형키", observed=True)["거래금액"].median()
    j = m1.index.intersection(m0.index)
    return (m1[j] / m0[j] - 1) * 100


def trade_periods(t_px, end, sido, pool=None):
    """시도 하나의 거래(해제·직거래 제외)로 시도·시군구별 1주·1개월·3개월 변동률.
    pool(dict)을 주면 전국 계산용으로 기간별 평형 변동률을 모은다. → {코드: {기간: 값 또는 nan}}"""
    out = {}
    b = t_px[["평형키", "계약일자", "거래금액", "시군구코드"]]
    b = b[b["계약일자"] > end - pd.Timedelta(days=70)]
    for key, _, days, _ in PERIODS:
        if not days:
            continue
        ch = _pairs(b, end, days)
        if pool is not None:
            pool.setdefault(key, []).append(ch.values)
        sg = b.drop_duplicates("평형키").set_index("평형키")["시군구코드"].astype(str)
        for code, v in [(sido, ch)] + list(ch.groupby(sg.reindex(ch.index).values)):
            r = out.setdefault(code, {})
            r[key] = float(v.median()) if len(v) >= MIN_PAIRS else np.nan
            r[key + "_n"] = int(len(v))
            if len(v) >= MIN_PAIRS:
                r[key + "_lo"], r[key + "_hi"] = boot_ci(v.values)
    return out


_RNG = np.random.default_rng(20261226)


def boot_ci(v, b=300):
    """중위값의 95% 범위(부트스트랩): 같은 단지·면적 변동률을 다시 뽑아 중위값을 b번 계산."""
    v = np.asarray(v, dtype=float)
    n = len(v)
    if n > 4000:  # 큰 표본은 일부만 뽑아도 범위가 같다
        v = _RNG.choice(v, 4000, replace=False)
        n = 4000
    med = np.median(v[_RNG.integers(0, n, (b, n))], axis=1)
    return float(np.percentile(med, 2.5)), float(np.percentile(med, 97.5))


def pool_national(pool):
    r = {}
    for key, arrs in pool.items():
        a = np.concatenate(arrs) if arrs else np.array([])
        r[key] = float(np.median(a)) if len(a) >= MIN_PAIRS else np.nan
        r[key + "_n"] = int(len(a))
        if len(a) >= MIN_PAIRS:
            r[key + "_lo"], r[key + "_hi"] = boot_ci(a)
    return r


def tcell(ctx, code, key):
    """실거래 숫자 칸: 표본 수·95% 범위를 말풍선으로, 범위가 0을 넘나들면 '판단 유보'(흐리게), 최근 값은 잠정."""
    v = trade_val(ctx, code, key)
    if key not in ("1주", "1개월"):
        h = pc(v, 1)
        return f'<span class="pre" title="월간 지수, 기준월은 신고기한 전 잠정치">{h}</span>' if v is not None and pd.notna(v) else h
    t = ctx.TM.get(code) or {}
    n = t.get(key + "_n", 0)
    if v is None or pd.isna(v):
        return f'<span class="na" title="비교할 같은 단지·면적 {n}곳 (30곳 미만이라 값을 내지 않음)">-</span>'
    lo, hi = t.get(key + "_lo"), t.get(key + "_hi")
    unsure = lo is not None and lo < 0 < hi
    tip = f"비교 {n:,}곳 · 95% 범위 {lo:+.1f}~{hi:+.1f}% · 신고기한 전 잠정" + (" · 범위가 0을 넘나들어 판단 유보" if unsure else "")
    return f'<span class="pre{" unsure" if unsure else ""}" title="{e(tip)}">{pc(v, 1)}</span>'



def reb_metrics(P, code):
    """부동산원 지수 → 이번 주·1개월·3개월·1년·올해 변동률, 지난주 변동률, 연속 상승·하락 주수."""
    if P is None or code not in P.index:
        return None
    s = P.loc[code].dropna()
    if len(s) < 3:
        return None
    w = s.index[-1]

    def back(n):
        return (s.iloc[-1] / s.iloc[-1 - n] - 1) * 100 if len(s) > n else np.nan
    wk = (s / s.shift(1) - 1) * 100
    r = {"주": w, "1주": back(1), "1개월": back(4), "3개월": back(13), "1년": back(52), "지난주": wk.iloc[-2], "s": s}
    prev_year = s[s.index.year < w.year]
    r["올해"] = (s.iloc[-1] / prev_year.iloc[-1] - 1) * 100 if len(prev_year) else np.nan
    sign = np.sign(wk.round(2).dropna())
    cur = sign.iloc[-1]
    n = 0
    for v in reversed(sign.values):
        if v != cur:
            break
        n += 1
    r["연속"] = int(n * cur)  # +4: 4주 연속 상승, -4: 4주 연속 하락, 0: 보합
    return r


# ───────────────────────── 글자 ─────────────────────────
def pc(v, d=2, plain=False):
    """변동률 표기: 0이면 부호 없이, 오르면 빨강 내리면 파랑."""
    if v is None or pd.isna(v):
        return '<span class="na">-</span>' if not plain else "-"
    r = round(float(v), d) or 0.0
    t = f"{r:+.{d}f}%" if r else f"{0:.{d}f}%"
    if plain:
        return t
    return f'<span class="{"up" if r > 0 else "down" if r < 0 else "flat"}">{t}</span>'


def josa(w, a="이", b="가"):
    ch = str(w)[-1]
    return a if "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 else b


def news_line(name, m, what="아파트값"):
    """뉴스 문장처럼: '서울 아파트값 0.11% 하락 · 4주 연속 하락 · 낙폭 0.01%p 확대'."""
    if not m:
        return ""
    v, p = round(m["1주"], 2), round(m["지난주"], 2)
    head = f"{name} {what} " + (f"{abs(v):.2f}% {'상승' if v > 0 else '하락'}" if v else "보합")
    bits = []
    n = m["연속"]
    if abs(n) >= 2:
        bits.append(f"{abs(n)}주 연속 {'상승' if n > 0 else '하락'}")
    elif n and p and np.sign(p) != np.sign(v):
        bits.append(f"{'상승' if v > 0 else '하락'} 전환")
    if v and p and np.sign(p) == np.sign(v):
        d = round(abs(v) - abs(p), 2)
        word = "오름폭" if v > 0 else "낙폭"
        bits.append(f"{word} {abs(d):.2f}%p {'확대' if d > 0 else '축소'}" if d else f"{word} 유지")
    return head + "".join(f" · {b}" for b in bits)


def q(text):
    """? 아이콘: 누르면 계산 방법·기준이 열린다(자바스크립트 없이 동작)."""
    return f'<details class="q"><summary aria-label="설명 보기">?</summary><div>{text}</div></details>'


def d(t):
    return f"{t:%-m.%-d}" if t is not None else ""


def basis_cells(ctx):
    """비교표 머리 셋째 줄: 칸마다 기준 구간."""
    w, end, ref = ctx.wk, ctx.data_end, ctx.ref
    out = []
    for key, _, days, n in PERIODS:
        r = f"{n}주 · {d(w - pd.Timedelta(weeks=n))} 대비" if w is not None else ""
        if key == "1주" and w is not None:
            r = f"{d(w)} vs {d(w - pd.Timedelta(weeks=1))}"
        if key == "1년" and w is not None:
            r = f"52주 · {w - pd.Timedelta(weeks=52):%y.%-m.%-d} 대비"
        if days:
            cs = end - pd.Timedelta(days=days - 1)
            pe = cs - pd.Timedelta(days=1)
            t = f"{d(cs)}~{d(end)} vs {d(pe - pd.Timedelta(days=days - 1))}~{d(pe)} 계약"
        elif ref is not None:
            m = 3 if key == "3개월" else 12
            t = f"지수 3개월 평균 {span3(ref)} vs {span3(ref - pd.DateOffset(months=m))}"
        else:
            t = ""
        out.append((r, t))
    return out


def span3(ref):
    """기준월 포함 3개월 구간 이름: 2026-11 → '26.9~11월'."""
    a = ref - pd.DateOffset(months=2)
    return f"{a:%y.%-m}~{ref:%-m}월" if a.year == ref.year else f"{a:%y.%-m}~{ref:%y.%-m}월"


def trade_val(ctx, code, key):
    if key in ("1주", "1개월"):
        return (ctx.TM.get(code) or {}).get(key)
    return (ctx.Y3 if key == "3개월" else ctx.Y1).get(code)


# ───────────────────────── 비교표 ─────────────────────────
def compare_table(rows, ctx, cls=""):
    """rows: [(코드, 이름, 링크)]. 기간마다 [부동산원 | 실거래] 두 칸, 머리 셋째 줄에 기준 구간."""
    RM = ctx.RM
    bc = basis_cells(ctx)
    head = ("<tr><th rowspan='3'>지역</th>" + "".join(f"<th colspan='2'>{lab}</th>" for _, lab, _, _ in PERIODS)
            + "</tr><tr>" + "<th class='src-r'>부동산원</th><th class='src-t'>실거래</th>" * len(PERIODS) + "</tr>"
            + "<tr class='basis'>" + "".join(f"<th class='src-r'>{e(r)}</th><th>{e(t)}</th>" for r, t in bc) + "</tr>")
    body = []
    for code, name, href in rows:
        rm = RM.get(code) or {}
        tv = {k: trade_val(ctx, code, k) for k, *_ in PERIODS}
        if not rm and all(v is None or pd.isna(v) for v in tv.values()):
            continue
        cells = []
        for key, _, _, _ in PERIODS:
            cells.append(f"<td class='src-r'>{pc(rm.get(key))}</td><td class='src-t'>{tcell(ctx, code, key)}</td>")
        nm = f'<a href="{href}">{e(name)}</a>' if href else e(name)
        body.append(f"<tr><td>{nm}</td>{''.join(cells)}</tr>")
    if not body:
        return ""
    return (f'<div class="tbl"><table class="cmp {cls}"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table></div>'
            '<p class="cmp-note"><b class="src-r">부동산원</b>: 주간 표본 시세 조사의 1주·4주·13주·52주 변동. '
            '<b class="src-t">실거래</b>: 이번 주·1개월은 최근 7일·30일 계약을 바로 앞 같은 길이 기간과 같은 단지·같은 면적끼리 '
            '비교한 변동률의 중위값, 3개월·1년은 월간 동일단지 가격지수 변동. '
            f'비교 단지·면적이 {MIN_PAIRS}곳 미만이면 -로 둡니다. 실거래 숫자에 마우스를 올리면 비교 단지 수와 95% 범위가 보이고, '
            '범위가 0을 넘나드는 값은 흐리게(판단 유보) 표시합니다. 점선 밑줄은 신고기한(30일) 전 잠정치입니다. '
            '<a href="/index.html#basis">작성 기준 전체</a></p>')


# ───────────────────────── 작은 그래프 ─────────────────────────
def spark(s, color, label, n=52):
    s = s.dropna().iloc[-n:]
    if len(s) < 2:
        return ""
    W, H = 400, 64
    lo, hi = float(s.min()), float(s.max())
    pad = (hi - lo) * 0.15 or 0.5
    lo, hi = lo - pad, hi + pad
    pts = " ".join(f"{i * W / (len(s) - 1):.1f},{H - 12 - (v - lo) / (hi - lo) * (H - 18):.1f}" for i, v in enumerate(s))
    a, b = s.index[0], s.index[-1]
    return (f'<svg class="spark" viewBox="0 0 {W} {H}" role="img" aria-label="{e(label)}">'
            f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.2" vector-effect="non-scaling-stroke"/>'
            f'<text x="0" y="{H - 1}" class="xl">{a:%y.%m}</text><text x="{W}" y="{H - 1}" class="xl" text-anchor="end">'
            f'{b:%y.%m}</text></svg>')


# ───────────────────────── 시군구 색칠 지도 ─────────────────────────
_GEO = None


def geo():
    global _GEO
    if _GEO is None:
        _GEO = json.loads(GEO_FILE.read_text(encoding="utf-8")) if GEO_FILE.exists() else {}
    return _GEO


UP = ["#fde0dc", "#f7a99f", "#e8695c", "#c0362c"]
DN = ["#dce8fb", "#a6c4f2", "#5e8fe0", "#1f5fbf"]
FLAT, NONE = "#eceef2", "#f7f8fa"


def color(v, bins):
    if v is None or pd.isna(v):
        return NONE
    a = abs(v)
    if a < bins[0] / 2:
        return FLAT
    k = sum(a >= b for b in bins[1:])
    return (UP if v > 0 else DN)[k]


def rdp(pts, eps):
    """선 단순화(Douglas-Peucker): 화면에서 eps 픽셀보다 작은 굴곡은 없앤다."""
    if len(pts) < 4:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        L = (dx * dx + dy * dy) ** 0.5
        best, bi = -1.0, -1
        for i in range(a + 1, b):
            x0, y0 = pts[i]
            # 닫힌 고리(처음=끝)는 선분 대신 그 점까지의 거리
            dd = abs(dy * x0 - dx * y0 + x2 * y1 - y2 * x1) / L if L > 1e-9 else ((x0 - x1) ** 2 + (y0 - y1) ** 2) ** 0.5
            if dd > best:
                best, bi = dd, i
        if best > eps:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def map_svg(codes, metrics, names, href, W=720, labels=True, focus=None, tol=0.8, mid="", min_ring=0.0):
    """codes: 그릴 시군구 코드, metrics: [(제목, {코드: 값}, 구간, 소수자리)], names: 코드→이름, href: 코드→링크.
    첫 지표로 색을 칠해 두고(자바스크립트 없이도 보임), 위 단추로 지표를 바꾼다."""
    G = geo()
    codes = [c for c in codes if c in G]
    if not codes or not metrics:
        return ""
    xs = [p[0] for c in codes for r in G[c]["r"] for p in r]
    ys = [p[1] for c in codes for r in G[c]["r"] for p in r]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    k = np.cos(np.radians((y0 + y1) / 2))
    sc = (W - 8) / max((x1 - x0) * k, 1e-6)
    H = int((y1 - y0) * sc) + 8

    def P(p):
        return (4 + (p[0] - x0) * k * sc, 4 + (y1 - p[1]) * sc)
    nd = 0 if W / max(sc, 1) > 0 and tol >= 1.5 else 1
    shapes, texts = [], []
    for c in codes:
        d, area = [], 0.0
        for ring in G[c]["r"]:
            pts = rdp([P(p) for p in ring], tol)
            if len(pts) < 3:
                continue
            ra = abs(sum(pts[i][0] * pts[i - 1][1] - pts[i - 1][0] * pts[i][1] for i in range(len(pts)))) / 2
            if ra < min_ring:
                continue  # 지도 크기에 비해 아주 작은 섬은 생략
            area += ra
            d.append("M" + "L".join(f"{x:.{nd}f} {y:.{nd}f}".replace(".0 ", " ") for x, y in pts) + "Z")
        if not d:
            continue
        vals = [m[1].get(c) for m in metrics]
        tip = f"{names.get(c, c)}\n" + "\n".join(f"{m[0]}: {pc(v, m[3], plain=True)}" for m, v in zip(metrics, vals))
        data = " ".join(f'data-v{i}="{"" if v is None or pd.isna(v) else round(float(v), 3)}"' for i, v in enumerate(vals))
        cls = ' class="on"' if c == focus else ""
        shapes.append(f'<a href="{href(c)}"{cls}><path d="{"".join(d)}" fill="{color(vals[0], metrics[0][2])}" {data}>'
                      f"<title>{e(tip)}</title></path></a>")
        if labels and area > 900:
            cx, cy = P(G[c]["c"])
            fs = 11 if area > 4000 else 9.5
            nm = names.get(c, c).split()[-1]
            texts.append(f'<text x="{cx:.1f}" y="{cy:.1f}" font-size="{fs}" text-anchor="middle">{e(nm)}</text>')
    tabs = "".join(f'<button type="button" data-k="{i}" aria-pressed="{"true" if i == 0 else "false"}">{e(m[0])}</button>'
                   for i, m in enumerate(metrics))
    bins = json.dumps([m[2] for m in metrics])
    legend = "".join(f'<i style="background:{c}"></i>' for c in reversed(DN)) + f'<i style="background:{FLAT}"></i>' + "".join(
        f'<i style="background:{c}"></i>' for c in UP)
    return (f'<figure class="kmap" data-bins=\'{bins}\'>{mid}<div class="kmap-tabs" role="group" aria-label="지도에 칠할 지표">{tabs}</div>'
            f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="시군구별 변동률 지도">{"".join(shapes)}'
            f'<g class="lb" aria-hidden="true">{"".join(texts)}</g></svg>'
            f'<div class="kmap-legend"><span>하락</span>{legend}<span>상승</span>'
            f'<span class="kmap-range" data-k="0">{legend_text(metrics[0])}</span><i class="na-sw"></i><span>자료 없음</span></div>'
            f'<figcaption>시군구를 누르면 그 지역 페이지로 갑니다. 마우스를 올리면 숫자가 보입니다. {GEO_NOTE}</figcaption></figure>')


def legend_text(m):
    b = m[2]
    return f"(색 구간 ±{b[0]}·{b[1]}·{b[2]}·{b[3]}%)"


MAP_JS = """<script>(function(){var U=%s,D=%s,F='%s',N='%s';
function col(v,b){if(v===''||v==null)return N;v=+v;var a=Math.abs(v);if(a<b[0]/2)return F;var k=0;for(var i=1;i<b.length;i++)if(a>=b[i])k++;return (v>0?U:D)[k];}
window.kmapInit=function(root){(root||document).querySelectorAll('figure.kmap').forEach(function(f){if(f.dataset.on)return;f.dataset.on=1;var B=JSON.parse(f.getAttribute('data-bins'));
f.querySelectorAll('.kmap-tabs button').forEach(function(t){t.addEventListener('click',function(){var k=+t.dataset.k;
f.querySelectorAll('.kmap-tabs button').forEach(function(x){x.setAttribute('aria-pressed',x===t?'true':'false');});
f.querySelectorAll('path').forEach(function(p){p.setAttribute('fill',col(p.getAttribute('data-v'+k),B[k]));});
var r=f.querySelector('.kmap-range');if(r)r.textContent='(색 구간 ±'+B[k].join('·')+'%%)';});});});};
window.kmapInit(document);})();</script>""" % (
    json.dumps(UP), json.dumps(DN), FLAT, NONE)

CSS = """<style>
.cmp th,.cmp td{text-align:right;white-space:nowrap}.cmp th:first-child,.cmp td:first-child{text-align:left}
.cmp .src-r{background:#f5f8fd}.cmp thead th[colspan]{text-align:center;border-bottom:1px solid #e3e7ee}
th.src-r,b.src-r{color:#1f5fbf}th.src-t,b.src-t{color:#a5352b}.cmp-note{font-size:12px;color:#5b6472;line-height:1.6}
.up{color:#c0362c}.down{color:#1f5fbf}.flat,.na{color:#7b8494}
.duo{display:flex;flex-wrap:wrap;gap:18px;margin:14px 0}.duo>section{flex:1 1 400px;min-width:0;border:1px solid #dfe3ea;border-radius:14px;padding:18px 20px;background:#fff}
.duo>section.r{background:#fbfcfe}.duo h2{margin:0;font-size:18px}.duo h2 small{font-weight:500;color:#5b6472;font-size:13px;margin-left:4px}
.duo .tag{font-size:12px;color:#5b6472;background:#eef2f8;border-radius:999px;padding:2px 10px;white-space:nowrap}
.duo .hd{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:14px 0 4px}.kpis div{min-width:0}
.kpis span{display:block;font-size:12px;color:#5b6472}.kpis b{font-size:22px;font-weight:700}
.spark{width:100%;height:64px;display:block;margin:6px 0 8px}.spark .xl{font-size:10px;fill:#7b8494}
.duo .rows{display:grid;grid-template-columns:1fr 1fr;gap:0 18px}.duo .rows a,.duo .rows div{display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #eef0f3;font-size:14px;color:inherit}
.duo h3{font-size:13px;color:#3a4252;margin:12px 0 2px}.duo .foot{font-size:12px;color:#5b6472;margin:10px 0 0;line-height:1.6}
.headline-news{font-size:15px;line-height:1.7;margin:4px 0 0;padding-left:0;list-style:none}.headline-news li{margin:2px 0}
.kmap{margin:12px 0}.kmap svg{width:100%;height:auto;max-height:760px;display:block;margin:0 auto}.kmap path{stroke:#fff;stroke-width:.7}
.kmap a:hover path,.kmap a:focus path{stroke:#1b2230;stroke-width:1.6}.kmap a.on path{stroke:#1b2230;stroke-width:2.2}
.kmap .lb text{fill:#1b2230;paint-order:stroke;stroke:#fff;stroke-width:2.6px;pointer-events:none;font-weight:600}
.kmap-tabs{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}.kmap-tabs button{font:inherit;font-size:13px;border:1px solid #cfd6e2;background:#fff;border-radius:999px;padding:6px 12px;cursor:pointer;min-height:36px}
.kmap-tabs button[aria-pressed=true]{background:#1b2230;color:#fff;border-color:#1b2230}
.kmap-legend{display:flex;align-items:center;gap:3px;flex-wrap:wrap;font-size:12px;color:#5b6472;margin-top:6px}.kmap-legend i{width:18px;height:10px;display:inline-block}
.kmap-legend span{margin:0 4px}.kmap-legend .na-sw{background:#f7f8fa;border:1px solid #dfe3ea;margin-left:8px}.kmap figcaption{font-size:12px;color:#5b6472;margin-top:4px;line-height:1.6}
.q{display:inline-block;position:relative;vertical-align:middle;margin-left:4px;font-family:inherit}
.q summary{list-style:none;cursor:pointer;width:17px;height:17px;border-radius:50%;border:1px solid #9aa6b8;color:#5b6472;font-size:11px;font-weight:700;line-height:16px;text-align:center}
.q summary::-webkit-details-marker{display:none}.q[open] summary{background:#1b2230;color:#fff;border-color:#1b2230}
.q>div{position:absolute;z-index:20;top:24px;left:-10px;width:min(300px,80vw);background:#fff;border:1px solid #cfd6e2;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.14);padding:10px 12px;font-size:12.5px;line-height:1.6;color:#1b2230;font-weight:400;white-space:normal;text-align:left;letter-spacing:0}
h1 .q{font-size:15px}.cmp .basis th{font-size:11px;font-weight:400;color:#5b6472;white-space:normal;line-height:1.35;text-align:center}
.kpis em{display:block;font-style:normal;font-size:11px;color:#7b8494}.duo .rows.two{margin-top:10px}.duo .rows.two>div{display:block;padding:0;border:0}
.def td,.def th{text-align:left;vertical-align:top;white-space:normal;font-size:13px;line-height:1.55}.board-h{font-size:15px;color:#5b6472;font-weight:500;margin:18px 0 0}
.lead.gap{background:#fff8e6;border-radius:10px;padding:10px 14px}
.pre{border-bottom:1px dotted #9aa6b8;cursor:help}.unsure{opacity:.45}
@media(max-width:640px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.duo .rows{grid-template-columns:1fr}}
</style>"""


# ───────────────────────── 페이지 조각 ─────────────────────────
class Ctx:
    """페이지 조각이 쓰는 숫자 모음. RM/JM: 코드→부동산원 매매/전세 지표, TM: 코드→실거래 기간 변동,
    Y1: 코드→실거래 1년, names: 코드→짧은 이름(시군구명), full: 코드→'서울 강남구', P: 부동산원 매매 지수 표."""

    def __init__(self, RM, JM, TM, Y1, names, full, P, Y3=None, wk=None, data_end=None, ref=None):
        self.RM, self.JM, self.TM, self.Y1, self.names, self.full, self.P = RM, JM, TM, Y1, names, full, P
        self.Y3, self.wk, self.data_end, self.ref = Y3 or {}, wk, data_end, ref

    def metrics(self):
        """지도 단추: 같은 기간끼리 부동산원·실거래."""
        g = lambda D, k: {c: (v or {}).get(k) for c, v in D.items()}  # noqa: E731
        return [("부동산원 이번 주", g(self.RM, "1주"), [0.02, 0.05, 0.1, 0.2], 2),
                ("부동산원 1개월(4주)", g(self.RM, "1개월"), [0.05, 0.15, 0.3, 0.6], 2),
                ("실거래 1개월(30일)", g(self.TM, "1개월"), [0.5, 1, 2, 4], 1),
                ("실거래 3개월(월간 지수)", dict(self.Y3), [0.5, 1, 2, 4], 1),
                ("부동산원 1년", g(self.RM, "1년"), [0.5, 2, 5, 10], 2),
                ("실거래 1년", dict(self.Y1), [0.5, 2, 5, 10], 1)]


def news_list(ctx, code, name):
    """매매·전세 뉴스 문장 두 줄."""
    out = []
    m, j = ctx.RM.get(code), ctx.JM.get(code)
    if m:
        out.append(news_line(name, m, "아파트값") + (f" · 올해 누계 {pc(m['올해'], 2, plain=True)}" if pd.notna(m.get("올해")) else ""))
    if j:
        out.append(news_line(name, j, "아파트 전셋값"))
    return "".join(f"<li>{e(x)}</li>" for x in out if x)


def region_block(ctx, code, name, kids, parents, focus=None, map_codes=None, up="../", chart_html=""):
    """시도·시군구 페이지의 '부동산원 주간 시세 · 실거래 비교' 구역."""
    m = ctx.RM.get(code)
    if not m and not ctx.TM.get(code):
        return ""
    when = f"부동산원 {m['주']:%-m월 %-d일} 기준" if m else ""
    rows = [(code, name, None)] + [(c, n, f"{up}index.html" if c == "00" else f"{up}r/{c}.html") for c, n in parents] + [
        (c, n, f"{c}.html") for c, n in kids]
    mp = map_svg(map_codes or [], ctx.metrics(), ctx.names, lambda c: f"{c}.html", focus=focus) if map_codes else ""
    nl = news_list(ctx, code, name)
    return (f"<h2 id='reb'>{e(name)} 시세 동향 · 부동산원과 실거래 비교</h2>"
            + (f"<p class='sub'>{when}. 같은 기간(이번 주·1개월·3개월·1년)으로 맞춰 두 자료를 나란히 놓았습니다.</p>" if when else "")
            + (f"<ul class='headline-news'>{nl}</ul>" if nl else "")
            + compare_table(rows, ctx)
            + (f"<h3>시군구 지도</h3>{mp}" if mp else "")
            + chart_html + CSS + MAP_JS)


def board(tiles):
    """상황판: [(제목, 큰 숫자 html, 설명 html, 출처)]"""
    return '<div class="board">' + "".join(
        f'<div class="tile"><span class="t">{e(t)}</span><b>{v}</b><span class="d">{d}</span><span class="s">{e(s)}</span></div>'
        for t, v, d, s in tiles) + "</div>"


BOARD_CSS = """<style>
.board{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:16px 0}
.tile{border:1px solid #dfe3ea;border-radius:12px;padding:12px 14px;background:#fff;display:flex;flex-direction:column;gap:3px;min-width:0}
.tile .t{font-size:12px;color:#5b6472}.tile b{font-size:22px;line-height:1.25}.tile .d{font-size:12.5px;color:#3a4252;line-height:1.5}
.tile .s{font-size:11px;color:#7b8494;margin-top:auto}
@media(max-width:900px){.board{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>"""


def _rows2(items):
    """[(링크, 이름, 이번 주 html, 1개월 html)] → 두 칸 목록."""
    return '<div class="rows">' + "".join(
        f'<a href="{h}"><span>{e(n)}</span><span>{a} <small class="mut">/</small> {b}</span></a>' for h, n, a, b in items) + "</div>"


def _top(D, codes, key, full, n=3, rev=False, href=lambda c: f"r/{c}.html", d=2):
    v = [(c, (D.get(c) or {}).get(key)) for c in codes]
    v = [(c, x) for c, x in v if x is not None and pd.notna(x)]
    v.sort(key=lambda t: t[1], reverse=not rev)
    v = [t for t in v if (t[1] > 0 if not rev else t[1] < 0)][:n]
    return "".join(f'<a href="{href(c)}"><span>{e(full.get(c, c))}</span>{pc(x, d)}</a>' for c, x in v)


def home_top(ctx, sido_short, sgg_codes, x):
    """첫 화면 위쪽: 뉴스형 제목 → 상황판 → 부동산원|실거래 좌우 카드 → 두 지표 비교표 → 전국 지도.
    x: gen, data_end, nat_idx(월별 지수 Series), vol(월·거래량·전월·전년·잠정), high(dict: 비중·건수·거래·시작·끝),
       unsold(월·호수·증감)"""
    RM, JM, TM, Y1, Y3 = ctx.RM, ctx.JM, ctx.TM, ctx.Y1, ctx.Y3
    s11, s00 = RM.get("11"), RM.get("00")
    sudo, jibang = RM.get("X:수도권"), RM.get("X:지방권")
    wk, end, ref = ctx.wk, ctx.data_end, ctx.ref
    seoul_gu = [c for c in sgg_codes if c.startswith("11")]
    dn_gu = sum(1 for c in seoul_gu if RM.get(c) and round(RM[c]["1주"], 2) < 0)
    allsg = [c for c in sgg_codes if RM.get(c)]
    up_n = sum(1 for c in allsg if round(RM[c]["1주"], 2) > 0)
    dn_n = sum(1 for c in allsg if round(RM[c]["1주"], 2) < 0)
    t00 = TM.get("00") or {}
    W1 = f"{d(wk)} vs {d(wk - pd.Timedelta(weeks=1))}" if wk is not None else ""
    last_year = (wk - pd.Timedelta(weeks=int(wk.isocalendar()[1]))) if wk is not None else None
    m3 = f"{span3(ref)} 평균 vs {span3(ref - pd.DateOffset(months=3))} 평균" if ref is not None else ""
    m12 = f"{span3(ref)} 평균 vs 1년 전 같은 3개월" if ref is not None else ""
    c7 = f"{d(end - pd.Timedelta(days=6))}~{d(end)} vs {d(end - pd.Timedelta(days=13))}~{d(end - pd.Timedelta(days=7))}"
    c30 = f"{d(end - pd.Timedelta(days=29))}~{d(end)} vs {d(end - pd.Timedelta(days=59))}~{d(end - pd.Timedelta(days=30))}"
    REB_Q = ("한국부동산원 「전국주택가격동향조사」 주간 아파트 지수(R-ONE Open API). 표본 아파트의 시세를 조사원이 매주 "
             "월요일 기준으로 조사해 목요일에 발표합니다. 변동률 = 기준 주 지수 ÷ 비교 주 지수 − 1, 소수 둘째 자리 반올림 "
             "0.00%는 보합.")

    h1 = news_line("서울", s11) if s11 else "전국 아파트 시세 동향"
    h1q = q(f"<b>자료</b> 부동산원 주간 아파트 매매가격지수(서울).<br><b>{pc(s11['1주'], 2, True)}</b> {W1} 지수 비교.<br>"
            f"<b>연속</b> 주간 변동률(반올림)이 같은 부호로 이어진 주 수.<br><b>확대·축소</b> 지난주 "
            f"{pc(s11['지난주'], 2, True)} → 이번 주 {pc(s11['1주'], 2, True)}.") if s11 else ""
    lead = []
    if s00:
        lead.append(news_line("전국", s00))
    if sudo and jibang:
        lead.append(f"수도권 {pc(sudo['1주'], 2, True)}, 지방 {pc(jibang['1주'], 2, True)}")
    if dn_gu:
        lead.append(f"서울 25개 구 중 {dn_gu}곳 하락")
    j11 = JM.get("11")
    if j11:
        lead.append(news_line("서울", j11, "전셋값"))
    gap = ""
    y11 = Y3.get("11")
    if s11 and y11 is not None and np.sign(round(s11["1개월"], 2)) != np.sign(round(y11, 1)):
        gap = (f"부동산원 조사로 서울은 최근 1개월(4주) {pc(s11['1개월'])}인데, 실제 신고된 거래로 만든 가격지수는 최근 3개월"
               f"({m3}) {pc(y11, 1)}입니다. 실거래 지수는 최근 3개월을 평균해 완만하게 움직이고 최근 월은 신고가 덜 끝난 잠정치라, "
               "두 지표가 엇갈리면 다음 달 실거래가 어느 쪽으로 확정되는지 함께 봐야 합니다."
               + q(f"두 숫자는 기간과 방식이 다릅니다. 부동산원은 {d(wk - pd.Timedelta(weeks=4))}→{d(wk)} 4주 동안의 표본 시세 변동, "
                   f"실거래는 같은 단지·같은 면적 가격지수의 {m3} 변동입니다. 같은 방향인지 보려는 비교이며 크기를 "
                   "직접 견주는 값은 아닙니다. 2024년 1월~2026년 10월 서울 월별 변동의 방향은 두 지표가 약 80% 같은 달에 같았습니다."))
    head = (f'<section class="home"><p class="dateline">{x["gen"]:%Y년 %-m월 %-d일} 갱신 · '
            + (f"한국부동산원 {wk:%Y년 %-m월 %-d일}(월) 기준 주간 시세 + " if wk is not None else "")
            + f"국토교통부 실거래가({end:%-m월 %-d일} 계약까지 신고분)</p>"
            f"<h1>{e(h1)}{h1q}</h1><p class='lead'>{e(' · '.join(lead))}.</p>"
            + (f"<p class='lead gap'>{gap}</p>" if gap else "") + "</section>")

    v = x.get("vol") or {}
    un = x.get("unsold") or {}
    hi = x.get("high")
    T = []  # (제목, 설명, 큰 숫자, 아래 줄, 출처)
    if s11:
        T.append(("① 방향 · 서울 매매 이번 주",
                  f"{REB_Q} 올해 누계는 지난해 마지막 주({last_year:%Y.%-m.%-d}) 대비." if last_year is not None else REB_Q,
                  pc(s11["1주"]), (f"{abs(s11['연속'])}주 연속 {'상승' if s11['연속'] > 0 else '하락'} · " if abs(s11["연속"]) >= 2 else "")
                  + f"올해 {pc(s11['올해'])}", f"부동산원 · {W1}"))
    if s00:
        T.append(("① 방향 · 전국 매매 이번 주", f"{REB_Q} 수도권·지방은 부동산원 권역 지수.",
                  pc(s00["1주"]) if round(s00["1주"], 2) else '<span class="flat">보합</span>',
                  f"수도권 {pc(sudo['1주']) if sudo else '-'} · 지방 {pc(jibang['1주']) if jibang else '-'}", f"부동산원 · {W1}"))
    if allsg:
        T.append(("② 확산 · 오른 곳 / 내린 곳",
                  f"부동산원이 주간 지수를 내는 시군구 {len(allsg)}곳 중 이번 주 변동률(반올림)이 +0.01% 이상인 곳과 −0.01% 이하인 곳. "
                  f"나머지 {len(allsg) - up_n - dn_n}곳은 보합. 서울은 25개 자치구 기준.",
                  f'<span class="up">{up_n}</span> <small>/</small> <span class="down">{dn_n}</span>',
                  f"조사 시군구 {len(allsg)}곳 · 서울 25개 구 중 {dn_gu}곳 하락", f"부동산원 · {W1}"))
    if s11 and y11 is not None:
        T.append(("③ 엇갈림 · 서울",
                  f"왼쪽: 부동산원 4주 변동({d(wk - pd.Timedelta(weeks=4))}→{d(wk)}). 오른쪽: 실거래 월간 동일단지 가격지수 3개월 "
                  f"변동({m3}). 부호가 다르면 엇갈림으로 봅니다.",
                  f"{pc(s11['1개월'])} <small>vs</small> {pc(y11, 1)}", "부동산원 4주 vs 실거래 3개월 지수", "두 자료 비교"))
    if j11:
        j00 = JM.get("00")
        T.append(("④ 전세 · 서울 이번 주",
                  "부동산원 주간 아파트 전세가격지수. 계산은 매매와 같음. 연속 주수는 주간 변동률(반올림)이 같은 부호로 이어진 주 수.",
                  pc(j11["1주"]), (f"{abs(j11['연속'])}주 연속 {'상승' if j11['연속'] > 0 else '하락'}" if abs(j11["연속"]) >= 2 else "")
                  + (f" · 전국 {pc(j00['1주'])}" if j00 else ""), f"부동산원 전세 · {W1}"))
    if v:
        T.append((f"⑤ 거래량 · {v['월']:%-m월}",
                  "국토교통부 아파트 매매 실거래 신고 건수(전국, 해제 거래 제외, 직거래 포함), 계약월 기준. 최근 월은 신고기한"
                  "(계약 후 30일) 전이라 잠정치이며 늘어날 수 있습니다.",
                  f"{v['거래량']:,.0f}<small>건</small>", f"전월 대비 {pc(v['전월'], 1)} · 전년 대비 {pc(v['전년'], 1)}"
                  + (f" · 계절조정(시범) 전월 대비 {pc(x['vol_sa'], 1)}" if x.get("vol_sa") is not None else ""),
                  "실거래" + (" · 잠정" if v.get("잠정") else "")))
    cp = x.get("comp")
    if cp:
        est = cp["월누계"] / cp["월완료"] if cp.get("월완료") else None
        T.append(("신고 완료 추정 · 최근 계약",
                  f"매일 새로 공개되는 거래의 '계약 후 공개까지 걸린 날'을 {cp['days']}일치 쌓아 만든 곡선으로, 최근 계약 중 이미 신고된 "
                  "비율을 추정합니다. 낮을수록 그 기간 숫자가 나중에 많이 바뀔 수 있습니다. 쌓인 날이 짧으면 오차가 큽니다.",
                  f"{cp['7'] * 100:.0f}% <small>/</small> {cp['30'] * 100:.0f}%",
                  "이번 주(7일) / 1개월(30일) 계약 중 신고된 비율"
                  + (f" · {cp['월']:%-m월} 확정 거래량 예상 약 {est:,.0f}건(지금 {cp['월누계']:,}건)" if est else ""),
                  f"실거래 · 공개 기록 {cp['days']}일치"))
    if hi:
        T.append(("⑥ 과열 신호 · 서울 신고가 비중",
                  f"최근 30일({d(hi['시작'])}~{d(hi['끝'])}) 서울 매매 {hi['거래']:,}건(해제·직거래 제외) 중 같은 단지·같은 면적의 이전 "
                  f"날짜 최고가를 넘은 거래 {hi['건수']:,}건의 비중. 최고가 비교는 2023년 12월 이후 거래, 이전 거래 2건 이상인 경우만.",
                  f"{hi['비중']:.1f}%", f"{hi['건수']:,}건 / {hi['거래']:,}건", "실거래 · 최근 30일"))
    if un:
        T.append((f"⑥ 냉각 신호 · 미분양 {un['월']:%-m월}",
                  "국토교통부 미분양주택현황(KOSIS) 전국 합계. 가장 최근 공표월과 그 전월의 차이.",
                  f"{un['호수']:,.0f}<small>호</small>", f"전월 대비 {un['증감']:+,.0f}호", "국토교통부 · 월간"))
    tiles = '<div class="board">' + "".join(
        f'<div class="tile"><span class="t">{e(t)}{q(e(qq))}</span><b>{big}</b><span class="d">{sub}</span><span class="s">{e(src)}</span></div>'
        for t, qq, big, sub, src in T) + "</div>"

    def kpi(lab, val, basis):
        return f'<div><span>{lab}</span><b>{val}</b><em>{e(basis)}</em></div>'

    def rows(items):
        return '<div class="rows">' + "".join(
            f'<a href="{h}"><span>{e(n)}</span><span>{a} <small class="mut">/</small> {b}</span></a>' for h, n, a, b in items) + "</div>"
    sido_l = sorted([(c, RM[c]) for c in sido_short if RM.get(c)], key=lambda t: -t[1]["1개월"])
    left = right = ""
    if s00:
        left = (f'<section class="r"><div class="hd"><h2>주간 시세<small>한국부동산원</small>{q(REB_Q)}</h2>'
                f'<span class="tag">{d(wk)} 기준 · 매주 목요일 발표</span></div><div class="kpis">'
                + kpi("전국 이번 주", pc(s00["1주"]), f"{d(wk - pd.Timedelta(weeks=1))} 대비")
                + kpi("1개월", pc(s00["1개월"]), f"4주 · {d(wk - pd.Timedelta(weeks=4))} 대비")
                + kpi("3개월", pc(s00["3개월"]), f"13주 · {d(wk - pd.Timedelta(weeks=13))} 대비")
                + kpi("1년", pc(s00["1년"]), f"52주 · {wk - pd.Timedelta(weeks=52):%y.%-m.%-d} 대비") + "</div>"
                + spark(s00["s"], "#1f5fbf", "전국 주간 아파트 매매가격지수 최근 1년")
                + "<h3>시도별 · 이번 주 / 1개월(4주)</h3>"
                + rows([(f"r/{c}.html", sido_short[c], pc(m["1주"]), pc(m["1개월"])) for c, m in sido_l])
                + '<div class="rows two"><div><h3>1개월(4주) 많이 오른 곳</h3>' + _top(RM, allsg, "1개월", ctx.full)
                + '</div><div><h3>1개월(4주) 내린 곳</h3>' + _top(RM, allsg, "1개월", ctx.full, rev=True) + "</div></div>"
                '<p class="foot">표본 아파트 시세를 조사원이 매주 조사합니다. 빠르지만 실제 거래 가격은 아닙니다. '
                '<a href="weekly.html">전국 주간 동향 →</a></p></section>')
    Y3d = {c: {"3개월": v} for c, v in Y3.items()}
    tsg = [c for c in sgg_codes if c in Y3]
    sido_r = sorted([c for c in sido_short if c in Y3], key=lambda c: -Y3[c])
    right = (f'<section><div class="hd"><h2>실거래가<small>국토교통부 신고</small>'
             + q("국토교통부 아파트 매매 실거래가(공공데이터포털)를 매일 받아 계산합니다. 해제된 거래와 직거래는 빼고, 같은 단지·같은 "
                 "면적(전용 1㎡ 단위)끼리만 비교해 단지 구성이 바뀌는 착시를 막습니다. 이번 주·1개월은 최근 7일·30일 계약을 바로 앞 "
                 f"같은 길이 기간과 비교한 변동률의 중위값(비교 단지·면적 {MIN_PAIRS}곳 미만이면 -), 3개월·1년은 월간 동일단지 "
                 "가격지수 변동입니다.")
             + f'</h2><span class="tag">{d(end)} 계약까지 · 매일 갱신</span></div><div class="kpis">'
             + kpi("전국 이번 주", tcell(ctx, "00", "1주"), c7) + kpi("1개월", tcell(ctx, "00", "1개월"), c30)
             + kpi("3개월", tcell(ctx, "00", "3개월"), f"지수 {m3}") + kpi("1년", tcell(ctx, "00", "1년"), f"지수 {m12}") + "</div>"
             + (spark(x["nat_idx"], "#c0362c", "전국 실거래 동일단지 가격지수 최근 1년", 13) if x.get("nat_idx") is not None else "")
             + "<h3>시도별 · 1개월(30일) / 3개월(월간 지수)</h3>"
             + rows([(f"r/{c}.html", sido_short[c], tcell(ctx, c, "1개월"), tcell(ctx, c, "3개월")) for c in sido_r])
             + '<div class="rows two"><div><h3>3개월(월간 지수) 많이 오른 곳</h3>' + _top(Y3d, tsg, "3개월", ctx.full, d=1)
             + '</div><div><h3>3개월(월간 지수) 내린 곳</h3>' + _top(Y3d, tsg, "3개월", ctx.full, rev=True, d=1) + "</div></div>"
             '<p class="foot">실제 신고된 거래를 같은 단지·같은 면적끼리 비교합니다. 정확하지만 신고까지 최대 30일 늦습니다. '
             '<a href="stats.html">월간 통계 →</a></p></section>')
    key_rows = [("00", "전국", None), ("X:수도권", "수도권", None), ("X:지방권", "지방", None), ("11", "서울", "r/11.html"),
                ("X:서울강남지역", "서울 강남 11개 구", None), ("X:서울강북지역", "서울 강북 14개 구", None)] + [
        (c, sido_short[c], f"r/{c}.html") for c in sido_short if c != "11"]
    cmp = compare_table(key_rows, ctx)
    mp = map_svg([c for c in sgg_codes if c != "47940"], ctx.metrics(), ctx.full, lambda c: f"r/{c}.html",
                 W=600, labels=False, tol=1.3, min_ring=6)
    return (head + "<h2 class='board-h'>한눈에 보는 상황판</h2>" + tiles + f'<div class="duo">{left}{right}</div>'
            + "<h2 id='compare'>같은 기간, 두 지표 나란히"
            + q("기간마다 파란 칸은 부동산원, 흰 칸은 실거래입니다. 칸마다 기준일·비교 구간을 표 머리 셋째 줄에 적었습니다. "
                f"'-'는 비교할 같은 단지·면적이 {MIN_PAIRS}곳 미만이거나 부동산원이 지수를 내지 않는 지역입니다.")
            + "</h2><p class='sub'>부호가 엇갈리는 곳은 흐름이 바뀌는 중일 수 있습니다.</p>" + cmp
            + "<h2 id='map'>전국 시군구 지도" + q(MAP_Q) + "</h2><p class='sub'>위 단추로 지표를 바꿀 수 있습니다. 시도별 자세한 지도는 "
            '각 시도 페이지에 있습니다. <a href="map.html">큰 지도로 보기 →</a></p>' + mp)


MAP_Q = ("시군구마다 선택한 지표의 변동률로 색을 칠합니다. 빨강은 상승, 파랑은 하락, 회색은 보합(색 구간 첫 값의 절반 미만), "
         "가장 연한 칸은 자료 없음. 색 구간은 지도 아래에 적었습니다. 부동산원은 일부 시군구만 주간 지수를 냅니다.")


def basis_section(ctx):
    """작성 기준 표(첫 화면·지도 페이지 맨 아래)."""
    w = ctx.wk
    ly = (w - pd.Timedelta(weeks=int(w.isocalendar()[1]))) if w is not None else None
    rows = [
        ("부동산원 이번 주", "한국부동산원 주간 아파트 매매가격지수(R-ONE Open API)",
         (f"기준 주 지수 ÷ 1주 전 지수 − 1. {w:%Y년 %-m월 %-d일}(월) 기준." if w is not None else "기준 주 지수 ÷ 1주 전 지수 − 1."),
         "표본 시세 조사값이며 실제 거래가가 아님. 소수 둘째 자리 반올림 0.00%는 보합."),
        ("부동산원 1개월·3개월·1년", "같은 지수",
         "4주·13주·52주 전 지수와 비교." + (f" 올해 누계는 지난해 마지막 주({ly:%Y.%-m.%-d}) 대비." if ly is not None else ""),
         "달력의 한 달이 아니라 주 단위."),
        ("연속 상승·하락", "같은 지수", "주간 변동률(반올림)이 같은 부호로 이어진 주 수. 보합인 주에서 끊김.", "2023년 1월 이후 자료로 계산."),
        ("부동산원 전세", "한국부동산원 주간 아파트 전세가격지수", "매매와 같은 방식.", ""),
        ("수도권·지방·서울 강남/강북", "부동산원 권역 지수", "부동산원이 직접 내는 권역 지수를 그대로 씀.", "실거래 칸은 비움."),
        ("실거래 이번 주·1개월", "국토교통부 아파트 매매 실거래가(공공데이터포털)",
         "최근 7일·30일 계약과 바로 앞 같은 길이 기간 계약을 같은 단지·같은 면적(전용 1㎡ 단위)마다 중위 거래가로 비교한 "
         "변동률의 중위값. 해제·직거래 제외.",
         f"두 기간 모두 거래가 있는 단지·면적이 {MIN_PAIRS}곳 미만이면 -. 최근 계약은 신고기한(30일) 전이라 바뀔 수 있음."),
        ("실거래 3개월·1년", "같은 자료",
         "월간 동일단지 가격지수(로그 거래가 = 단지·면적 고정효과 + 월 효과로 추정, 반복매매와 같은 원리)의 "
         "최근 3개월 평균 ÷ 3개월 전(1년은 12개월 전) 3개월 평균 − 1."
         + (f" 기준월 {ctx.ref:%Y년 %-m월}." if ctx.ref is not None else ""), "기준월은 신고기한 전 잠정치."),
        ("반복매매 지수", "실거래가",
         "같은 단지·면적·층그룹(1~2층 / 3층 이상)의 연속된 두 거래를 한 쌍으로 월 효과를 추정(부동산원 실거래가격지수와 같은 모형). "
         "1차 추정 잔차의 크기를 거래 간격에 회귀해, 간격이 긴 쌍의 가중을 낮춰 다시 추정(Case-Shiller식).", "점 대 점 월 비교."),
        ("가치가중 지수", "실거래가", "단지·면적 대표 가격(로그 중위)의 지수함수를 가중치로 같은 단지 비교 지수를 추정. 비싼 집 변동이 더 크게 반영됨.",
         "자산가치·가계부채 판단용."),
        ("가격대별 지수", "실거래가", "지역 안 단지·면적을 대표 가격으로 3등분(저가·중가·고가)해 각각 지수 계산.", "한 등분 거래가 적은 달은 비움."),
        ("연율", "실거래가", "3개월 변동을 1년으로 환산: (1 + 3개월 변동)^4 − 1.", "짧은 기간 변동을 키워 보이므로 참고용."),
        ("신고 완료 추정", "실거래가 공개 기록", "매일 처음 공개된 거래의 '공개일 − 계약일' 분포로 누적 신고 비율 곡선을 만들고, 최근 7일·30일 계약의 평균 완료율을 계산.",
         "공개 기록이 쌓일수록 정확해짐."),
        ("계절조정 거래량", "실거래가", "월별 거래량에 STL(주기 12개월)을 적용해 계절 성분을 뺀 뒤 전월과 비교.", "자료가 3년 남짓이라 시범."),
        ("선행성 검증", "부동산원·실거래", "부동산원 월말 지수와 실거래 월간 지수의 월 변동 상관을 시차 −1·0·+1개월로 계산.", "기준월(잠정) 제외."),
        ("오른 곳·내린 곳", "부동산원 주간 지수", "주간 지수가 있는 시군구 중 이번 주 +0.01% 이상 / −0.01% 이하.", "주간 지수가 없는 시군구는 세지 않음."),
        ("신고가 비중", "실거래가", "기간 내 거래 중 같은 단지·면적의 이전 날짜 최고가를 넘은 거래 비중.", "2023년 12월 이후 거래만, 이전 거래 2건 이상일 때."),
        ("거래량", "실거래가", "계약월 기준 신고 건수(해제 제외, 직거래 포함).", "최근 월은 잠정치."),
        ("미분양", "국토교통부 미분양주택현황(KOSIS)", "전국 합계, 최근 공표월과 전월 비교.", ""),
        ("지도 경계", "통계청 SGIS 행정동 경계", "vuski/admdongkor(CC BY 4.0)에서 받아 시군구 단위로 합침.", "공공누리 제1유형(출처표시)."),
    ]
    body = "".join(f"<tr><td><b>{e(a)}</b></td><td>{e(b)}</td><td>{e(c)}</td><td>{e(dd)}</td></tr>" for a, b, c, dd in rows)
    return ("<h2 id='basis'>작성 기준</h2><div class='tbl'><table class='def'><thead><tr><th>지표</th><th>자료</th><th>계산 방법</th>"
            f"<th>주의</th></tr></thead><tbody>{body}</tbody></table></div>")


def build_map_page(site, ctx, sido_short, reg):
    """전국 시군구 지도 페이지(map.html): 큰 지도 + 시도별 링크 + 전체 시군구 비교표."""
    codes = [c for c in reg["sggcd"] if c != "47940"]
    mp = map_svg(codes, ctx.metrics(), ctx.full, lambda c: f"r/{c}.html", W=900, labels=False, tol=1.0, min_ring=4)
    if not mp:
        return
    m0 = ctx.RM.get("00")
    links = "".join(f'<a href="r/{c}.html#reb">{e(n)}</a>' for c, n in sido_short.items())
    rows = []
    for sd, short in sido_short.items():
        rows.append((sd, f"{short} 전체", f"r/{sd}.html"))
        rows += [(r.sggcd, f"{short} {r.sggnm}", f"r/{r.sggcd}.html") for r in reg[reg["sidocd"] == sd].sort_values("sggcd").itertuples()]
    body = ("<h1>전국 시군구 아파트 시세 지도</h1>"
            + (f"<p class='stamp'>부동산원 {m0['주']:%Y년 %-m월 %-d일} 기준 · 실거래 매일 갱신</p>" if m0 else "")
            + "<p class='sub'>시군구마다 부동산원 주간 시세와 실거래 변동률을 색으로 칠했습니다. 위 단추로 지표와 기간을 바꾸고, "
            "시군구를 누르면 그 지역 페이지로 갑니다. 시도별로 크게 보려면 아래 시도를 누르세요.</p>"
            f'<p class="home-links">{links}</p>' + site.ad() + mp
            + "<h2 id='all'>전체 시군구 · 같은 기간 두 지표</h2>" + compare_table(rows, ctx) + basis_section(ctx)
            + BOARD_CSS + CSS + MAP_JS)
    site.write("map.html", "전국 시군구 아파트 시세 지도 · 부동산원·실거래 비교 | 실거래가 리포트",
               "전국 시군구별 아파트 매매가격 변동을 지도로. 한국부동산원 주간 시세(이번 주·1개월·1년)와 실거래가(1개월·3개월·1년)를 "
               "같은 기간으로 비교합니다.", body, [("전국", "index.html"), ("시세 지도", None)])


# ───────────────────────── 지역 선택 지도(첫 화면 맨 위) ─────────────────────────
def _detail(ctx, code, name, href):
    """시군구 하나를 눌렀을 때 옆 칸에 보여 줄 숫자(자바스크립트가 그린다)."""
    rm = ctx.RM.get(code) or {}
    row = {k: [None if pd.isna(rm.get(k, np.nan)) else round(float(rm[k]), 2),
               None if trade_val(ctx, code, k) is None or pd.isna(trade_val(ctx, code, k)) else round(float(trade_val(ctx, code, k)), 1)]
           for k, *_ in PERIODS}
    jm = ctx.JM.get(code)
    t = ctx.TM.get(code) or {}
    for k in ("1주", "1개월"):
        lo, hi = t.get(k + "_lo"), t.get(k + "_hi")
        row[k].append(t.get(k + "_n", 0))
        row[k].append(bool(lo is not None and lo < 0 < hi))
    return {"n": name, "h": href, "news": news_line(name, rm, "아파트값") if rm else "",
            "jn": news_line(name, jm, "전셋값") if jm else "", "r": row}


def sido_payload(ctx, sido, short, codes, up=""):
    """시도 하나의 지도 + 시군구별 숫자. 첫 화면이 maps/<시도>.json 으로 불러 쓴다."""
    fig = map_svg(codes, ctx.metrics(), ctx.names, lambda c: f"{up}r/{c}.html", W=640, tol=0.7)
    data = {c: _detail(ctx, c, f"{short} {ctx.names.get(c, c)}", f"{up}r/{c}.html") for c in codes}
    data[sido] = _detail(ctx, sido, short, f"{up}r/{sido}.html")
    return {"sido": sido, "name": short, "fig": fig, "data": data}


def explorer(ctx, sido_short, first):
    """첫 화면 맨 위: 시도 고르기 → 그 시도의 시군구 지도 → 시군구를 누르면 오른쪽에 세부 숫자, '자세히' 링크."""
    btn = "".join(f'<button type="button" data-sd="{c}" aria-pressed="{"true" if c == first["sido"] else "false"}">{e(n)}</button>'
                  for c, n in sido_short.items())
    heads = "".join(f"<th>{lab}</th>" for _, lab, _, _ in PERIODS)
    return (f'<section class="explore"><div class="ex-hd"><h2>지역별 시세 지도{q(MAP_Q + " 시도를 고르고, 시군구를 누르면 오른쪽에 그 지역의 "
            "부동산원·실거래 숫자가 나옵니다. 「자세히 보기」에서 단지·동네별 시세까지 볼 수 있습니다.")}</h2>'
            f'<p class="sub">시도를 고르고 시군구를 눌러 보세요.</p></div>'
            f'<div class="ex-sido" role="group" aria-label="시도 고르기">{btn}</div>'
            f'<div class="ex-body"><div class="ex-map" id="exMap">{first["fig"]}</div>'
            f'<aside class="ex-panel" id="exPanel" aria-live="polite"></aside></div>'
            f'<script id="exData" type="application/json">{json.dumps(first, ensure_ascii=False).replace("</", "<\\/")}</script>'
            f'<template id="exHead"><tr><th></th>{heads}</tr></template></section>' + EX_JS)


EX_CSS = """<style>
.explore{margin:6px 0 22px}.ex-hd h2{margin:0;font-size:20px}.ex-sido{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.ex-sido button{font:inherit;font-size:13px;border:1px solid #cfd6e2;background:#fff;border-radius:8px;padding:6px 11px;cursor:pointer;min-height:36px}
.ex-sido button[aria-pressed=true]{background:#1b2230;color:#fff;border-color:#1b2230}
.ex-body{display:flex;flex-wrap:wrap;gap:18px;align-items:flex-start}.ex-map{flex:1 1 520px;min-width:0}
.ex-panel{flex:1 1 320px;min-width:0;border:1px solid #dfe3ea;border-radius:14px;padding:16px 18px;background:#fbfcfe;position:sticky;top:12px}
.ex-panel h3{margin:0 0 4px;font-size:18px}.ex-panel .news{font-size:14px;line-height:1.6;margin:4px 0 10px;color:#3a4252}
.ex-panel table{width:100%;border-collapse:collapse;font-size:13.5px}.ex-panel th,.ex-panel td{padding:6px 4px;border-bottom:1px solid #eef0f3;text-align:right}
.ex-panel th:first-child,.ex-panel td:first-child{text-align:left;color:#5b6472;font-weight:500}.ex-panel .go{display:inline-block;margin-top:12px;background:#1b2230;color:#fff;border-radius:8px;padding:9px 14px;font-size:14px}
.ex-panel .hint{font-size:12px;color:#7b8494;margin-top:8px;line-height:1.5}
.kmap a.sel path{stroke:#1b2230;stroke-width:2.4}
</style>"""

EX_JS = """<script>(function(){var D=JSON.parse(document.getElementById('exData').textContent),cur=D.sido,M=document.getElementById('exMap'),P=document.getElementById('exPanel');
var H=document.getElementById('exHead').innerHTML;
function f(v,d){if(v==null)return '<span class="na">-</span>';var r=(+v).toFixed(d);if(+r==0)return '<span class="flat">'+(0).toFixed(d)+'%</span>';return '<span class="'+(v>0?'up':'down')+'">'+(v>0?'+':'')+r+'%</span>';}
function esc(s){return String(s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function show(code){var x=D.data[code];if(!x)return;var k=['1주','1개월','3개월','1년'];
P.innerHTML='<h3>'+esc(x.n)+'</h3>'+(x.news?'<p class="news">'+esc(x.news)+(x.jn?'<br>'+esc(x.jn):'')+'</p>':'')
+'<table><thead>'+H+'</thead><tbody><tr><td>부동산원</td>'+k.map(function(i){return '<td>'+f(x.r[i][0],2)+'</td>';}).join('')+'</tr>'
+'<tr><td>실거래</td>'+k.map(function(i){var r=x.r[i],u=r[3]?' style="opacity:.45"':'';return '<td'+u+' title="'+(r.length>2?'비교 '+r[2]+'곳'+(r[3]?' · 95% 범위가 0을 넘나들어 판단 유보':''):'월간 지수')+'">'+f(r[1],1)+'</td>';}).join('')+'</tr></tbody></table>'
+'<a class="go" href="'+x.h+'">'+esc(x.n)+' 자세히 보기 →</a><p class="hint">부동산원 1개월=4주·3개월=13주·1년=52주, 실거래 이번 주·1개월=7일·30일 같은 단지 비교, 3개월·1년=월간 지수 3개월 평균 비교. 다른 시군구를 누르면 바뀝니다.</p>';
M.querySelectorAll('a.sel').forEach(function(a){a.classList.remove('sel');});var a=M.querySelector('a[data-c="'+code+'"]');if(a)a.classList.add('sel');}
function bind(){if(window.kmapInit)window.kmapInit(M);M.querySelectorAll('figure.kmap a').forEach(function(a){var m=a.getAttribute('href').match(/(\\d{5})\\.html/);if(!m)return;a.setAttribute('data-c',m[1]);
a.addEventListener('click',function(ev){ev.preventDefault();show(m[1]);});});show(cur);}
bind();
document.querySelectorAll('.ex-sido button').forEach(function(b){b.addEventListener('click',function(){var sd=b.dataset.sd;
document.querySelectorAll('.ex-sido button').forEach(function(x){x.setAttribute('aria-pressed',x===b?'true':'false');});
fetch('maps/'+sd+'.json').then(function(r){return r.json();}).then(function(j){D=j;cur=sd;M.innerHTML=j.fig;bind();}).catch(function(){location.href='r/'+sd+'.html#reb';});});});})();</script>"""


# ───────────────────────── 정책 판단용 보조 지수 ─────────────────────────
def policy_section(PX, rows, ref, up_share, sido_short):
    """PX: 코드→{"fe","rs","w"}(월 지수), rows: [(코드, 이름, 링크)]. 점 대 점 월 변동으로 통일."""
    import policy_idx as PI
    if not PX or ref is None:
        return ""
    head = ("<tr><th rowspan='2'>지역</th><th colspan='3'>거래 기준(지금 지수)</th><th colspan='2'>반복매매</th>"
            "<th colspan='2'>가치가중</th><th colspan='3'>가격대별 1년</th><th rowspan='2'>1년 오른<br>단지 비중</th></tr>"
            "<tr><th>3개월</th><th>연율</th><th>1년</th><th>3개월</th><th>1년</th><th>3개월</th><th>1년</th>"
            "<th>저가</th><th>중가</th><th>고가</th></tr>")
    body, lines = [], []
    for code, name, href in rows:
        px = PX.get(code)
        if not px:
            continue
        fe = PI.changes(px["fe"], ref) if px.get("fe") is not None else {}
        rs = PI.changes(px["rs"], ref) if px.get("rs") is not None and len(px["rs"]) else {}
        W = px.get("w")
        wv = PI.changes(W["가치가중"], ref) if W is not None and "가치가중" in W else {}
        tiers = {t: PI.changes(W[t], ref).get("1년") if W is not None and t in W else None for t in ("저가", "중가", "고가")}
        us = up_share.get(code)
        nm = f'<a href="{href}">{e(name)}</a>' if href else e(name)
        body.append(f"<tr><td>{nm}</td><td>{pc(fe.get('3개월'), 1)}</td><td>{pc(fe.get('3개월연율'), 1)}</td><td>{pc(fe.get('1년'), 1)}</td>"
                    f"<td>{pc(rs.get('3개월'), 1)}</td><td>{pc(rs.get('1년'), 1)}</td><td>{pc(wv.get('3개월'), 1)}</td>"
                    f"<td>{pc(wv.get('1년'), 1)}</td>" + "".join(f"<td>{pc(tiers[t], 1)}</td>" for t in ("저가", "중가", "고가"))
                    + f"<td>{'-' if us is None or pd.isna(us) else f'{us:.0f}%'}</td></tr>")
        if code == "11" and W is not None and {"저가", "고가"} <= set(W):
            lo3, hi3 = PI.changes(W["저가"], ref).get("3개월"), PI.changes(W["고가"], ref).get("3개월")
            if pd.notna(lo3) and pd.notna(hi3):
                lines.append(f"서울은 최근 3개월({ref - pd.DateOffset(months=3):%-m}월→{ref:%-m}월) 저가 단지 {pc(lo3, 1)}, "
                             f"고가 단지 {pc(hi3, 1)}로 가격대에 따라 방향이 갈립니다. 비싼 집 변동을 그 값어치만큼 반영한 "
                             f"가치가중 지수는 {pc(wv.get('3개월'), 1)}입니다.")
    if not body:
        return ""
    qtxt = ("<b>거래 기준</b>: 지금 사이트 지수(거래 1건 동일 가중). <b>반복매매</b>: 같은 단지·면적·층그룹(1~2층/3층 이상)의 "
            "연속 두 거래를 한 쌍으로 하는 부동산원 실거래가격지수 방식, 거래 간격이 길수록 가중을 낮춤(Case-Shiller식). "
            "<b>가치가중</b>: 단지·면적의 대표 가격만큼 가중해 자산가치 변화를 봄. <b>가격대별</b>: 지역 안 단지·면적을 중위가로 "
            "3등분. 모두 월 지수의 점 대 점 비교(3개월 = 기준월 ÷ 3개월 전 − 1), 연율 = 3개월 변동을 1년으로 환산. "
            "<b>1년 오른 단지 비중</b>: 1년 전과 비교 가능한 단지·면적 중 오른 비율.")
    return (f"<h2 id='policy'>정책 판단용 보조 지수{q(qtxt)}</h2><p class='sub'>같은 실거래 자료를 계산 방식만 바꿔 본 값입니다. "
            f"기준월 {ref:%Y년 %-m월}(잠정). 방식마다 숫자가 다르면 어떤 집이 움직이는지가 다르다는 뜻입니다.</p>"
            + (f"<p class='lead gap'>{lines[0]}</p>" if lines else "")
            + f'<div class="tbl"><table class="cmp pol"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table></div>')


def leadlag_section(LL):
    """선행성 검증표. LL: [(이름, {−1, 0, 1, 방향일치, n})]"""
    rows = [(n, r) for n, r in LL if r]
    if not rows:
        return ""
    tb = "".join(f"<tr><td>{e(n)}</td><td>{r[-1]:.2f}</td><td>{r[0]:.2f}</td><td>{r[1]:.2f}</td><td>{r['방향일치'] * 100:.0f}%</td>"
                 f"<td>{r['n']}</td></tr>" for n, r in rows)
    return ("<h2 id='leadlag'>두 지표, 어느 쪽이 먼저 움직이나" + q(
        "월별 변동률끼리의 상관계수. 부동산원은 각 달 마지막 주 지수, 실거래는 월간 동일단지 지수. 기준월(잠정)은 뺌. "
        "1에 가까울수록 함께 움직임. 왼쪽 칸이 크면 실거래가, 오른쪽 칸이 크면 부동산원이 먼저 움직인 것.")
            + "</h2><p class='sub'>'시세 조사가 실거래를 앞선다'는 말이 맞는지 이 사이트 자료로 직접 확인한 결과입니다.</p>"
            "<div class='tbl'><table class='cmp'><thead><tr><th>지역</th><th>실거래가 한 달 앞설 때</th><th>같은 달</th>"
            "<th>부동산원이 한 달 앞설 때</th><th>방향 같은 달</th><th>개월</th></tr></thead><tbody>" + tb + "</tbody></table></div>")
