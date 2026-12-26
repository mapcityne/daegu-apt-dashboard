"""한국부동산원(R-ONE) 주간 아파트 매매가격지수를 사이트에 싣는 부분.

데이터: data 브랜치 ext_reb_weekly.parquet (코드, 주, 지수)  ← reb.py
실거래 집계(자체 계산)와 따로, '부동산원 주간 조사'라고 분명히 밝혀 보여 준다.
"""
from html import escape

import pandas as pd

from common import OUT_DIR

NOTE = ("한국부동산원 「전국주택가격동향조사」 주간 아파트 매매가격지수입니다. 표본 아파트의 시세를 조사원이 매주 "
        "월요일 기준으로 조사해 목요일에 발표합니다. 실제로 신고된 거래 가격만 모은 이 사이트의 실거래 통계와는 "
        "조사 방식·시점이 달라 숫자가 다르게 나올 수 있습니다.")
SRC = '출처: 한국부동산원 부동산통계정보시스템(R-ONE) Open API.'


def e(x):
    return escape(str(x))


def load(kind="매매", groups=False):
    """→ 코드×주 지수 표(열은 주, 오래된 순). 파일이 없으면 None. kind: 매매/전세, groups: 권역(X:…) 포함."""
    f = OUT_DIR / "ext_reb_weekly.parquet"
    if not f.exists():
        return None
    d = pd.read_parquet(f)
    if "종류" in d.columns:
        d = d[d["종류"] == kind]
    d = d[~d["코드"].astype(str).str.startswith("X:")] if not groups else d
    d["주"] = pd.to_datetime(d["주"])
    P = d.pivot_table(index="코드", columns="주", values="지수", aggfunc="mean").sort_index(axis=1)
    return P if P.shape[1] >= 2 else None


def changes(P, code):
    """(기준 주, 지난주 대비 %, 4주 %, 올해 들어 %, 1년 %) — 값이 없으면 None."""
    if P is None or code not in P.index:
        return None
    s = P.loc[code].dropna()
    if len(s) < 2:
        return None
    w = s.index[-1]

    def since(t):
        b = s[s.index <= t]
        return (s.iloc[-1] / b.iloc[-1] - 1) * 100 if len(b) else None

    ys = s[s.index.year == w.year]
    ytd = (s.iloc[-1] / s[s.index < ys.index[0]].iloc[-1] - 1) * 100 if len(ys) and (s.index < ys.index[0]).any() else None
    return {"주": w, "주간": (s.iloc[-1] / s.iloc[-2] - 1) * 100, "4주": since(w - pd.Timedelta(weeks=4)),
            "올해": ytd, "1년": since(w - pd.Timedelta(weeks=52)), "s": s}


def pc(v, digits=2):
    if v is None or pd.isna(v):
        return "-"
    r = round(v, digits) or 0.0  # -0.00 방지
    if r == 0:
        return f"0.{'0' * digits}%"
    cls = "up" if r > 0 else "down"
    return f'<span class="{cls}">{r:+.{digits}f}%</span>'


def ga(w):
    ch = str(w)[-1]
    return "이" if "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 else "가"


def word(v):
    r = round(v, 2)
    return "올랐습니다" if r > 0 else "내렸습니다" if r < 0 else "보합(변동 없음)이었습니다"


def chart(title, s, weeks=52):
    """주간 지수 선 그래프(SVG). 사이트의 월별 그래프와 같은 모양."""
    s = s.dropna().iloc[-weeks:]
    if len(s) < 2:
        return ""
    W, H, L, R, T, B = 300, 170, 6, 6, 20, 30
    n = len(s)
    step = (W - L - R) / n
    lo, hi = float(s.min()), float(s.max())
    pad = (hi - lo) * 0.25 or abs(hi) * 0.002 or 1
    lo, hi = lo - pad, hi + pad
    y = lambda x: T + (1 - (x - lo) / (hi - lo)) * (H - T - B)  # noqa: E731
    cx = lambda i: L + step * (i + 0.5)  # noqa: E731
    out = [f'<svg viewBox="0 0 {W} {H}" class="chart mchart" role="img" aria-label="{e(title)}">',
           f'<line x1="{L}" x2="{W - R}" y1="{H - B}" y2="{H - B}" class="zero"/>']
    prev_m = None
    for i, t in enumerate(s.index):
        if t.month != prev_m and t.month in (1, 4, 7, 10) and i < n - 2:
            out.append(f'<text x="{cx(i):.1f}" y="{H - B + 14}" class="xl" text-anchor="middle">'
                       f'{t:%y.%m}</text>')
        prev_m = t.month
    pts = " ".join(f"{cx(i):.1f},{y(v):.1f}" for i, v in enumerate(s))
    out.append(f'<polyline points="{pts}" class="ln"/>')
    for i, (t, v) in enumerate(s.items()):
        out.append(f'<circle cx="{cx(i):.1f}" cy="{y(v):.1f}" r="1.6" class="b"><title>{t:%Y.%m.%d} {v:.2f}</title></circle>')
    imax, imin = int(s.values.argmax()), int(s.values.argmin())
    done = []
    for k, below in ((n - 1, False), (imax, False), (imin, True)):
        if any(abs(k - j) < 4 for j in done):  # 붙은 점의 글자는 겹치므로 하나만
            continue
        done.append(k)
        anc = "start" if k <= 2 else "end" if k >= n - 3 else "middle"
        ty = y(s.iloc[k]) + (14 if below else -6)
        out.append(f'<text x="{cx(k):.1f}" y="{ty:.1f}" class="vl" text-anchor="{anc}">{s.iloc[k]:.1f}</text>')
    out.append("</svg>")
    return (f'<figure class="chartbox"><figcaption>{e(title)}</figcaption>{"".join(out)}'
            f'<p class="chart-note">점에 마우스를 올리면 주별 값이 보입니다.</p></figure>')


def lead(name, c):
    head = f"한국부동산원 주간 조사로 <b>{c['주']:%Y년 %-m월 %-d일}</b> 기준 {e(name)} 아파트 매매가격은 "
    t = head + (f"지난주보다 <b>{pc(c['주간'])}</b> {word(c['주간'])}" if round(c["주간"], 2)
                else "지난주와 같은 <b>보합</b>이었습니다")
    extra = [f"{lab} {pc(c[k])}" for k, lab in (("4주", "최근 4주"), ("올해", "올해 들어"), ("1년", "1년"))
             if c.get(k) is not None]
    return t + (f" ({', '.join(extra)})." if extra else ".")


def section(P, code, name, kids=None, up=""):
    """시도·시군구 페이지의 '부동산원 주간 시세' 구역. kids=[(코드, 이름)]이면 하위 지역 표를 붙인다."""
    c = changes(P, code)
    if not c:
        return ""
    body = [f"<h2 id='reb'>{e(name)} 주간 시세 동향 (한국부동산원)</h2><p class='sub'>{lead(name, c)} "
            f'<a href="{up}weekly.html">전국 주간 동향</a></p>']
    rows = []
    for k, nm in kids or []:
        ck = changes(P, k)
        if ck and ck["주"] == c["주"]:
            rows.append((ck["주간"], [f'<a href="{k}.html">{e(nm)}</a>', pc(ck["주간"]), pc(ck["4주"]), pc(ck["올해"]),
                                    pc(ck["1년"])]))
    if rows:
        rows.sort(key=lambda r: -r[0])
        body.append(table(["시군구", "지난주 대비", "4주", "올해", "1년"], [r for _, r in rows], "rank"))
    body.append(f'<div class="charts">{chart(f"{name} 주간 아파트 매매가격지수 (최근 1년)", c["s"])}</div>')
    body.append(f"<p class='sub'>{NOTE} {SRC}</p>")
    return "".join(body)


def table(head, rows, cls=""):
    th = "".join(f"<th>{h}</th>" for h in head)
    tb = "".join("<tr>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>" for r in rows)
    return f'<div class="tbl"><table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{tb}</tbody></table></div>'


def build_page(site, P, sido_short, sname, related="", coupang=""):
    """전국 주간 동향 페이지(weekly.html): 전국·시도 표, 이번 주 많이 오른·내린 시군구, 전국 그래프.
    sname: 시군구코드 → '경기 수원시 장안구' 같은 표시 이름(Series 또는 dict)."""
    c0 = changes(P, "00")
    if not c0:
        return None
    w = c0["주"]
    srows = []
    for sd, short in sido_short.items():
        c = changes(P, sd)
        if c and c["주"] == w:
            srows.append((c["주간"], [f'<a href="r/{sd}.html">{e(short)}</a>', pc(c["주간"]), pc(c["4주"]),
                                     pc(c["올해"]), pc(c["1년"])], short))
    srows.sort(key=lambda r: -r[0])
    sg = []
    for k in P.index:
        if len(k) == 5:
            c = changes(P, k)
            if c and c["주"] == w:
                sg.append((c["주간"], k, c))
    sg.sort(key=lambda r: -r[0])
    up_n = sum(1 for v, *_ in sg if round(v, 2) > 0)
    dn_n = sum(1 for v, *_ in sg if round(v, 2) < 0)

    def sgrows(items):
        return [[str(i + 1), f'<a href="r/{k}.html">{e(sname.get(k, k))}</a>', pc(c["주간"]), pc(c["4주"]), pc(c["올해"])]
                for i, (_, k, c) in enumerate(items)]
    top = [x for x in sg if round(x[0], 2) > 0][:15]
    bot = [x for x in reversed(sg) if round(x[0], 2) < 0][:15]
    hi = srows[0] if srows else None
    lo = srows[-1] if srows else None
    body = [f"<h1>주간 아파트 시세 동향</h1><p class='stamp'>한국부동산원 {w:%Y년 %-m월 %-d일} 기준</p>",
            f"<p class='sub'>{lead('전국', c0)}"
            + (f" 시도 중에서는 {e(hi[2])}({pc(hi[0])}){ga(hi[2])} 가장 강했고 {e(lo[2])}({pc(lo[0])}){ga(lo[2])} 가장 약했습니다." if hi and lo and hi is not lo else "")
            + (f" 조사 대상 시군구 {len(sg)}곳 중 {up_n}곳이 오르고 {dn_n}곳이 내렸습니다." if sg else "") + "</p>",
            '<nav class="subnav"><a href="#sido">시도별</a><a href="#up">많이 오른 곳</a><a href="#down">내린 곳</a><a href="#trend">전국 추이</a></nav>',
            site.ad(),
            "<h2 id='sido'>시도별 주간 변동률</h2><p class='sub'>지난주 대비 상승 폭이 큰 순서입니다. 시도 이름을 누르면 "
            "시군구별 주간 변동과 실거래가 순위를 볼 수 있습니다.</p>"
            + table(["시도", "지난주 대비", "4주", "올해", "1년"], [r for _, r, _ in srows], "rank")]
    if top:
        body.append(f"<h2 id='up'>이번 주 많이 오른 시군구</h2>" + table(["순위", "시군구", "지난주 대비", "4주", "올해"], sgrows(top), "rank"))
    if bot:
        body.append(f"<h2 id='down'>이번 주 내린 시군구</h2>" + table(["순위", "시군구", "지난주 대비", "4주", "올해"], sgrows(bot), "rank"))
    body.append(f"<h2 id='trend'>전국 주간 아파트 매매가격지수</h2><div class='charts'>"
                f"{chart('전국 (최근 1년)', c0['s'])}{chart('전국 (최근 2년)', c0['s'], 104)}</div>")
    body.append(f"<p class='sub'>{NOTE} 실제 거래 가격 흐름은 <a href='change.html'>오른 곳·내린 곳</a>과 "
                f"<a href='stats.html'>월간 통계</a>에서 볼 수 있습니다. {SRC}</p>" + related + coupang)
    desc = (f"한국부동산원 {w:%Y년 %-m월 %-d일} 기준 전국 아파트 매매가격 지난주 대비 "
            + (f"{round(c0['주간'], 2):+.2f}%. " if round(c0["주간"], 2) else "보합. ")
            + (f"시도 1위 {hi[2]} {round(hi[0], 2):+.2f}%. " if hi else "")
            + "시도·시군구별 주간 변동률과 많이 오른 곳·내린 곳, 1년 추이.")
    site.write("weekly.html", f"주간 아파트 시세 동향 · 시도·시군구별 ({w:%Y.%m.%d}) | 실거래가 리포트", desc,
               "".join(body), [("전국", "index.html"), ("주간 시세 동향", None)])
    return desc
