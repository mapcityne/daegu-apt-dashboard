"""정적 사이트 생성 (광고 게재용, GitHub Pages).

data/out 집계 결과로 전국·시도·시군구 페이지를 HTML로 만든다. 매일 데이터 갱신 뒤 실행.
    python site_build.py [--out site] [--base-url https://k-apts.kr]

광고 설정은 ads.py 참고 (환경변수).
"""
import argparse
import html
import json
import os
import re
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

import ads
import analysis as A
import briefing as B
import compare as C
import policy_idx as PI
import reb_site as REB
import site_stats as ST
from common import OUT_DIR, enrich
from regions import SIDO_SHORT, regions

BASE = Path(__file__).resolve().parent
MARK = ('<svg class="mark" viewBox="0 0 32 32" width="32" height="32" aria-hidden="true">'
        '<rect width="32" height="32" rx="6" fill="#1D4ED8"/><rect x="7" y="17" width="5" height="8" fill="#fff"/>'
        '<rect x="13.5" y="12" width="5" height="13" fill="#fff"/><rect x="20" y="7" width="5" height="18" fill="#fff"/></svg>')
REPO_URL = "https://github.com/mapcityne/daegu-apt-dashboard"
VCOLOR = {"상승": "#C8372D", "하락": "#2160B8", "보합": "#8C96A3", "판단 보류": "#B8C0CA"}
ARROW = {"상승": "▲", "하락": "▼", "보합": "■", "판단 보류": "·"}
BOLD = re.compile(r"\*\*(.+?)\*\*")
e = html.escape


# ───────────────────────── 서식 ─────────────────────────
def pct(v, d=1, sign=True):
    return B.p(v, d, sign)


def sign_cls(s):
    s = str(s)
    return "up" if s.startswith("+") else "down" if s.startswith(("-", "−")) else ""


def eok(v):
    return f"{v:,.2f}억" if pd.notna(v) else "-"


def md(line: str) -> str:
    return BOLD.sub(r"<b>\1</b>", e(line))


def ul(lines) -> str:
    return "<ul>" + "".join(f"<li>{md(x)}</li>" for x in lines) + "</ul>" if lines else ""


def table(head, rows, cls="") -> str:
    th = "".join(f"<th>{h}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tbl"><table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table></div>'


AI_NOTE = "AI를 활용한 통계 분석 결과로, 참고용입니다."
SIG_NOTE = ("가격지수는 같은 단지·같은 면적끼리 비교한 변동률입니다. 오른 단지: 1년 전보다 오른 단지 비율 · "
            "거래량: 전년 같은 3개월 대비 · 신고가 비중: 최근 3개월 거래 중")


def _sig_cells(st) -> str:
    vals = [pct(st.get("3개월")), pct(st.get("6개월")), pct(st.get("1년")),
            pct(st.get("상승비율"), 0, False) if st.get("상승비율") is not None else "-",
            pct(st.get("거래량증감"), 0),
            pct(st.get("신고가비율"), 1, False) if st.get("신고가비율") is not None else "-"]
    j = st.get("판정", "판단 보류")
    return ("".join(f'<td class="{sign_cls(v)}">{v}</td>' for v in vals)
            + f'<td><span class="v-{VKEY.get(j, "hold")} vt">{e(j)}</span></td>')


def sigtable(rows, more=()) -> str:
    """시세표: 지역별 핵심 지표를 한 줄씩. more는 '더 보기'를 눌러야 보이는 줄."""
    def tr(label, st, cls=""):
        return f'<tr class="{cls}"><th scope="row">{label}</th>{_sig_cells(st)}</tr>'
    body = "".join(tr(lb, st) for lb, st in rows) + "".join(tr(lb, st, "sig-more") for lb, st in more)
    btn = ('<button type="button" class="sig-toggle" onclick="var t=this.parentNode;t.classList.toggle(\'open\');'
           'this.textContent=t.classList.contains(\'open\')?\'접기\':\'시도 전체 보기\'">시도 전체 보기</button>'
           if more else "")
    return ('<div class="sigwrap"><div class="tbl"><table class="sigtbl"><thead>'
            '<tr><th rowspan="2">지역</th><th colspan="3">가격지수 변동</th><th colspan="3">시장 분위기</th>'
            '<th rowspan="2">판정</th></tr>'
            '<tr><th>3개월</th><th>6개월</th><th>1년</th><th>오른 단지</th><th>거래량</th><th>신고가 비중</th></tr>'
            f'</thead><tbody>{body}</tbody></table></div>{btn}<p class="sig-note">{SIG_NOTE}<br><span class="ai-note">{AI_NOTE}</span></p></div>')


def badge(j):
    return f'<b class="badge v-{VKEY.get(j, "hold")}">{j}</b>'


def chip(j):
    return f'<span class="vpill v-{VKEY.get(j, "hold")}">{ARROW.get(j, "")} {e(str(j))}</span>'


VKEY = {"상승": "up", "하락": "down", "보합": "flat", "판단 보류": "hold"}


def region_card(href, name, s, extra=""):
    j = s.get("판정") if isinstance(s.get("판정"), str) else "판단 보류"
    c3, c1 = pct(s.get("3개월")), pct(s.get("1년"))
    return (f'<a class="rcard" href="{href}"><div class="rc-top"><b>{e(name)}</b>{chip(j)}</div>'
            f'<div class="rc-nums"><div><small>3개월</small><strong class="{sign_cls(c3)}">{c3}</strong></div>'
            f'<div><small>1년</small><strong class="{sign_cls(c1)}">{c1}</strong></div></div>{extra}</a>')


def sibling_section(short, code, sib):
    """같은 시도의 다른 시군구로 가는 내부 링크(최근 3개월 가격지수 변동과 함께)."""
    sib = sib[sib["코드"] != code]
    if sib.empty:
        return ""
    items = []
    for _, r in sib.iterrows():
        j = r["판정"] if isinstance(r["판정"], str) and r["판정"] in VCOLOR else "판단 보류"
        c3 = pct(r["3개월"]) if pd.notna(r["3개월"]) else "-"
        items.append(f'<a class="plate" href="{r["코드"]}.html"><i style="background:{VCOLOR[j]}"></i>'
                     f'<span>{e(r["nm"])}</span><b class="{sign_cls(c3)}">{c3}</b></a>')
    return (f"<h2>{e(short)} 다른 시군구 시세</h2><p class='sub'>최근 3개월 가격지수 변동입니다. 누르면 그 지역의 "
            "실거래가 순위와 브리핑으로 갑니다.</p><div class='plates sib'>" + "".join(items) + "</div>")


def sgg_neighbors(limit=8):
    """시군구 경계(geo/sgg.geojson)에서 서로 맞닿거나 아주 가까운 시군구를 찾는다(시도 경계 넘어 포함).

    경계 꼭짓점을 약 1km 격자에 올려 같은·이웃 칸에 함께 있는 꼭짓점 수로 가까움을 잰다.
    섬처럼 이웃이 없으면 중심점이 가까운 3곳을 쓴다."""
    from collections import defaultdict
    from regions import GEOJSON
    g = json.loads(GEOJSON.read_text(encoding="utf-8"))
    cell = defaultdict(set)
    for f in g["features"]:
        c, geo = f["properties"]["sggcd"], f["geometry"]
        polys = [geo["coordinates"]] if geo["type"] == "Polygon" else geo["coordinates"]
        for ring in (r for poly in polys for r in poly):
            for x, y in ring:
                cell[(round(x * 100), round(y * 100))].add(c)
    adj = defaultdict(lambda: defaultdict(int))
    for (kx, ky), cs in cell.items():
        near = set().union(*(cell.get((kx + dx, ky + dy), set()) for dx in (-1, 0, 1) for dy in (-1, 0, 1)))
        for a in cs:
            for b in near - {a}:
                adj[a][b] += 1
    reg = regions().set_index("sggcd")
    out = {}
    for c in reg.index:
        nb = sorted(adj.get(c, {}).items(), key=lambda x: -x[1])
        if nb:
            out[c] = [b for b, _ in nb[:limit]]
        else:
            d = ((reg["lat"] - reg.at[c, "lat"]) ** 2 + (reg["lon"] - reg.at[c, "lon"]) ** 2).drop(c)
            out[c] = d.nsmallest(3).index.tolist()
    return out


def neighbor_section(code, nm, sido, nbs, S, reg):
    """인근 시군구와 가격지수·거래량·중위 거래가 비교 표(시도 경계 넘어 포함)."""
    rows_src = [c for c in [code] + nbs if c in S.index and c in reg.index]
    if len(rows_src) < 2:
        return ""
    rows = []
    for c in rows_src:
        r = S.loc[c]
        nmc = reg.at[c, "sggnm"] if reg.at[c, "sidocd"] == sido else reg.at[c, "지역명"]
        lab = f"<b>{e(nmc)}</b>" if c == code else f'<a href="{c}.html">{e(nmc)}</a>'
        c3 = pct(r["3개월"]) if pd.notna(r["3개월"]) else "-"
        c1 = pct(r["1년"]) if pd.notna(r["1년"]) else "-"
        n3 = f"{int(r['거래수_3개월']):,}건" if pd.notna(r["거래수_3개월"]) else "-"
        rows.append([lab, f'<span class="{sign_cls(c3)}">{c3}</span>', f'<span class="{sign_cls(c1)}">{c1}</span>',
                     eok(r["중위거래가"]), n3])
    sub = S.loc[rows_src]
    other = "(다른 시도 포함)" if any(reg.at[c, "sidocd"] != sido for c in rows_src) else ""
    note = ""
    if pd.notna(sub.at[code, "1년"]) and sub["1년"].notna().sum() >= 3:
        rk = int((sub["1년"] > sub.at[code, "1년"]).sum()) + 1
        note = (f" {e(nm)}의 1년 가격지수 변동({pct(sub.at[code, '1년'])})은 이 표의 {sub['1년'].notna().sum()}곳 중 "
                f"{rk}번째입니다.")
    return ("<h2 id='near'>인근 지역과 비교</h2><p class='sub'>경계가 맞닿거나 가까운 시군구입니다"
            f"{other}. "
            "가격지수는 같은 단지·같은 면적끼리 비교한 변동률, 거래 수와 중위 거래가는 최근 3개월 기준입니다."
            f"{note}</p>" + table(["지역", "3개월", "1년", "중위 거래가", "거래 수(3개월)"], rows, "near"))


# ───────────────────────── 월별 통계·오늘 공개 ─────────────────────────
def chg_word(v, up="늘었", down="줄었"):
    if v is None or pd.isna(v):
        return None
    if abs(v) < 0.05:
        return "같은 수준이었"
    return f"{abs(v):.1f}% {up if v > 0 else down}"


def summary_month(d):
    ok = d[(d["상태"] != "집계 중") & d["거래량"].notna()]
    return ok.index[-1] if len(ok) else None


def won(v_eok):
    """억 단위 숫자를 기사체 금액으로: 5.69 → 5억6,900만원."""
    man = int(round(v_eok * 10000))
    hi, lo = divmod(man, 10000)
    return (f"{hi}억" if hi else "") + (f"{lo:,}만원" if lo else ("원" if hi else "0원"))


def news_lines(name, d, m, last, gen):
    """기사에 그대로 인용할 수 있는 문장(숫자는 모두 집계값)."""
    r = d.loc[m]
    prev = m - pd.DateOffset(months=1)
    a, b = chg_word(r["거래량_전월"]), chg_word(r["거래량_전년"])
    base = f"{m:%Y년 %-m월} {name} 아파트 매매 거래는 {int(r['거래량']):,}건으로"
    if a and b:
        line = f"{base} 전월({prev:%-m월})보다 {a}고, 1년 전 같은 달보다 {b}다."
    elif a:
        line = f"{base} 전월({prev:%-m월})보다 {a}다."
    elif b:
        line = f"{base} 1년 전 같은 달보다 {b}다."
    else:
        line = f"{base} 집계됐다."
    out = [line]
    if pd.notna(r["중위가"]):
        y = chg_word(r["중위가_전년"], "높았", "낮았")
        out.append(f"직거래를 뺀 거래의 중위 거래가는 {won(r['중위가'])}"
                   + (f"으로 1년 전 같은 달보다 {y}다." if y else "이었다."))
    if pd.notna(r["지수_전월"]):
        out.append(f"같은 단지·같은 면적끼리 비교한 가격지수는 전월 대비 {pct(r['지수_전월'])}"
                   + (f", 1년 전 대비 {pct(r['지수_전년'])}였다." if pd.notna(r["지수_전년"]) else "였다."))
    note = ""
    if r["상태"] == "잠정":
        dl = m + pd.offsets.MonthEnd(0) + pd.Timedelta(days=30)
        note = f", {m:%-m월}분은 신고기한({dl:%-m월 %-d일}) 전 잠정치"
    src = f"자료: 국토교통부 아파트 매매 실거래가({gen:%Y.%m.%d} 집계{note}), 실거래가 리포트 계산"
    return out, src


def quote_card(m, lines, src, more=""):
    return (f'<div class="card quote"><div class="q-head"><b>{m:%Y년 %-m월} 요약</b></div>'
            + "".join(f"<p>{e(x)}</p>" for x in lines) + f'<p class="src">{e(src)}<br><span class="ai-note">{AI_NOTE}</span></p>{more}</div>')


def josa(word, a, b):
    """받침 있으면 a, 없으면 b (으로/로는 ㄹ받침도 b)."""
    ch = str(word)[-1:]
    if not ("가" <= ch <= "힣"):
        return b
    jong = (ord(ch) - 0xAC00) % 28
    if jong == 0 or (a == "으로" and jong == 8):
        return b
    return a


# 기간별 시세·주요 뉴스 대상 지역: (키, 이름, 시도코드, 제외할 시군구코드 앞 4자리)
GG_NORTH = {"4115": "의정부시", "4125": "동두천시", "4128": "고양시", "4131": "구리시", "4136": "남양주시",
            "4148": "파주시", "4163": "양주시", "4165": "포천시", "4180": "연천군", "4182": "가평군"}
FOCUS = [("11", "서울", "11", ()), ("41S", "경기남부", "41", tuple(GG_NORTH)),
         ("26", "부산", "26", ()), ("27", "대구", "27", ())]
FOCUS_NOTE = ("경기남부: 경기도 31개 시군 중 북부 10개 시군(" + "·".join(GG_NORTH.values())
              + ")을 뺀 21개 시군")
PERIODS = [("이번 주", 7), ("1개월", 30), ("2개월", 60), ("3개월", 90)]  # 부동산원 주간 발표와 같은 단위
MIN_PAIRS = 30  # 비교 단지·면적이 이보다 적으면 변동률을 내지 않는다


def focus_base(sido, excl=()):
    """한 지역의 분석 대상 거래(해제·직거래 제외)와 신고가 표시."""
    df = A.prepare(enrich(pd.read_parquet(OUT_DIR / f"trades_{sido}.parquet")))
    if excl:
        df = df[~df["시군구코드"].astype(str).str[:4].isin(excl)]
    return A.mark_new_highs(A.analysis_base(df))


def period_row(b, end, days):
    """최근 days일 계약과 바로 앞 같은 길이 기간을 같은 단지·같은 면적끼리 비교."""
    cs = end - pd.Timedelta(days=days - 1)
    pe = cs - pd.Timedelta(days=1)
    ps = pe - pd.Timedelta(days=days - 1)
    cur = b[(b["계약일자"] >= cs) & (b["계약일자"] <= end)]
    prv = b[(b["계약일자"] >= ps) & (b["계약일자"] <= pe)]
    m1 = cur.groupby("평형키")["거래금액"].median()
    m0 = prv.groupby("평형키")["거래금액"].median()
    j = m1.index.intersection(m0.index)
    chg = float(((m1[j] / m0[j] - 1) * 100).median()) if len(j) >= MIN_PAIRS else np.nan
    top = (cur.sort_values(["거래금액", "계약일자"], ascending=[False, True]).iloc[0] if len(cur) else None)
    return {"시작": cs, "끝": end, "직전시작": ps, "직전끝": pe, "변동": chg, "비교": int(len(j)),
            "거래": int(len(cur)), "신고가": int(cur["신고가"].sum()), "최고": top}


def pchg(v):
    """기간 변동률 표기: 소수 첫째 자리에서 0이면 부호 없이 0.0%."""
    if pd.isna(v):
        return "-"
    return "0.0%" if round(float(v), 1) == 0 else pct(v)


def dspan(a, b):
    return f"{a:%-m.%-d}~{b:%-m.%-d}"


def period_table(res) -> str:
    """서울·대구 기간별 표: 행=기간, 열=도시별 가격 변동·거래·신고가."""
    head = ('<tr><th rowspan="2">기간<br><small>계약일</small></th>'
            + "".join(f'<th colspan="3"><a href="r/{sd}.html">{n}</a></th>' for c, n, sd, _ in FOCUS) + "</tr><tr>"
            + "<th>가격 변동</th><th>거래</th><th>신고가</th>" * len(FOCUS) + "</tr>")
    body = ""
    for lb, _ in PERIODS:
        r0 = res[FOCUS[0][0]][lb]
        cells = ""
        for c, *_ in FOCUS:
            r = res[c][lb]
            v = (f'<td class="{sign_cls(pchg(r["변동"]))}">{pchg(r["변동"])}<small>{r["비교"]:,}곳 비교</small></td>'
                 if pd.notna(r["변동"]) else f'<td class="na">표본 부족<small>{r["비교"]:,}곳</small></td>')
            cells += v + f'<td>{r["거래"]:,}건</td><td>{r["신고가"]:,}건</td>'
        body += f'<tr><th scope="row">{lb}<small>{dspan(r0["시작"], r0["끝"])}</small></th>{cells}</tr>'
    return f'<div class="tbl"><table class="sigtbl ptbl"><thead>{head}</thead><tbody>{body}</tbody></table></div>'


def hbar_chart(title, rows, series, fmt, note="", zero_based=False) -> str:
    """가로 막대 묶음 그래프(SVG). rows=[(행 이름, 보조 글자)], series=[(이름, css클래스, [값|None], [막대 끝 글자])].
    값이 None이면 막대 없이 막대 끝 글자만 쓴다. 숫자는 모두 막대 끝에 그대로 적는다."""
    vals = [v for _, _, vs, _ in series for v in vs if v is not None and v == v]
    lo = min([0.0] + vals) if not zero_based else 0.0
    hi = max([0.0] + vals)
    span = (hi - lo) or 1.0
    lo, hi = lo - span * (0.08 if lo < 0 else 0), hi + span * 0.62  # 끝 글자 자리
    W, L, R, BH, GAP, PAD = 420, 74, 4, 15, 4, 12
    gh = len(series) * (BH + GAP) - GAP
    H = 26 + len(rows) * (gh + PAD * 2)
    x = lambda v: L + (v - lo) / (hi - lo) * (W - L - R)
    out = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img" aria-label="{e(title)}">']
    lg = 0
    for name, cls, _, _ in series:
        out.append(f'<rect x="{L + lg}" y="4" width="10" height="10" class="{cls}"/>'
                   f'<text x="{L + lg + 14}" y="13" class="lg">{e(name)}</text>')
        lg += 14 + len(name) * 12 + 14
    out.append(f'<line x1="{x(0):.1f}" x2="{x(0):.1f}" y1="22" y2="{H - 4}" class="zero"/>')
    y = 26
    for i, (rn, sub) in enumerate(rows):
        top = y + PAD
        out.append(f'<text x="0" y="{top + gh / 2 - 1:.1f}" class="rl">{e(rn)}</text>'
                   f'<text x="0" y="{top + gh / 2 + 13:.1f}" class="rs">{e(sub)}</text>')
        for k, (name, cls, vs, labels) in enumerate(series):
            by = top + k * (BH + GAP)
            v = vs[i]
            if v is None or v != v:
                out.append(f'<text x="{x(0) + 6:.1f}" y="{by + BH - 3}" class="vl na">{e(labels[i])}</text>')
                continue
            x0, x1 = sorted([x(0), x(v)])
            out.append(f'<rect x="{x0:.1f}" y="{by}" width="{max(x1 - x0, 1.5):.1f}" height="{BH}" class="{cls}"/>')
            tx, anc = (x1 + 5, "start") if v >= 0 else (x(0) + 5, "start")  # 음수도 0선 오른쪽에 글자
            out.append(f'<text x="{tx:.1f}" y="{by + BH - 3}" class="vl" text-anchor="{anc}">{e(labels[i])}</text>')
        if i < len(rows) - 1:
            out.append(f'<line x1="0" x2="{W}" y1="{top + gh + PAD:.1f}" y2="{top + gh + PAD:.1f}" class="sep"/>')
        y += gh + PAD * 2
    out.append("</svg>")
    return (f'<figure class="chartbox"><figcaption>{e(title)}</figcaption>{"".join(out)}'
            + (f'<p class="chart-note">{e(note)}</p>' if note else "") + "</figure>")


def period_charts(res) -> str:
    rows = [(lb, dspan(res[FOCUS[0][0]][lb]["시작"], res[FOCUS[0][0]][lb]["끝"])) for lb, _ in PERIODS]
    cls = {c: f"s{i + 1}" for i, (c, *_) in enumerate(FOCUS)}
    ch1 = []
    ch2 = []
    for c, n, *_ in FOCUS:
        rr = [res[c][lb] for lb, _ in PERIODS]
        ch1.append((n, cls[c], [None if pd.isna(r["변동"]) else round(float(r["변동"]), 1) for r in rr],
                    [f'{pchg(r["변동"])} ({r["비교"]:,}곳)' if pd.notna(r["변동"]) else f'표본 부족 ({r["비교"]}곳)'
                     for r in rr]))
        sh = [r["신고가"] / r["거래"] * 100 if r["거래"] else None for r in rr]
        ch2.append((n, cls[c], sh, [f'{v:.1f}% ({r["신고가"]:,}/{r["거래"]:,}건)' if v is not None else "거래 없음"
                                    for v, r in zip(sh, rr)]))
    return ('<div class="charts">'
            + hbar_chart("가격 변동 (같은 단지·같은 면적, 바로 앞 같은 기간 대비)", rows, ch1, None,
                         "괄호는 두 기간 모두 거래가 있어 비교한 단지·면적 수")
            + hbar_chart("거래 중 신고가 비중", rows, ch2, None, "괄호는 신고가 건수 / 거래 건수(해제·직거래 제외)",
                         zero_based=True)
            + "</div>")


def period_csv(res) -> str:
    import csv, io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["지역", "기간", "계약 시작", "계약 끝", "비교 기간 시작", "비교 기간 끝", "가격 변동(%)",
                "비교 단지·면적 수", "거래 건수", "신고가 건수"])
    for c, n, *_ in FOCUS:
        for lb, _ in PERIODS:
            r = res[c][lb]
            w.writerow([n, lb, f"{r['시작']:%Y-%m-%d}", f"{r['끝']:%Y-%m-%d}", f"{r['직전시작']:%Y-%m-%d}",
                        f"{r['직전끝']:%Y-%m-%d}", "" if pd.isna(r["변동"]) else round(r["변동"], 2), r["비교"],
                        r["거래"], r["신고가"]])
    return "\ufeff" + buf.getvalue()


PERIOD_BASIS = ("가격 변동: 기간 안에 거래된 단지·면적(전용면적 1㎡ 단위 반올림)마다 중위 거래가를 구해, 바로 앞 같은 길이 "
                "기간의 중위 거래가와 비교한 변동률의 중위값. 두 기간 모두 거래가 있는 단지·면적만 비교하며 "
                f"{MIN_PAIRS}곳 미만이면 '표본 부족'. 거래: 해제·직거래 제외 건수. 신고가: 2023년 12월 이후 같은 단지·같은 "
                "면적의 이전 날짜 최고가를 넘은 거래(이전 거래 2건 이상).")


def story_items(res, gen, data_end, limit=None, page=False):
    """주요 뉴스(서울·대구): SNS·숏폼에 그대로 쓰이므로 집계값 그대로 쓰고 항목마다 근거를 적는다."""
    src = (f"국토교통부 아파트 매매 실거래가(공공데이터포털, {gen:%Y.%m.%d} 집계), 실거래가 리포트 계산. "
           "최근 계약은 신고기한(계약 후 30일)이 지나지 않아 건수·순위가 바뀔 수 있음")
    items = []  # (분류, 문장, 링크, 근거)
    for c, city, sd, _ in FOCUS:
        rr = res[c]
        parts = [f"{lb} {pchg(rr[lb]['변동'])}" if pd.notna(rr[lb]["변동"]) else f"{lb} 표본 부족" for lb, _ in PERIODS]
        items.append((f"{city} 기간별 가격 변동",
                      f"{city} 아파트 거래가(같은 단지·같은 면적 비교)는 바로 앞 같은 기간과 비교해 {', '.join(parts)}였다.",
                      f"r/{sd}.html",
                      "기간(계약일): " + ", ".join(f"{lb} {dspan(rr[lb]['시작'], rr[lb]['끝'])} vs "
                                                 f"{dspan(rr[lb]['직전시작'], rr[lb]['직전끝'])}"
                                                 f"({rr[lb]['비교']:,}곳 비교)" for lb, _ in PERIODS)
                      + ". " + PERIOD_BASIS.split(" 거래:")[0]))
        w, m = rr["이번 주"], rr["1개월"]
        if w["최고"] is not None:
            t = w["최고"]
            line = (f"{dspan(w['시작'], w['끝'])} 계약된 {city} 아파트 최고가는 {t['시군구']} {t['법정동']} {t['단지명']} "
                    f"전용 {t['전용면적']:.2f}㎡({int(t['층'])}층) {won(t['거래금액'] / 10_000)}"
                    f"({t['계약일자']:%-m월 %-d일} 계약)이다.")
            t2 = m["최고"]
            if t2 is not None and not (t2["단지키"] == t["단지키"] and t2["계약일자"] == t["계약일자"]
                                       and t2["거래금액"] == t["거래금액"]):
                line += (f" 최근 1개월({dspan(m['시작'], m['끝'])})로 넓히면 {t2['시군구']} {t2['법정동']} {t2['단지명']} "
                         f"전용 {t2['전용면적']:.2f}㎡({int(t2['층'])}층) {won(t2['거래금액'] / 10_000)}"
                         f"({t2['계약일자']:%-m월 %-d일} 계약)이 가장 비쌌다.")
            items.append((f"{city} 최근 최고가 거래", line, f"r/{sd}.html",
                          "해제·직거래를 뺀 신고 거래 중 거래금액 최고. 신고된 실거래가 그대로"))
        items.append((f"{city} 신고가 거래",
                      f"{city}에서 이번 주(최근 7일, {dspan(w['시작'], w['끝'])}) 계약 {w['거래']:,}건 중 {w['신고가']:,}건, "
                      f"최근 1개월({dspan(m['시작'], m['끝'])}) {m['거래']:,}건 중 {m['신고가']:,}건이 같은 단지·같은 면적의 "
                      "이전 최고가를 넘었다.", f"r/{sd}.html",
                      "해제·직거래 제외 신고 거래 기준. 신고가: 2023년 12월 이후 같은 단지·같은 면적의 이전 날짜 최고가를 "
                      "넘은 거래(이전 거래 2건 이상)"))
    kinds = ["기간별 가격 변동", "최근 최고가 거래", "신고가 거래"]  # 같은 종류끼리 지역 순서대로
    items = sorted(items, key=lambda x: next((i for i, k in enumerate(kinds) if x[0].endswith(k)), 9))
    story_items.last = [{"분류": h, "문장": txt, "근거": why, "출처": src, "링크": u, "안내": AI_NOTE}
                        for h, txt, u, why in items]
    shown = items[:limit] if limit else items
    li = "".join(
        f'<li><div class="st-head"><b>{e(h)}</b></div>'
        f'<p>{e(txt)}</p><p class="st-why"><b>근거</b> {e(why)}</p>'
        f'<a class="st-more" href="{u}">자세히 →</a></li>' for h, txt, u, why in shown)
    sub = f"{gen:%Y년 %-m월 %-d일} 기준 · 서울·경기남부·부산·대구 아파트 실거래가를 매일 정리합니다."
    head = (f'<h1>주요 뉴스</h1><p class="sub">{sub}</p>' if page
            else f'<h2 id="news">주요 뉴스</h2><p class="sub">{sub}</p>')
    more = (f'<p class="more-in"><a href="news.html">주요 뉴스 {len(items)}건 전체 보기 →</a></p>'
            if limit and len(items) > limit else "")
    return (f'{head}<ol class="stories">{li}</ol>{more}'
            f'<p class="sig-note"><b>출처</b> {e(src)}<br>{e(FOCUS_NOTE)}<br><span class="ai-note">{AI_NOTE}</span></p>')


def vol_bar(v, vmax):
    if pd.isna(v) or not vmax:
        return "-"
    return (f'<span class="vbar"><i style="width:{max(v / vmax * 100, 2):.0f}%"></i></span>'
            f"<span>{int(v):,}</span>")


def month_chart(title, d, col, kind, fmt, note=""):
    """월별 세로 그래프(SVG). kind='bar'|'line'. 신고기한 전 달은 연한 색. 값은 마우스를 올리면 정확히 보이고,
    처음·마지막·최고·최저 값은 그림 위에 적는다."""
    v = d[col].astype(float)
    ok = v.notna()
    if ok.sum() < 2:
        return ""
    W, H, L, R, T, B = 300, 170, 6, 6, 20, 30
    n = len(d)
    step = (W - L - R) / n
    lo = min(0.0, float(v[ok].min())) if kind == "bar" else float(v[ok].min())
    hi = float(v[ok].max())
    if kind == "line":
        pad = (hi - lo) * 0.25 or abs(hi) * 0.02 or 1
        lo, hi = lo - pad, hi + pad
    else:  # 막대: 음수가 있으면 0 아래로도 그린다(순이동 등)
        hi = max(hi, 0.0) * 1.18
        lo *= 1.5
    y = lambda x: T + (1 - (x - lo) / ((hi - lo) or 1)) * (H - T - B)
    y0 = y(0) if kind == "bar" else H - B
    cx = lambda i: L + step * (i + 0.5)
    prov = [bool(st) for st in d["상태"]]
    idx_ok = np.flatnonzero(ok.to_numpy())
    marks = set()
    picks = ((int(idx_ok[-1]), int(np.nanargmax(v.to_numpy()))) if kind == "bar"  # 막대는 최고·최근만
             else (int(idx_ok[-1]), int(np.nanargmax(v.to_numpy())), int(np.nanargmin(v.to_numpy())), int(idx_ok[0])))
    for k in picks:
        if all(abs(k - m) > 1 for m in marks):  # 붙어 있는 글자는 겹치므로 하나만
            marks.add(k)
    out = [f'<svg viewBox="0 0 {W} {H}" class="chart mchart" role="img" aria-label="{e(title)}">',
           f'<line x1="{L}" x2="{W - R}" y1="{y0:.1f}" y2="{y0:.1f}" class="zero"/>']
    pts, labels = [], []
    for i, (m, val) in enumerate(zip(d.index, v)):
        if i % 3 == (n - 1) % 3 or i == 0:
            yl = f"{m:%y.%m}" if (i == 0 or m.month == 1) else f"{m:%-m}월"
            out.append(f'<text x="{cx(i):.1f}" y="{H - B + 14}" class="xl" text-anchor="middle">{yl}</text>')
        if pd.isna(val):
            continue
        tip = f"{m:%Y년 %-m월} {fmt(val)}" + (f" ({d['상태'].iloc[i]})" if prov[i] else "")
        if kind == "bar":
            bw = step * 0.68
            neg = val < 0
            out.append(f'<rect x="{cx(i) - bw / 2:.1f}" y="{(y0 if neg else y(val)):.1f}" width="{bw:.1f}" '
                       f'height="{max(abs(y(val) - y0), 1):.1f}" class="{"p" if prov[i] else "b"}{" n" if neg else ""}">'
                       f'<title>{e(tip)}</title></rect>')
        else:
            pts.append((cx(i), y(val), prov[i], tip))
        if i in marks:
            anc = "start" if i <= 1 else "end" if i >= n - 2 else "middle"
            tx = cx(i) - (step * 0.4 if anc == "start" else -step * 0.4 if anc == "end" else 0)
            below = kind == "line" and i == int(np.nanargmin(v.to_numpy()))  # 최저점 글자는 점 아래
            below = below or (kind == "bar" and val < 0)  # 음수 막대 글자는 막대 아래
            ty = y(val) + 15 if below else y(val) - 6
            labels.append(f'<text x="{tx:.1f}" y="{ty:.1f}" class="vl" text-anchor="{anc}">{e(fmt(val))}</text>')
    if pts:
        solid = [p for p in pts if not p[2]]
        for seg, cls in ((solid, "ln"), ([solid[-1]] + [p for p in pts if p[2]] if solid else [], "ln p")):
            if len(seg) >= 2:
                out.append(f'<polyline points="{" ".join(f"{a:.1f},{b:.1f}" for a, b, *_ in seg)}" class="{cls}"/>')
        for a, b, pv, tip in pts:
            out.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="3" class="{"p" if pv else "b"}"><title>{e(tip)}</title></circle>')
    out += labels
    out.append("</svg>")
    return (f'<figure class="chartbox"><figcaption>{e(title)}</figcaption>{"".join(out)}'
            + (f'<p class="chart-note">{e(note)}</p>' if note else "") + "</figure>")


def month_charts(d) -> str:
    di = d.copy()
    base_i = di["지수"].first_valid_index()
    if base_i is not None:
        di["지수100"] = di["지수"] / di.loc[base_i, "지수"] * 100
    charts = [month_chart("월별 거래량", di, "거래량", "bar", lambda x: f"{x:,.0f}건", "해제 거래 제외, 직거래 포함"),
              month_chart("중위 거래가", di, "중위가", "line", lambda x: f"{x:.2f}억",
                          "직거래 제외 거래의 중간값")]
    if base_i is not None:
        charts.append(month_chart(f"가격지수 ({base_i:%y.%m}=100)", di, "지수100", "line", lambda x: f"{x:.1f}",
                                  "같은 단지·같은 면적 비교 지수(자체 계산)"))
    return ('<div class="charts mcharts">' + "".join(charts) + "</div>"
            '<p class="chart-note"><span class="pdot"></span> 연한 색: 신고기한(계약 후 30일) 전이라 숫자가 늘 수 있는 달 · '
            '그래프에 마우스를 올리면 달별 값이 보입니다.</p>')


def monthly_section(name, d, last, gen, anchor="monthly"):
    m = summary_month(d)
    if m is None:
        return ""
    lines, src = news_lines(name, d, m, last, gen)
    vmax = d["거래량"].max()
    rows = []
    for mm, r in d.iloc[::-1].iterrows():
        tag = f' <small class="tag">{r["상태"]}</small>' if r["상태"] else ""
        rows.append((f"{mm:%y.%m}{tag}", vol_bar(r["거래량"], vmax),
                     f'<span class="{sign_cls(pct(r["거래량_전월"]))}">{pct(r["거래량_전월"], 0)}</span>',
                     f'<span class="{sign_cls(pct(r["거래량_전년"]))}">{pct(r["거래량_전년"], 0)}</span>',
                     eok(r["중위가"]), f'{r["평당가"]:,.0f}만' if pd.notna(r["평당가"]) else "-",
                     f'<span class="{sign_cls(pct(r["지수_전월"]))}">{pct(r["지수_전월"])}</span>',
                     f'<span class="{sign_cls(pct(r["지수_전년"]))}">{pct(r["지수_전년"])}</span>'))
    return (f'<h2 id="{anchor}">{e(name)} 월별 통계</h2><p class="sub">계약월 기준입니다. 거래량은 해제 거래를 뺀 '
            "전체 매매 신고, 가격은 직거래를 뺀 거래 기준입니다. 실거래는 계약 후 30일 안에 신고하므로 최근 두 달은 "
            "숫자가 더 늘어날 수 있습니다.</p>"
            + quote_card(m, lines, src) + month_charts(d)
            + '<details class="as-table"><summary>표로 보기</summary>'
            + table(["계약월", "거래량", "전월 대비", "전년 동월 대비", "중위 거래가", "중위 평당가",
                     "가격지수 전월 대비", "가격지수 1년"], rows, "monthly") + "</details>")


def fresh_rows(df, by_sgg, counts=None, up="../"):
    df = df[~df["해제"]].sort_values(["거래금액", "계약일자"], ascending=[False, False])
    if by_sgg:
        df = df.drop_duplicates("시군구코드")
    rows = []
    for i, r in enumerate(df.head(10 if not by_sgg else 999).itertuples()):
        first = f'<a href="{r.시군구코드}.html">{e(r.시군구)}</a>' if by_sgg == "link" else e(r.시군구)
        lead = [first] if by_sgg else [i + 1]
        tail = [f"{counts.get(r.시군구코드, 0):,}건"] if counts is not None else [e(r.법정동)]
        rows.append((*lead, cx_name(r.단지키, r.단지명, up), f"<b>{eok(r.거래금액_억)}</b>", f"{r.전용면적:.0f}㎡",
                     f"{int(r.층)}층" if pd.notna(r.층) else "-", f"{r.계약일자:%m.%d}",
                     "직거래" if r.거래유형 == "직거래" else "중개", *tail))
    return rows


FRESH_HEAD_SGG = ["시군구", "단지", "거래가", "전용", "층", "계약일", "유형", "오늘 공개"]
FRESH_HEAD = ["순위", "단지", "거래가", "전용", "층", "계약일", "유형", "법정동"]


def subnav(items):
    """페이지 안 하위 메뉴(섹션 바로가기)."""
    return '<nav class="subnav">' + "".join(f'<a href="#{a}">{e(t)}</a>' for a, t in items if a) + "</nav>"


# ───────────────────────── 전국 통계 페이지 서로 잇기 ─────────────────────────
RELATED = "<!--K-RELATED-->"
NAT_PAGES = {"stats.html": "월간 통계", "today.html": "오늘 공개 거래", "size.html": "84㎡·59㎡ 순위",
             "pyeong.html": "3.3㎡당 시세 순위", "volume.html": "거래 많은 단지", "highs.html": "신고가 거래",
             "change.html": "오른 곳·내린 곳", "unsold.html": "미분양 현황", "weekly.html": "주간 시세 동향", "map.html": "시세 지도"}
# 단지 페이지에 '이 단지가 실린 전국 통계'를 보여 줄 때 살펴보는 전국 순위 페이지(날마다 바뀌는 today는 뺌)
NATIN = "<!--K-NATIN-->"
NATIN_PAGES = ("size.html", "pyeong.html", "volume.html", "highs.html", "change.html")

# 전국 통계 페이지 Dataset JSON-LD의 원자료(isBasedOn). 키 ""는 실거래가 기반 페이지 기본값.
_MOLIT = {"@type": "Dataset", "name": "국토교통부 아파트 매매 실거래가 자료",
          "creator": {"@type": "Organization", "name": "국토교통부"}, "url": "https://www.data.go.kr/"}
DATASET_SRC = {"": _MOLIT,
               "unsold.html": {"@type": "Dataset", "name": "국토교통부 미분양주택현황(시·군·구별)",
                               "creator": {"@type": "Organization", "name": "국토교통부"}, "url": "https://kosis.kr/"},
               "weekly.html": {"@type": "Dataset", "name": "한국부동산원 주간 아파트 매매가격지수",
                               "creator": {"@type": "Organization", "name": "한국부동산원"}, "url": "https://www.reb.or.kr/r-one/"}}


def nat_card_fact(path, desc):
    """페이지 설명문(실제 숫자로 쓴 문장)에서 카드에 넣을 핵심 한 줄을 고른다. 알맞은 문장이 없으면 빈 값."""
    parts = [x.strip().rstrip(".") for x in desc.split(". ") if x.strip()]
    if not parts:
        return ""
    if path in ("size.html", "volume.html") and len(parts) > 1 and parts[1].startswith("1위"):
        return ("84㎡ 중위 거래가 " if path == "size.html" else "최근 3개월 거래 수 ") + parts[1]
    if path == "today.html":
        m = re.match(r"(.*실거래 [\d,]+건)", parts[0])
        return m.group(1) if m else ""
    first = re.sub(r"^\d{4}\.\d{2}\.\d{2}까지 ", "", parts[0])
    return first if re.search(r"\d", first) else ""


# ───────────────────────── 페이지 틀 ─────────────────────────
class Site:
    def __init__(self, out: Path, base_url: str):
        self.out, self.base_url = out, base_url.rstrip("/")
        self.pages = []
        self.nat_cards = {}  # 전국 통계 페이지 경로 → 카드에 쓸 실제 숫자 한 줄(설명문에서 뽑음)
        g = lambda k: ads.conf(k)  # noqa: E731
        self.ga = ads.ga_head(g("GA_ID"))
        self.tr = ads.tracker_head(g("TRACKER_URL"))
        self.head_ads = self.ga + ("\n" if self.ga else "") + self.tr + ads.adsense_head(g("ADSENSE_CLIENT"))
        self.adfit = ads.adfit(g("ADFIT_UNIT_PC"), g("ADFIT_UNIT_MO"))
        self.coupang = ads.coupang_block(g("COUPANG_ID"), g("COUPANG_TRACKING"), g("COUPANG_TEMPLATE"))
        self.ads_txt = ads.ads_txt(g("ADSENSE_CLIENT"))
        # 검색엔진 소유 확인(네이버 서치어드바이저·빙 웹마스터). 값이 있을 때만 meta를 넣는다.
        self.verify = "".join(f'\n<meta name="{n}" content="{e(v)}">' for n, v in [
            ("naver-site-verification", g("NAVER_SITE_VERIFICATION")), ("msvalidate.01", g("BING_SITE_VERIFICATION"))]
            if re.fullmatch(r"[A-Za-z0-9_-]{8,80}", v))

    def url(self, path):
        return f"{self.base_url}/" if path == "index.html" else f"{self.base_url}/{path}"

    def write(self, path: str, title: str, desc: str, body: str, crumbs=None, index=True, place=None):
        depth = path.count("/")
        up = "../" * depth
        # 첫 화면 링크는 디렉터리 경로(./ 또는 ../)로 건다. /index.html 이라는 별도 URL이
        # 생겨 검색엔진이 표준(canonical)과 다른 주소를 고르는 문제를 막는다.
        home = up or "./"
        url = self.url(path)
        robots = "" if index else '<meta name="robots" content="noindex">\n'
        crumb = ""
        if crumbs:
            crumb = '<nav class="crumb">' + " › ".join(
                f'<a href="{home if h == "index.html" else up + h}">{e(t)}</a>' if h else e(t)
                for t, h in crumbs) + "</nav>"
        ld = self.jsonld(path, crumbs, title, desc, place)
        doc = f"""<!doctype html>
<html lang="ko"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title><meta name="description" content="{e(desc)}">
{robots}<link rel="canonical" href="{url}">
<meta property="og:title" content="{e(title)}"><meta property="og:description" content="{e(desc)}">
<meta property="og:type" content="{'article' if path in REPORT_META else 'website'}"><meta property="og:url" content="{url}">
<meta property="og:site_name" content="실거래가 리포트"><meta property="og:locale" content="ko_KR">
<meta property="og:image" content="{self.base_url}/og.png"><meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630"><meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#FFFFFF">{self.verify}
<link rel="icon" href="{up}mark.svg" type="image/svg+xml"><link rel="apple-touch-icon" href="{up}logo-mark.png">
<link rel="preconnect" href="https://cdn.jsdelivr.net" crossorigin>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<link rel="stylesheet" href="{up}style.css">
{ld}{self.head_ads}
</head><body>
<header class="top"><div class="shell bar">
<button type="button" class="navbtn" aria-label="메뉴 열기" aria-controls="side" aria-expanded="false"
 onclick="kNav(this)"><span></span><span></span><span></span></button>
<a class="logo" href="{home}">{MARK}<span>실거래가 리포트</span></a>
<form class="search" role="search" onsubmit="return kGo(this)"><input name="q" list="k-regions" autocomplete="off"
 placeholder="지역·단지명 검색" aria-label="지역·아파트 단지 검색"
 onfocus="kCx()"><button>검색</button></form>
</div></header>
<div class="shell layout">{self.side(path, up)}<div class="scrim" onclick="kNav()"></div>
<main class="content">{crumb}{body}</main></div>
<footer class="foot"><div class="shell">
<div class="brand">{MARK}<span>실거래가 리포트</span></div>
<p>국토교통부 아파트 매매 실거래가를 매일 새벽 받아 전국 시군구의 가격 흐름을 계산합니다.</p>
<p>실거래가: 국토교통부(공공데이터포털). 미분양·주택 준공: 국토교통부, 인구 이동: 국가데이터처(KOSIS). 주간 시세 동향: 한국부동산원(R-ONE).
행정구역 경계: 통계청 SGIS, vuski/admdongkor(CC BY 4.0).</p>
<p>통계 분석에 AI를 활용했습니다. 이 사이트는 참고 자료이며 투자 판단의 근거로 정확성을 보증하지 않습니다.</p>
<p class="links sido">{"".join(f'<a href="{up}r/{c}.html">{n}</a>' for c, n in SIDO_SHORT.items())}</p>
<p class="links"><a href="{up}about.html">기준 안내</a><a href="{up}privacy.html">개인정보처리방침</a>
<a href="{up}about.html#contact">문의</a></p>
</div></footer>
<datalist id="k-regions"></datalist><script>window.K_UP="{up}"</script><script src="{up}regions.js" defer></script>{COPY_JS}
</body></html>"""
        f = self.out / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(doc, encoding="utf-8")
        if index:
            self.pages.append(path)
        if path in NAT_PAGES:
            fact = nat_card_fact(path, desc)
            if fact:
                self.nat_cards[path] = fact

    def related_nat(self):
        """전국 통계 페이지 끝(쿠팡 배너 위) RELATED 자리에 '다른 전국 통계' 카드를 채운다.
        카드 숫자는 각 페이지가 만들어진 뒤에야 알 수 있어 마지막에 파일을 고쳐 쓴다."""
        for path in NAT_PAGES:
            f = self.out / path
            if not f.exists():
                continue
            doc = f.read_text(encoding="utf-8")
            if RELATED not in doc:
                continue
            cards = "".join(
                f'<a class="rcard" href="{p}"><div class="rc-top"><b>{e(NAT_PAGES[p])}</b></div>'
                f'<div class="rc-foot">{e(fact)}</div></a>'
                for p in NAT_PAGES if p != path and (fact := self.nat_cards.get(p)))
            block = ('<section class="related" aria-labelledby="rel-h"><h2 id="rel-h">다른 전국 통계 보기</h2>'
                     f'<div class="rgrid">{cards}</div></section>') if cards else ""
            f.write_text(doc.replace(RELATED, block), encoding="utf-8")

    def natin_cx(self):
        """단지 페이지 첫 요약 끝 NATIN 자리에 '이 단지가 실린 전국 통계'(페이지·표 제목) 링크를 채운다.
        전국 순위 페이지가 다 만들어진 뒤에야 어느 단지가 어느 표에 실렸는지 알 수 있어 마지막에 고쳐 쓴다."""
        hits = {}
        for path in NATIN_PAGES:
            f = self.out / path
            if not f.exists():
                continue
            m = re.search(r"<main[^>]*>(.*)</main>", f.read_text(encoding="utf-8"), re.S)
            if not m:
                continue
            for sec in re.split(r"(?=<h2 id=)", m.group(1))[1:]:
                h = re.match(r"<h2 id=['\"]([^'\"]+)['\"]>(.*?)</h2>", sec, re.S)
                if not h:
                    continue
                name = re.sub(r"\s+\d+$", "", re.sub(r"<[^>]+>", "", h.group(2))).strip()
                for k in dict.fromkeys(re.findall(r'href="c/([^"/]+)\.html"', sec)):
                    hits.setdefault(k, []).append((path, h.group(1), name))
        n = 0
        for f in (self.out / "c").glob("*.html"):
            doc = f.read_text(encoding="utf-8")
            if NATIN not in doc:
                continue
            hs = hits.get(f.stem, [])[:6]
            block = ""
            if hs:
                n += 1
                block = ('<p class="natin">이 단지가 실린 전국 통계: ' + " · ".join(
                    f'<a href="../{p}#{a}">{e(NAT_PAGES[p])} – {t}</a>' for p, a, t in hs) + "</p>")
            f.write_text(doc.replace(NATIN, block), encoding="utf-8")
        print(f"전국 통계에 실린 단지 페이지: {n:,}곳")

    def side(self, path, up):
        """왼쪽 트리 메뉴: 시세 보기 / 지역별 시세(시도 ▸ 시군구) / 안내. 지금 보는 페이지와 그 시도를 펼쳐 둔다."""
        cur_sido = path[2:4] if path.startswith(("r/", "c/")) else None

        def link(href, text, cls=""):
            on = " on" if href == path else ""
            cur = ' aria-current="page"' if on else ""
            target = (up or "./") if href == "index.html" else up + href
            return f'<a class="{(cls + on).strip()}" href="{target}"{cur}>{e(text)}</a>'

        wk = getattr(self, "has_weekly", False)
        # 정책 담당자·기자가 보는 순서: 지금 시장 → 가격 흐름 → 거래·공급 → 단지 순위 → 지역 → 기준
        groups = [
            ("지금 시장", [("index.html", "전국 상황판")] + ([("map.html", "시세 지도"), ("weekly.html", "주간 시세 (부동산원)")] if wk else [])
             + [("news.html", "기사용 주요 숫자"), ("reports.html", "월간 시장 리포트")]),
            ("가격 흐름", [("stats.html", "월간 통계 (실거래)"), ("change.html", "오른 곳·내린 곳"), ("highs.html", "신고가 거래")]),
            ("거래·공급", [("today.html", "오늘 공개된 거래"), ("volume.html", "거래 많은 단지"), ("unsold.html", "미분양")]),
            ("단지 순위", [("size.html", "84㎡·59㎡ 순위"), ("pyeong.html", "3.3㎡당 시세 순위")]),
        ]
        out = ['<aside class="side" id="side"><nav aria-label="사이트 메뉴">']
        for gname, items in groups:
            out.append(f'<p class="side-h">{e(gname)}</p><ul class="tree">' + "".join(f"<li>{link(h, t)}</li>" for h, t in items) + "</ul>")
        out.append('<p class="side-h">지역별 시세</p><ul class="tree">')
        for sido, short, subs in getattr(self, "tree", []):
            op = " open" if sido == cur_sido else ""
            kids = "".join(f"<li>{link(f'r/{c}.html', nm)}</li>" for c, nm in subs)
            out.append(f'<li><details{op}><summary>{e(short)}</summary><ul>'
                       f'<li>{link(f"r/{sido}.html", f"{short} 전체", "all")}</li>{kids}</ul></details></li>')
        out.append('</ul><p class="side-h">기준·자료</p><ul class="tree">'
                   + (f'<li><a href="{up or "./"}#basis">숫자 작성 기준</a></li>' if wk else "")
                   + f'<li>{link("about.html", "데이터 출처·방법")}</li>'
                   f'<li><a href="{up}data/region_period.csv" download>표 데이터 내려받기 (CSV)</a></li>'
                   f'<li>{link("privacy.html", "개인정보처리방침")}</li>'
                   '</ul></nav></aside>')
        return "".join(out)

    def jsonld(self, path, crumbs, title="", desc="", place=None):
        """검색 결과에 경로(전국 › 시도 › 시군구)가 보이도록 BreadcrumbList, 첫 화면엔 WebSite."""
        if path == "index.html":
            org = {"@type": "Organization", "@id": f"{self.base_url}/#org", "name": "실거래가 리포트",
                   "url": f"{self.base_url}/", "logo": f"{self.base_url}/logo-mark.png"}
            d = {"@context": "https://schema.org", "@graph": [org, {
                "@type": "WebSite", "name": "실거래가 리포트", "alternateName": "실거래가 리포트 전국 아파트 실거래가",
                "url": f"{self.base_url}/", "inLanguage": "ko", "publisher": {"@id": f"{self.base_url}/#org"}}]}
        elif crumbs:
            d = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": i + 1, "name": t, "item": self.url(h or path)}
                for i, (t, h) in enumerate(crumbs)]}
            if path in REPORT_META:  # 운영자가 쓴 월간 리포트: 기사(Article)로 표시
                t, day = REPORT_META[path]
                org = {"@type": "Organization", "@id": f"{self.base_url}/#org", "name": "실거래가 리포트",
                       "url": f"{self.base_url}/", "logo": f"{self.base_url}/logo-mark.png"}
                art = {"@type": "Article", "headline": t, "datePublished": day, "dateModified": day,
                       "inLanguage": "ko", "mainEntityOfPage": self.url(path), "image": f"{self.base_url}/og.png",
                       "author": {"@id": f"{self.base_url}/#org"}, "publisher": {"@id": f"{self.base_url}/#org"}}
                d.pop("@context")
                d = {"@context": "https://schema.org", "@graph": [org, art, d]}
            elif (path in NAT_PAGES or path.startswith("r/")) and len(desc) >= 50:
                # 전국 통계 표·시도·시군구 페이지(월별 통계 표): 구글 데이터세트 검색에 잡히도록 Dataset
                area = " ".join(t for t, _ in crumbs[1:]) if path.startswith("r/") else "대한민국"
                org ={"@type": "Organization", "@id": f"{self.base_url}/#org", "name": "실거래가 리포트",
                       "url": f"{self.base_url}/", "logo": f"{self.base_url}/logo-mark.png"}
                ds = {"@type": "Dataset", "name": title.split(" | ")[0][:110],
                      "description": desc[:5000], "url": self.url(path), "inLanguage": "ko",
                      "isAccessibleForFree": True, "spatialCoverage": {"@type": "Place", "name": area or "대한민국"},
                      "creator": {"@id": f"{self.base_url}/#org"}, "publisher": {"@id": f"{self.base_url}/#org"},
                      "isBasedOn": DATASET_SRC.get(path, DATASET_SRC[""])}
                if getattr(self, "lastmod", ""):
                    ds["dateModified"] = self.lastmod
                d.pop("@context")
                d = {"@context": "https://schema.org", "@graph": [org, ds, d]}
            elif place:  # 단지 페이지: 본문 머리에 보이는 단지명·주소를 ApartmentComplex로
                d.pop("@context")
                d = {"@context": "https://schema.org", "@graph": [dict(place, url=self.url(path)), d]}
        else:
            return ""
        js = json.dumps(d, ensure_ascii=False).replace("</", "<\\/")
        return f'<script type="application/ld+json">{js}</script>\n'

    def ad(self):
        return self.adfit

    def finish(self):
        self.related_nat()
        self.natin_cx()
        lm = f"<lastmod>{self.lastmod}</lastmod>" if getattr(self, "lastmod", "") else ""
        # 사이트맵을 페이지 종류별로 나누고 sitemap.xml은 색인(sitemapindex)으로 둔다.
        # 서치 콘솔이 하위 사이트맵마다 '제출됨/색인됨'을 따로 보여 줘서 단지(c/)·지역(r/) 페이지의
        # 색인 비율을 따로 볼 수 있다. 제출 주소(sitemap.xml)·robots.txt는 그대로.
        groups = {"sitemap-main.xml": [], "sitemap-region.xml": [], "sitemap-complex.xml": []}
        for p in self.pages:
            k = "sitemap-complex.xml" if p.startswith("c/") else "sitemap-region.xml" if p.startswith("r/") else "sitemap-main.xml"
            groups[k].append(p)
        idx = []
        for name, ps in groups.items():
            if not ps:
                continue
            urls = "".join(f"<url><loc>{self.url(p)}</loc>{lm}</url>" for p in ps)
            (self.out / name).write_text(
                f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f"{urls}</urlset>", encoding="utf-8")
            idx.append(f"<sitemap><loc>{self.base_url}/{name}</loc>{lm}</sitemap>")
        (self.out / "sitemap.xml").write_text(
            f'<?xml version="1.0" encoding="UTF-8"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{''.join(idx)}</sitemapindex>", encoding="utf-8")
        admin_path = os.environ.get("ADMIN_PATH", "ljh.html").strip("/")
        tracker = os.environ.get("TRACKER_URL", "").rstrip("/")
        robots = f"User-agent: *\nAllow: /\n"
        if tracker and re.fullmatch(r"[a-z0-9._-]+", admin_path):
            # 운영자용 바로가기: k-apts.co.kr/<admin_path> → 접속 기록 관리자 화면(비밀번호는 서버가 확인)
            f = self.out / admin_path if admin_path.endswith(".html") else self.out / admin_path / "index.html"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(
                '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="robots" content="noindex,nofollow">'
                f'<meta http-equiv="refresh" content="0;url={tracker}/admin"><title>이동 중</title></head>'
                f'<body><a href="{tracker}/admin">관리자 화면으로 이동</a></body></html>', encoding="utf-8")
            robots += f"Disallow: /{admin_path}\n"
        (self.out / "robots.txt").write_text(robots + f"Sitemap: {self.base_url}/sitemap.xml\n")
        if self.ads_txt:
            (self.out / "ads.txt").write_text(self.ads_txt)
        domain = os.environ.get("SITE_DOMAIN", "").strip()
        if domain:
            (self.out / "CNAME").write_text(domain + "\n")
        (self.out / ".nojekyll").write_text("")


# ───────────────────────── 계산 ─────────────────────────
def load_sido(sido, ref):
    raw = A.prepare(enrich(pd.read_parquet(OUT_DIR / f"trades_{sido}.parquet")))
    t_all = raw[~raw["해제"]]
    t = t_all[t_all["거래유형"] != "직거래"]
    last = pd.Timestamp(t["계약일자"].max())
    recent = t[t["계약일자"] > last - pd.Timedelta(days=30)]
    q3 = t[t["계약일자"] > last - pd.Timedelta(days=90)]
    pc = A.price_changes(t[t["계약월"] <= ref], ref)
    pc = pc[(pc["최근_건수"] >= 2) & (pc["1년전_건수"] >= 2)].dropna(subset=["1년전대비"]).copy()
    pc["구간"] = pd.cut(pc["1년전대비"], [10, 20, 30, np.inf], right=False,
                      labels=["10~20%", "20~30%", "30% 이상"]).astype(str)
    return recent, pc, last, q3, raw, t_all, t


SIZES = [("84", "전용 84㎡ 안팎(이른바 국민평형)", 80, 86), ("59", "전용 59㎡ 안팎", 55, 62)]


def size_section(q3, name, last):
    """많이 찾는 면적(84㎡·59㎡)의 최근 3개월 단지별 중위 거래가 순위."""
    out = []
    for key, label, lo, hi in SIZES:
        g = q3[(q3["전용면적"] >= lo) & (q3["전용면적"] < hi)]
        if len(g) < 5:
            continue
        agg = (g.groupby("단지키").agg(단지명=("단지명", "first"), 법정동=("법정동", "first"),
                                     준공=("건축년도", "max"), 중위=("거래금액_억", "median"),
                                     최저=("거래금액_억", "min"), 최고=("거래금액_억", "max"),
                                     건수=("거래금액_억", "size"))
               .sort_values(["중위", "건수"], ascending=False).head(10))
        rows = [(i + 1, cx_name(r.Index, r.단지명), f"<b>{eok(r.중위)}</b>",
                 eok(r.최저) if r.건수 > 1 else "-", eok(r.최고) if r.건수 > 1 else "-", f"{r.건수}건",
                 e(r.법정동), int(r.준공) if pd.notna(r.준공) else "-") for i, r in enumerate(agg.itertuples())]
        out.append(f'<h3 id="s{key}">{label}</h3><p class="sub">거래 {len(g):,}건, 전체 중위 거래가 '
                   f'{eok(g["거래금액_억"].median())}. 단지별 중위 거래가가 높은 10곳입니다.</p>'
                   + table(["순위", "단지", "중위", "최저", "최고", "거래", "법정동", "준공"], rows, "rank"))
    if not out:
        return ""
    return (f"<h2 id='size'>{e(name)} 많이 찾는 면적별 시세</h2><p class='sub'>계약일 "
            f"{last - pd.Timedelta(days=89):%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래(해제·직거래 제외)로 "
            "같은 면적대끼리 비교했습니다.</p>" + "".join(out))


def sido_size_section(q3, subs, short, last, min_n=5):
    """시도 페이지: 시군구별 84㎡·59㎡ 최근 3개월 중위 거래가 비교(거래 min_n건 미만 칸은 '-')."""
    k84, k59 = SIZES[0], SIZES[1]
    def band(g, sz):
        return g[(g["전용면적"] >= sz[2]) & (g["전용면적"] < sz[3])]
    rows = []
    for _, rg in subs.iterrows():
        g = q3[q3["시군구코드"] == rg["sggcd"]]
        a, b = band(g, k84), band(g, k59)
        if len(a) < min_n and len(b) < min_n:
            continue
        top = None
        if len(a) >= min_n:
            agg = a.groupby("단지키").agg(단지명=("단지명", "first"), 중위=("거래금액_억", "median"),
                                       건수=("거래금액_억", "size"))
            top = agg.sort_values(["중위", "건수"], ascending=False).iloc[0]
        rows.append(dict(code=rg["sggcd"], nm=rg["sggnm"],
                         m84=a["거래금액_억"].median() if len(a) >= min_n else np.nan, n84=len(a),
                         m59=b["거래금액_억"].median() if len(b) >= min_n else np.nan, n59=len(b), top=top))
    if len(rows) < 2:
        return ""
    rows.sort(key=lambda r: (-(r["m84"] if pd.notna(r["m84"]) else -1), -(r["m59"] if pd.notna(r["m59"]) else -1)))
    v = [r for r in rows if pd.notna(r["m84"])]
    lead = ""
    if len(v) >= 2:
        hi, lo = v[0], v[-1]
        lead = (f"전용 84㎡ 안팎 중위 거래가는 <b>{e(hi['nm'])} {eok(hi['m84'])}</b>으로 가장 높고, "
                f"{e(lo['nm'])} {eok(lo['m84'])}으로 가장 낮아 {hi['m84'] / lo['m84']:.1f}배 차이입니다. ")
    a84 = q3[(q3["전용면적"] >= k84[2]) & (q3["전용면적"] < k84[3])]
    if len(a84) >= min_n:
        lead += f"{e(short)} 전체 84㎡ 거래는 {len(a84):,}건, 중위 {eok(a84['거래금액_억'].median())}입니다."
    def cell(m, n):
        return f"<b>{eok(m)}</b> <span class='muted'>{n:,}건</span>" if pd.notna(m) else "-"
    trs = [(f'<a href="{r["code"]}.html#size">{e(r["nm"])}</a>', cell(r["m84"], r["n84"]), cell(r["m59"], r["n59"]),
            f"{cx_name(r['top'].name, r['top'].단지명)} {eok(r['top'].중위)}" if r["top"] is not None else "-") for r in rows]
    return (f"<h2 id='size'>{e(short)} 시군구별 국민평형(84㎡)·59㎡ 시세</h2><p class='sub'>계약일 "
            f"{last - pd.Timedelta(days=89):%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래(해제·직거래 제외)의 면적대별 "
            f"중위 거래가입니다. 거래 {min_n}건 미만은 '-'로 두었고, 시군구를 누르면 단지별 순위를 볼 수 있습니다.</p>"
            + (f"<p>{lead}</p>" if lead else "")
            + table(["시군구", "84㎡ 중위", "59㎡ 중위", "84㎡ 중위가 가장 높은 단지"], trs))


def dong_section(dg, sgg_nm, ref, show=12):
    """법정동(동네)별 최근 3개월 시세 — data 브랜치 dong.parquet 집계 그대로. 거래 3건 미만 동은 뺀다."""
    dg = dg[dg["거래수_3개월"].fillna(0) >= 3].dropna(subset=["중위거래가"])
    if len(dg) < 2:
        return ""
    dg = dg.sort_values(["중위거래가", "거래수_3개월"], ascending=False)
    busy = dg.sort_values("거래수_3개월", ascending=False).iloc[0]
    top = dg.iloc[0]
    lines = [f"최근 3개월 거래가 가장 많은 동네는 {busy['법정동']}({int(busy['거래수_3개월']):,}건), "
             f"중위 거래가가 가장 높은 곳은 {top['법정동']}({eok(top['중위거래가'])})입니다."]
    ch = dg.dropna(subset=["동일단지_1년"])
    if len(ch) >= 2:
        hi, lo = ch.loc[ch["동일단지_1년"].idxmax()], ch.loc[ch["동일단지_1년"].idxmin()]
        lines.append(f"같은 단지끼리 1년 전과 비교하면 {hi['법정동']} {pct(hi['동일단지_1년'])}, "
                     f"{lo['법정동']} {pct(lo['동일단지_1년'])}로 동네마다 차이가 있습니다.")

    def tr(r):
        c1 = pct(r["동일단지_1년"]) if pd.notna(r["동일단지_1년"]) else "-"
        up = pct(r["상승비율"], 0, False) if pd.notna(r["상승비율"]) else "-"
        py = f"{r['중위평당가']:,.0f}만원" if pd.notna(r["중위평당가"]) else "-"
        return (f"<b>{e(r['법정동'])}</b>", f"{int(r['거래수_3개월']):,}건", f"<b>{eok(r['중위거래가'])}</b>", py,
                (f'<span class="{sign_cls(c1)}">{c1}</span>' if c1 != "-" else "-"), up)
    head = ["법정동", "거래", "중위 거래가", "3.3㎡당", "1년 변동", "오른 단지"]
    rows = [tr(r) for _, r in dg.iterrows()]
    rest = (f'<details class="as-table"><summary>나머지 {len(rows) - show}곳 보기</summary>'
            + table(head, rows[show:]) + "</details>") if len(rows) > show else ""
    w0 = ref - pd.DateOffset(months=2)
    return (f"<h2 id='dong'>{e(sgg_nm)} 동네별 시세</h2><p class='sub'>{w0:%Y.%m}~{ref:%Y.%m} 계약 기준, "
            "최근 3개월 거래가 3건 이상인 법정동을 중위 거래가 순서로 놓았습니다. 3.3㎡당은 전용면적 기준, "
            "1년 변동과 오른 단지는 1년 전과 비교할 수 있는 단지가 5곳 이상인 동만 표시합니다.</p>"
            + f"<p>{e(' '.join(lines))}</p>" + table(head, rows[:show]) + rest)


# ───────────────────────── 단지 페이지 ─────────────────────────
CX_MIN = 30  # 최근 1년 거래(해제·직거래 제외)가 이만큼 넘는 단지만 페이지를 만든다(거래가 적은 빈 페이지 방지, 2026-12-24 50→30)
# 단지 페이지를 처음 연 날. 이날 이후 한 번이라도 '최근 1년 거래 CX_MIN건 이상'이었던 단지는 페이지를 계속 둔다.
# 매일 그날 기준으로만 고르면 기준 밑으로 내려간 단지의 페이지가 사라져 검색엔진이 본 주소가 404가 된다.
# 기록 파일 없이 거래 자료만으로 다시 계산하므로 빌드가 바뀌어도 결과가 같다(수집 기간 36개월 안에서).
CX_SINCE = pd.Timestamp("2026-11-30")


CX_KEYS = set()  # 페이지가 만들어진 단지키 — 시군구 표의 단지명을 링크로 바꾸는 데 쓴다
CX_SEARCH = []  # (1년 거래 수, "단지명 (시군구 동)", "c/<단지키>.html") — 검색창 단지 찾기(cx.js)용


def cx_link(key, name, up="../"):
    return f'<a href="{up}c/{key}.html">{e(name)}</a>'


def cx_name(key, name, up="../"):
    return cx_link(key, name, up) if key in CX_KEYS else e(name)


def _mode_str(s):
    """빈 값을 뺀 최빈값 — 같은 단지의 지번이 거래마다 조금 다를 때 대표값."""
    s = s.dropna().astype(str).str.strip()
    s = s[(s != "") & (s != "nan")]
    return s.value_counts().idxmax() if len(s) else ""


def cx_peak_ok(dates, since, last, n_min=CX_MIN, days=365):
    """정렬된 계약일(datetime64) 배열로, since~last 사이 어느 날을 끝으로 잡든 그 앞 days일(끝날 포함) 거래가
    n_min건 이상이었던 적이 있는지. 창 안 거래 수는 거래가 있는 날이나 since에서만 최대가 되므로 그 날들만 본다."""
    if len(dates) < n_min:
        return False
    since, last = np.datetime64(since, "ns"), np.datetime64(last, "ns")
    ends = dates[(dates >= since) & (dates <= last)]
    if since <= last:
        ends = np.append(ends, since)
    if not len(ends):
        return False
    starts = ends - np.timedelta64(days, "D")
    cnt = np.searchsorted(dates, ends, side="right") - np.searchsorted(dates, starts, side="right")
    return bool(cnt.max() >= n_min)


def cx_keys(t_px, last):
    """단지 페이지를 둘 단지키: CX_SINCE 이후 한 번이라도 최근 1년 거래가 CX_MIN건 이상이었던 단지."""
    d = t_px.loc[t_px["계약일자"] > CX_SINCE - pd.Timedelta(days=365), ["단지키", "계약일자"]]
    cnt = d.groupby("단지키").size()
    d = d[d["단지키"].isin(cnt[cnt >= CX_MIN].index)].sort_values(["단지키", "계약일자"])
    return [k for k, g in d.groupby("단지키")["계약일자"]
            if cx_peak_ok(g.to_numpy(dtype="datetime64[ns]"), CX_SINCE, last)]


def cx_moved(site, keys, t_px):
    """페이지를 두던 단지가 최근 1년 거래가 하나도 없으면 빈 페이지 대신 시군구 페이지로 보내는 안내 파일을 둔다.
    noindex·사이트맵 제외라 검색엔진은 시군구 페이지로 옮겨 간 것으로 본다(404 방지)."""
    if not len(keys):
        return
    sgg = t_px[t_px["단지키"].isin(keys)].sort_values("계약일자").groupby("단지키").last()
    for k, r in sgg.iterrows():
        to = site.url(f"r/{r['시군구코드']}.html")
        f = site.out / f"c/{k}.html"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>{e(r['단지명'])} 실거래가 | 실거래가 리포트</title>
<meta name="robots" content="noindex"><link rel="canonical" href="{to}">
<meta http-equiv="refresh" content="0; url=../r/{r['시군구코드']}.html"></head>
<body><p>{e(r['단지명'])}{josa(r['단지명'], '은', '는')} 최근 1년 거래가 없어 <a href="../r/{r['시군구코드']}.html">{e(r['시군구'])} 시세 페이지</a>로 옮겼습니다.</p>
</body></html>""", encoding="utf-8")


def complex_pages(site, sido, short, t_all, t_px, pc, last, stamp):
    """거래가 많은 단지마다 면적별 시세·월별 추이·최근 거래를 담은 페이지(c/<단지키>.html).
    반환: {시군구코드: [(단지키, 단지명, 법정동, 1년 거래 수, 대표면적, 최근 대표면적 거래가)]} — 시군구 페이지의 링크용."""
    y1 = t_px[t_px["계약일자"] > last - pd.Timedelta(days=365)]
    keep = cx_keys(t_px, last)
    alive = set(y1["단지키"].unique())
    keys = pd.Index([k for k in keep if k in alive])
    cx_moved(site, [k for k in keep if k not in alive], t_px)
    if not len(keys):
        return {}
    y1 = y1[y1["단지키"].isin(keys)]
    CX_KEYS.update(keys)
    px_g = {k: g for k, g in t_px[t_px["단지키"].isin(keys)].groupby("단지키")}
    all_g = {k: g for k, g in t_all[t_all["단지키"].isin(keys)].groupby("단지키")}
    pc_g = {k: g for k, g in pc.assign(단지키=pc["평형키"].str.split("#").str[0]).groupby("단지키")}
    info = {}
    for k, g in y1.groupby("단지키"):
        g = g.sort_values("계약일자")
        main = int(g["면적타입"].value_counts().idxmax())
        lm = g[g["면적타입"] == main].iloc[-1]
        l0 = g.iloc[-1]
        info[k] = dict(nm=l0["단지명"], dong=l0["법정동"], sgg=l0["시군구코드"], sggnm=l0["시군구"], n=len(g),
                       main=main, last=lm["거래금액_억"], built=g["건축년도"].dropna().max(),
                       jibun=_mode_str(g["지번"]) if "지번" in g else "")
    by_sgg, by_dong = {}, {}
    CX_SEARCH.extend((v["n"], f"{v['nm']} ({v['sggnm']} {v['dong']})", f"c/{k}.html") for k, v in info.items())
    for k, v in info.items():
        by_sgg.setdefault(v["sgg"], []).append(k)
        by_dong.setdefault((v["sgg"], v["dong"]), []).append(k)
    q0 = last - pd.Timedelta(days=89)
    start = t_px["계약일자"].min()  # 수집 시작(연도별 시세에서 1월부터 다 모인 연도만 쓰려고)
    # 시군구·동네 안에서의 시세 수준: 최근 3개월 전용 3.3㎡당 중위가(단지·법정동·시군구)
    q = t_px[t_px["계약일자"] > q0]
    py_cx = q.groupby("단지키").agg(sgg=("시군구코드", "first"), med=("평당가", "median"), n=("평당가", "size"))
    py_dong = q.groupby(["시군구코드", "법정동"])["평당가"].agg(["median", "size"])
    py_sgg = q.groupby("시군구코드")["평당가"].agg(["median", "size"])
    py_rank = py_cx[py_cx["n"] >= CX_RANK_MIN]
    # 같은 시군구·같은 준공 연차(신축·구축) 단지의 3.3㎡당 중위가(시군구 페이지 '신축·구축 아파트 시세'와 같은 구분)
    qa = q.dropna(subset=["건축년도"])
    qa = qa.assign(band=(qa["계약일자"].dt.year - qa["건축년도"].astype(float)).clip(lower=0).map(age_band))
    py_age = qa.groupby(["시군구코드", "band"]).agg(median=("평당가", "median"), size=("평당가", "size"),
                                                   cx=("단지키", "nunique"))
    for k, v in info.items():
        g, ga = px_g[k], all_g[k]
        gy = g[g["계약일자"] > last - pd.Timedelta(days=365)]
        built = f"{int(v['built'])}년 준공" if pd.notna(v["built"]) else ""
        where = f"{short} {v['sggnm']} {v['dong']}"
        addr = f"{where} {v['jibun']}" if v["jibun"] else where  # 머리 표시·구조화 데이터 주소
        chg = pc_g[k].set_index("면적타입")["1년전대비"] if k in pc_g else pd.Series(dtype=float)
        # 면적별 시세
        rows, lines = [], []
        for a, ag in gy.groupby("면적타입"):
            ag = ag.sort_values("계약일자")
            lt = ag.iloc[-1]
            aq = ag[ag["계약일자"] > q0]
            hi = g[g["면적타입"] == a]["거래금액_억"].max()
            c1 = pct(chg.get(a)) if a in chg.index and pd.notna(chg.get(a)) else "-"
            rows.append((f"<b>{a}㎡</b>", f"{len(ag):,}건", f"<b>{eok(lt['거래금액_억'])}</b> "
                         f"<span class='muted'>{lt['계약일자']:%y.%m.%d}</span>",
                         eok(aq["거래금액_억"].median()) if len(aq) else "-",
                         f"{eok(ag['거래금액_억'].min())}~{eok(ag['거래금액_억'].max())}" if len(ag) > 1 else "-",
                         eok(hi), f'<span class="{sign_cls(c1)}">{c1}</span>' if c1 != "-" else "-"))
        ma = gy[gy["면적타입"] == v["main"]].sort_values("계약일자")
        mq = ma[ma["계약일자"] > q0]
        lines.append(f"{e(v['nm'])}{josa(v['nm'], '은', '는')} {e(where)}의 {e(built + ' ') if built else ''}아파트로, 최근 1년 "
                     f"<b>{len(gy):,}건</b>이 거래됐습니다(해제·직거래 제외).")
        s = (f"가장 많이 거래된 전용 {v['main']}㎡의 최근 거래는 <b>{eok(ma['거래금액_억'].iloc[-1])}</b>"
             f"({ma['계약일자'].iloc[-1]:%Y.%m.%d}, {int(ma['층'].iloc[-1]) if pd.notna(ma['층'].iloc[-1]) else '-'}층)")
        if len(mq) >= 3:
            s += f", 최근 3개월 중위 거래가는 {eok(mq['거래금액_억'].median())}({len(mq)}건)"
        lines.append(s + "입니다.")
        c1 = chg.get(v["main"]) if v["main"] in chg.index else np.nan
        if pd.notna(c1):
            lines.append(f"같은 면적 1년 전 같은 3개월과 비교하면 중위 거래가가 {pct(c1)} 변했습니다.")
        # 대표 면적 월별
        mg = g[(g["면적타입"] == v["main"]) & (g["계약월"] > last.to_period("M").to_timestamp() - pd.DateOffset(months=12))]
        mm = mg.groupby("계약월")["거래금액_억"].agg(["size", "median", "min", "max"]).sort_index(ascending=False)
        vmax = mm["size"].max() if len(mm) else 0
        mrows = [(f"{m:%Y.%m}", vol_bar(r["size"], vmax), f"<b>{eok(r['median'])}</b>", eok(r["min"]), eok(r["max"]))
                 for m, r in mm.iterrows()]
        # 최근 거래(해제 제외, 직거래 포함)
        rec = ga.sort_values(["계약일자", "거래금액"], ascending=False).head(20)
        rrows = [(f"{r.계약일자:%Y.%m.%d}", f"{r.전용면적:.2f}㎡", f"{int(r.층)}층" if pd.notna(r.층) else "-",
                  f"<b>{eok(r.거래금액_억)}</b>", e(str(r.거래유형 or "-"))) for r in rec.itertuples()]
        # 같은 동네·같은 시군구 다른 단지
        near = [x for x in sorted(by_dong[(v["sgg"], v["dong"])], key=lambda x: -info[x]["n"]) if x != k][:8]
        if len(near) < 6:
            near += [x for x in sorted(by_sgg[v["sgg"]], key=lambda x: -info[x]["n"]) if x != k and x not in near][:6 - len(near)]
        nrows = [(cx_link(x, info[x]["nm"]), e(info[x]["dong"]), f"{info[x]['n']:,}건",
                  f"{info[x]['main']}㎡ {eok(info[x]['last'])}") for x in near]
        pos = cx_position(k, v, py_cx, py_dong, py_sgg, py_rank, info, near, q0, last, py_age)
        flo = ST.floor_section(ma, v["main"], eok, table)  # 대표 면적 층대별 시세(거래 적으면 빈 문자열)
        peak = ST.peak_section(g, gy, v["main"], last, eok, table)  # 면적별 최고가와 최근 3개월 비교
        yrs = ST.year_section(g, v["main"], start, last, eok, table)  # 대표 면적 계약 연도별 시세
        body = [f'<section class="hero card"><span class="eyebrow">{e(addr)}</span><h1>{e(v["nm"])} 아파트 실거래가</h1>'
                f'<p class="why">{" ".join(lines)}</p>{NATIN}</section>', f'<p class="stamp">{stamp}</p>',
                subnav([("area", "면적별 시세"), ("peak", "최고가 비교") if peak else (None, None),
                        ("pos", "동네·시군구 비교") if pos else (None, None),
                        ("month", "월별 추이"), ("year", "연도별 시세") if yrs else (None, None),
                        ("floor", "층별 시세") if flo else (None, None),
                        ("deals", "최근 거래"),
                        ("near", "주변 단지") if nrows else (None, None)]), site.ad(),
                f"<h2 id='area'>면적별 시세</h2><p class='sub'>계약일 {last - pd.Timedelta(days=364):%Y.%m.%d}~"
                f"{last:%Y.%m.%d} 최근 1년 거래(해제·직거래 제외)를 전용면적(소수점 반올림)별로 묶었습니다. "
                "최고가는 2023년 12월 이후 수집 기간 안의 최고 거래가, 1년 변동은 최근 3개월과 1년 전 같은 3개월 "
                "중위 거래가 비교(두 시점 각 2건 이상일 때)입니다.</p>"
                + table(["전용", "1년 거래", "최근 거래", "3개월 중위", "1년 범위", "최고가", "1년 변동"], rows),
                peak, pos,
                f"<h2 id='month'>전용 {v['main']}㎡ 월별 거래</h2><p class='sub'>가장 많이 거래된 면적의 최근 12개월 "
                "계약월별 거래 수와 중위·최저·최고 거래가입니다(해제·직거래 제외). 최근 한 달은 신고기한(계약 후 30일) "
                "전이라 늘어날 수 있습니다.</p>" + table(["계약월", "거래", "중위", "최저", "최고"], mrows),
                yrs, flo,
                f"<h2 id='deals'>최근 거래 {len(rrows)}건</h2><p class='sub'>계약일이 늦은 순서입니다. 해제된 거래는 "
                "뺐고, 직거래는 거래유형에 표시했습니다.</p>" + table(["계약일", "전용", "층", "거래가", "거래유형"], rrows)]
        if nrows:
            body.append(f"<h2 id='near'>{e(v['dong'])} 주변 단지 실거래가</h2><p class='sub'>같은 동네(부족하면 같은 "
                        f"시군구)에서 최근 1년 거래가 많은 단지입니다. <a href='../r/{v['sgg']}.html'>{e(v['sggnm'])} "
                        "전체 시세 보기</a></p>" + table(["단지", "법정동", "1년 거래", "대표면적 최근 거래"], nrows))
        body.append(f'<p class="sig-note">국토교통부 실거래가 신고 자료를 그대로 집계한 참고 자료이며, 시세 예측이나 '
                    f'투자 권유가 아닙니다. <a href="../about.html">기준 안내</a></p>')
        body.append(site.coupang)
        desc = (f"{v['nm']}({where}) 아파트 실거래가. 최근 1년 {len(gy):,}건 거래, 전용 {v['main']}㎡ 최근 "
                f"{eok(ma['거래금액_억'].iloc[-1])}({ma['계약일자'].iloc[-1]:%Y.%m.%d})"
                + (f", 3개월 중위 {eok(mq['거래금액_억'].median())}" if len(mq) >= 3 else "")
                + ". 면적별 시세·" + ("최고가 비교·" if peak else "") + "월별 거래·" + ("연도별 시세·" if yrs else "")
                + ("층별 시세·" if flo else "") + "최근 거래 내역.")
        # 제목: '단지명 시세'로도 찾으므로 '시세'를 넣고, 중구·동구·남구처럼 여러 시도에 있는 시군구 이름과
        # 같은 단지명이 섞이지 않게 시도 이름을 앞에 붙인다(세종시처럼 시군구 이름이 시도로 시작하면 생략).
        tloc = f"{v['sggnm']} {v['dong']}" if str(v["sggnm"]).startswith(short) else f"{short} {v['sggnm']} {v['dong']}"
        site.write(f"c/{k}.html", f"{v['nm']} 실거래가·시세 ({tloc}) | 실거래가 리포트", desc,
                   "".join(body), [("전국", "index.html"), (short, f"r/{sido}.html"),
                                   (v["sggnm"], f"r/{v['sgg']}.html"), (v["nm"], None)],
                   place={"@type": "ApartmentComplex", "name": v["nm"], "description": desc,
                          "address": {"@type": "PostalAddress", "addressCountry": "KR", "addressRegion": short,
                                      "addressLocality": v["sggnm"],
                                      "streetAddress": f"{v['dong']} {v['jibun']}".strip()}})
    return {sg: [(x, info[x]["nm"], info[x]["dong"], info[x]["n"], info[x]["main"], info[x]["last"])
                 for x in sorted(ks, key=lambda x: -info[x]["n"])] for sg, ks in by_sgg.items()}


CX_RANK_MIN = 5  # 시군구 안 3.3㎡당 순위에 넣는 단지의 최근 3개월 최소 거래 수


def age_band(age):
    """준공 연차(계약 연도 − 건축년도) → 시군구 페이지 신축·구축 구분 이름(ST.AGE_BANDS)."""
    return next((lab for a, b, lab in ST.AGE_BANDS if a <= age <= b), None)


CX_AGE_MIN = 10  # 단지 페이지 '같은 연차 단지' 비교에 쓰는 시군구 안 같은 연차 최소 거래 수(단지 3곳 이상과 함께)


def cx_position(k, v, py_cx, py_dong, py_sgg, py_rank, info, near, q0, last, py_age=None):
    """단지 페이지: 최근 3개월 전용 3.3㎡당 중위가를 같은 법정동·시군구와 견주고, 시세가 비슷한 같은 시군구 단지를 잇는다.
    최근 3개월 거래가 3건 미만이면 그리지 않는다."""
    if k not in py_cx.index or py_cx.at[k, "n"] < 3:
        return ""
    me, n = py_cx.at[k, "med"], int(py_cx.at[k, "n"])
    sg, dn, sgnm = v["sgg"], v["dong"], v["sggnm"]
    won3 = lambda x: f"{x:,.0f}만원"  # noqa: E731
    rows = [(f"<b>{e(v['nm'])}</b>", f"{n:,}건", f"<b>{won3(me)}</b>", "")]
    cmp = []
    if (sg, dn) in py_dong.index and py_dong.at[(sg, dn), "size"] >= 3:
        d = py_dong.loc[(sg, dn)]
        r = me / d["median"] * 100 - 100
        rows.append((f"{e(dn)} 전체", f"{int(d['size']):,}건", won3(d["median"]), f'<span class="{sign_cls(pct(r))}">{pct(r)}</span>'))
        cmp.append(f"{dn} 전체({won3(d['median'])})보다 {pct(abs(r), 0, False)} {'높고' if r >= 0 else '낮고'}")
    if sg in py_sgg.index:
        d = py_sgg.loc[sg]
        r = me / d["median"] * 100 - 100
        rows.append((f"{e(sgnm)} 전체", f"{int(d['size']):,}건", won3(d["median"]), f'<span class="{sign_cls(pct(r))}">{pct(r)}</span>'))
        cmp.append(f"{sgnm} 전체({won3(d['median'])})보다 {pct(abs(r), 0, False)} {'높습니다' if r >= 0 else '낮습니다'}")
    if not cmp:
        return ""
    if len(cmp) == 2:
        txt = f"{v['nm']}의 최근 3개월 전용 3.3㎡당 중위 거래가는 {won3(me)}으로, {cmp[0]}, {cmp[1]}."
    else:
        txt = f"{v['nm']}의 최근 3개월 전용 3.3㎡당 중위 거래가는 {won3(me)}으로, {cmp[0]}."
    # 같은 시군구 안 같은 준공 연차 단지와 비교(연차는 마지막 계약일 연도 기준)
    if py_age is not None and pd.notna(v.get("built")):
        lab = age_band(max(last.year - float(v["built"]), 0))
        if lab and (sg, lab) in py_age.index:
            d = py_age.loc[(sg, lab)]
            if d["size"] >= CX_AGE_MIN and d["cx"] >= 3:
                r = me / d["median"] * 100 - 100
                name = f"{sgnm} {lab if lab.startswith('준공') else '준공 ' + lab} 단지"
                rows.append((f"<a href='../r/{sg}.html#age'>{e(name)}</a>", f"{int(d['size']):,}건",
                             won3(d["median"]), f'<span class="{sign_cls(pct(r))}">{pct(r)}</span>'))
                txt += (f" {int(v['built'])}년 준공이라 {name}({int(d['cx'])}곳, {won3(d['median'])})와 견주면 "
                        f"{pct(abs(r), 0, False)} {'높습니다' if r >= 0 else '낮습니다'}.")
    peers = py_rank[py_rank["sgg"] == sg]
    if n >= CX_RANK_MIN and len(peers) >= 5:
        rk = int((peers["med"] > me).sum()) + 1
        txt += f" {sgnm}에서 최근 3개월 거래가 {CX_RANK_MIN}건 이상인 단지 {len(peers)}곳 가운데 {rk}위입니다."
    out = (f"<h2 id='pos'>{e(dn)}·{e(sgnm)}{josa(sgnm, '과', '와')} 비교</h2><p class='sub'>계약일 {q0:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래"
           "(해제·직거래 제외)의 전용 3.3㎡당 중위 거래가입니다. 같은 연차 단지는 준공 연차(계약 연도 − 건축년도)가 "
           "같은 구간인 같은 시군구 거래입니다. 면적·층·입지가 다른 거래가 섞인 단순 비교이므로 참고용으로만 보세요.</p>" + f"<p>{e(txt)}</p>"
           + table(["구분", "3개월 거래", "3.3㎡당 중위", "차이"], rows))
    # 시세가 비슷한 같은 시군구 단지(단지 페이지가 있는 곳, 주변 단지 표와 겹치지 않게)
    cand = py_cx[(py_cx["sgg"] == sg) & (py_cx["n"] >= 3) & py_cx.index.isin(list(info))]
    cand = cand.drop(index=[x for x in [k, *near] if x in cand.index])
    if len(cand) >= 3:
        cand = cand.assign(gap=(cand["med"] / me - 1).abs()).sort_values("gap").head(6)
        srows = [(cx_link(x, info[x]["nm"]), e(info[x]["dong"]), won3(r.med),
                  f"{info[x]['main']}㎡ {eok(info[x]['last'])}") for x, r in cand.iterrows()]
        out += (f"<h3>3.3㎡당 시세가 비슷한 {e(sgnm)} 단지</h3>"
                + table(["단지", "법정동", "3.3㎡당 중위", "대표면적 최근 거래"], srows))
    return out


def cx_section(sgg_nm, items):
    """시군구 페이지: 단지 페이지가 있는(최근 1년 거래가 많은) 단지 목록."""
    if not items:
        return ""
    rows = [(cx_link(k, nm), e(dong), f"{n:,}건", f"{a}㎡ {eok(px)}") for k, nm, dong, n, a, px in items]
    show = 15
    rest = (f'<details class="as-table"><summary>나머지 {len(rows) - show}곳 보기</summary>'
            + table(["단지", "법정동", "1년 거래", "대표면적 최근 거래"], rows[show:]) + "</details>") if len(rows) > show else ""
    return (f"<h2 id='cx'>{e(sgg_nm)} 단지별 실거래가</h2><p class='sub'>최근 1년 거래가 많은 단지 "
            f"{len(rows)}곳입니다(1년 거래 {CX_MIN}건 이상이었던 단지). 누르면 면적별 시세·월별 거래·최근 거래 내역을 볼 수 있습니다.</p>"
            + table(["단지", "법정동", "1년 거래", "대표면적 최근 거래"], rows[:show]) + rest)


def sgg_highs_section(h3, sgg_nm, sido_short, sido_sh, last, min_n=30, min_k=3, show=10):
    """시군구 페이지: 최근 3개월 신고가 거래 건수·비중(시도와 비교)과 금액이 큰 신고가 거래.
    h3 = mark_new_highs 결과 중 최근 3개월(해제·직거래 제외) 그 시군구 거래."""
    n, h = len(h3), h3[h3["신고가"]]
    k = len(h)
    if n < min_n or k < min_k:
        return ""
    sh = k / n * 100
    start = last - pd.Timedelta(days=89)
    cmp = ""
    if pd.notna(sido_sh):
        gap = sh - sido_sh
        cmp = (f" {e(sido_short)} 전체 비중 {sido_sh:.1f}%보다 {abs(gap):.1f}%p "
               f"{'높습니다' if gap > 0 else '낮습니다'}." if abs(gap) >= 0.1 else f" {e(sido_short)} 전체 비중과 비슷합니다.")
    by_cx = h.groupby("단지키").agg(단지명=("단지명", "first"), k=("신고가", "size")).sort_values("k", ascending=False)
    most = ""
    if len(by_cx) and by_cx.iloc[0].k >= 2:
        most = f" 신고가가 가장 많이 나온 단지는 {cx_name(by_cx.index[0], by_cx.iloc[0].단지명)}({int(by_cx.iloc[0].k)}건)입니다."
    big = h.sort_values(["거래금액", "계약일자"], ascending=[False, True]).head(show)
    rows = [(i + 1, cx_name(r.단지키, r.단지명), f"{r.전용면적:.0f}㎡", f"{int(r.층)}층" if pd.notna(r.층) else "-",
             f"<b>{eok(r.거래금액 / 1e4)}</b>", eok(r.직전최고가 / 1e4), f"+{eok((r.거래금액 - r.직전최고가) / 1e4)}",
             f"{r.계약일자:%m.%d}", e(r.법정동)) for i, r in enumerate(big.itertuples())]
    return (f"<h2 id='high'>{e(sgg_nm)} 최근 3개월 신고가 거래</h2><p class='sub'>계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} "
            f"거래 {n:,}건 중 <b>{k:,}건({sh:.1f}%)</b>이 같은 단지·같은 면적의 이전 최고가를 넘었습니다.{cmp}{most} "
            f"아래는 금액이 큰 순서 {len(big)}건입니다. <a href=\"../highs.html\">전국 신고가 보기</a></p>"
            + table(["순위", "단지", "전용", "층", "거래가", "직전 최고", "차이", "계약일", "법정동"], rows, "rank")
            + "<p class='sub'>신고가는 2023년 12월 이후 수집된 거래 안에서 판단하며(이전 날짜 거래 2건 이상일 때), "
            "'역대 최고가'와 다를 수 있습니다.</p>")


def sido_highs_section(h3, subs, short, last, has_high, min_n=30, min_k=3, min_sgg=10, show=10):
    """시도 페이지: 최근 3개월 시군구별 신고가 건수·비중과 시도 안 금액이 큰 신고가 거래.
    h3 = 그 시도의 mark_new_highs 결과 중 최근 3개월(해제·직거래 제외). has_high = #high 섹션이 있는 시군구 코드."""
    n, h = len(h3), h3[h3["신고가"]]
    k = len(h)
    if n < min_n or k < min_k:
        return ""
    sh = k / n * 100
    start = last - pd.Timedelta(days=89)
    nm = subs.set_index("sggcd")["sggnm"]
    g = h3.groupby("시군구코드").agg(n=("신고가", "size"), k=("신고가", "sum"))
    g = g[g.index.isin(nm.index)]
    g["sh"] = g["k"] / g["n"] * 100
    g = g.sort_values(["k", "sh"], ascending=False)
    top_px = h.sort_values(["거래금액", "계약일자"], ascending=[False, True]).drop_duplicates("시군구코드").set_index("시군구코드")

    def sgg(c):
        href = f"{c}.html#high" if c in has_high else f"{c}.html"
        return f'<a href="{href}">{e(nm[c])}</a>'
    rows = []
    for c, r in g.iterrows():
        t = top_px.loc[c] if c in top_px.index else None
        rows.append((sgg(c), f"{int(r.n):,}건", f"<b>{int(r.k):,}건</b>",
                     f"{r.sh:.1f}%" if r.n >= min_sgg else "-",
                     cx_name(t.단지키, t.단지명) if t is not None else "-",
                     eok(t.거래금액 / 1e4) if t is not None else "-"))
    lead = (f"계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} {e(short)} 거래 {n:,}건 중 <b>{k:,}건({sh:.1f}%)</b>이 "
            "같은 단지·같은 면적의 이전 최고가를 넘었습니다.")
    gg = g[g["n"] >= min_n]
    if len(g) >= 2 and g.iloc[0].k > 0:
        c0 = g.index[0]
        lead += f" 신고가가 가장 많이 나온 시군구는 {e(nm[c0])}({int(g.iloc[0].k):,}건)"
        if len(gg) >= 2:
            hi, lo = gg.sort_values("sh").iloc[-1], gg.sort_values("sh").iloc[0]
            lead += (f"이고, 거래 {min_n}건 이상인 곳 중 비중이 가장 높은 곳은 {e(nm[hi.name])}({hi.sh:.1f}%), "
                     f"가장 낮은 곳은 {e(nm[lo.name])}({lo.sh:.1f}%)입니다.")
        else:
            lead += "입니다."
    big = h.sort_values(["거래금액", "계약일자"], ascending=[False, True]).head(show)
    brows = [(i + 1, cx_name(r.단지키, r.단지명), e(nm.get(r.시군구코드, "")), f"{r.전용면적:.0f}㎡",
              f"<b>{eok(r.거래금액 / 1e4)}</b>", eok(r.직전최고가 / 1e4), f"+{eok((r.거래금액 - r.직전최고가) / 1e4)}",
              f"{r.계약일자:%m.%d}") for i, r in enumerate(big.itertuples())]
    head = ["시군구", "거래", "신고가", "비중", "가장 비싼 신고가 단지", "거래가"]
    tbl = table(head, rows[:12])
    if len(rows) > 12:
        tbl += f"<details><summary>나머지 {len(rows) - 12}곳 보기</summary>" + table(head, rows[12:]) + "</details>"
    return (f"<h2 id='high'>{e(short)} 최근 3개월 신고가 거래</h2><p class='sub'>{lead} 시군구 이름을 누르면 그 지역 "
            f'신고가 거래를 볼 수 있습니다. <a href="../highs.html">전국 신고가 보기</a></p>' + tbl
            + f"<h3>{e(short)}에서 금액이 큰 신고가 거래 {len(big)}건</h3>"
            + table(["순위", "단지", "시군구", "전용", "거래가", "직전 최고", "차이", "계약일"], brows, "rank")
            + f"<p class='sub'>해제·직거래 제외. 비중은 거래 {min_sgg}건 이상인 시군구만 표시합니다. 신고가는 2023년 12월 이후 "
            "수집된 거래 안에서 판단하며(이전 날짜 거래 2건 이상일 때), '역대 최고가'와 다를 수 있습니다.</p>")


def load_unsold():
    """KOSIS 시·군·구별 미분양(data 브랜치 ext_unsold.parquet) → (코드×월 표, 시 전체 값인 구 코드 집합)."""
    f = OUT_DIR / "ext_unsold.parquet"
    if not f.exists():
        return None
    u = pd.read_parquet(f)
    u["월"] = pd.to_datetime(u["월"])
    P = u.pivot_table(index="코드", columns="월", values="미분양", aggfunc="max").sort_index(axis=1)
    return P, set(u.loc[u["시단위"], "코드"])


def sgg_unsold_section(code, sgg_nm, sido, sido_short, UN, sname):
    """시군구 페이지: 그 지역 최신 미분양·전월/1년 전 대비·시도 안 순위·월별 그래프.
    구가 있는 시의 구는 시 전체 값만 공개되므로 그렇게 밝힌다."""
    if UN is None:
        return ""
    P, city = UN
    if code not in P.index:
        return ""
    s = P.loc[code].dropna()
    if len(s) < 13:
        return ""
    m, v = s.index[-1], s.iloc[-1]
    pv, yv = s.get(m - pd.DateOffset(months=1)), s.get(m - pd.DateOffset(months=12))
    is_city = code in city
    cm = re.match(r"^(\S+?시)", sname.get(code, "")) if is_city else None
    label = f"{cm.group(1)} 전체" if cm else sgg_nm
    note = (f" {e(sgg_nm)}의 구별 미분양은 따로 공개되지 않아 {e(cm.group(1))} 전체 값입니다." if cm else "")
    if s.max() == 0:
        return (f"<h2 id='unsold'>{e(sgg_nm)} 미분양 주택</h2><p class='sub'>국토교통부 집계로 {s.index[0]:%Y년 %-m월}부터 "
                f"{m:%Y년 %-m월}까지 {e(label)} 미분양 주택은 매달 <b>0호</b>였습니다.{note} "
                '<a href="../unsold.html">전국 미분양 현황</a></p>')

    def dl(a, b):
        if b is None or pd.isna(b):
            return ""
        d = a - b
        return "변동이 없었습니다" if d == 0 else f"{abs(d):,.0f}호 {'늘었습니다' if d > 0 else '줄었습니다'}"
    lead = f"국토교통부 집계 {m:%Y년 %-m월} 말 {e(label)} 미분양 주택은 <b>{v:,.0f}호</b>"
    w1 = dl(v, pv)
    lead += (f"로 전월보다 {w1}" if w1 else "입니다") + "."
    if yv is not None and pd.notna(yv):
        lead += (f" 1년 전({yv:,.0f}호)보다 {abs(v - yv):,.0f}호 {'많습니다' if v > yv else '적습니다'}."
                 if v != yv else " 1년 전과 같습니다.")
    # 시도 안 순위(구가 있는 시는 시 하나로)
    cur = P[m] if m in P.columns else pd.Series(dtype=float)
    kids = [c for c in P.index if len(c) == 5 and c[:2] == sido and pd.notna(cur.get(c))]
    units = {}
    for c in kids:
        units[c[:4] if c in city else c] = cur[c]
    tot = cur.get(sido)
    if v > 0 and len(units) >= 3:
        rk = 1 + sum(1 for x in units.values() if x > v)
        lead += f" {e(sido_short)} 시군구 {len(units)}곳(구가 있는 시는 하나로) 중 {rk}번째로 많고"
        if tot and pd.notna(tot) and tot > 0:
            sh = v / tot * 100
            lead += f", {e(sido_short)} 전체 {tot:,.0f}호의 " + (f"{sh:.0f}%입니다." if sh >= 1 else "1% 미만입니다.")
        else:
            lead += "습니다."
    pk_m, pk_v = s.idxmax(), s.max()
    if pk_m != m:
        lead += f" {s.index[0]:%Y년 %-m월} 이후 가장 많았던 달은 {pk_m:%Y년 %-m월}({pk_v:,.0f}호)입니다."
    else:
        lead += f" {s.index[0]:%Y년 %-m월} 이후 가장 많은 수준입니다."
    md_ = pd.DataFrame({"v": s.values, "상태": ""}, index=s.index)
    chart = month_chart(f"{label} 미분양 주택 (호, {s.index[0]:%Y.%m}~{m:%Y.%m})", md_, "v", "bar", lambda x: f"{x:,.0f}호")
    return (f"<h2 id='unsold'>{e(sgg_nm)} 미분양 주택</h2><p class='sub'>{lead}{note} "
            '<a href="../unsold.html">전국 미분양 현황</a></p>' + (f'<div class="charts">{chart}</div>' if chart else "")
            + "<p class='sub'>출처: 국토교통부 「시·군·구별 미분양현황」(KOSIS). 매달 말 기준인 분양 주택 통계라 "
            "위 실거래가(매매 신고)와 집계 대상이 다릅니다.</p>")


def load_migration():
    """KOSIS 시·군·구별 인구이동(data 브랜치 ext_migration.parquet) → (전입·전출·순이동 코드×월 표, 시 전체 값인 구 코드 집합)."""
    f = OUT_DIR / "ext_migration.parquet"
    if not f.exists():
        return None
    g = pd.read_parquet(f)
    g["월"] = pd.to_datetime(g["월"])
    P = {c: g.pivot_table(index="코드", columns="월", values=c, aggfunc="max").sort_index(axis=1)
         for c in ("전입", "전출", "순이동")}
    return P, set(g.loc[g["시단위"], "코드"])


def sgg_migration_section(code, sgg_nm, sido, sido_short, MG, sname):
    """시군구 페이지: 최근 12개월 전입·전출·순이동, 전년 같은 기간 대비, 시도 안 순위, 월별 순이동 그래프.
    구가 있는 시의 구는 시 전체 값만 있으므로 그렇게 밝힌다."""
    if MG is None:
        return ""
    P, city = MG
    if code not in P["순이동"].index:
        return ""
    net = P["순이동"].loc[code].dropna()
    if len(net) < 24:
        return ""
    m = net.index[-1]
    w = net.index[net.index > m - pd.DateOffset(months=12)]
    pw = net.index[(net.index <= m - pd.DateOffset(months=12)) & (net.index > m - pd.DateOffset(months=24))]
    if len(w) < 12:
        return ""
    ins, outs = P["전입"].loc[code, w].sum(), P["전출"].loc[code, w].sum()
    nv = net[w].sum()
    is_city = code in city
    cm = re.match(r"^(\S+?시)", sname.get(code, "")) if is_city else None
    label = f"{cm.group(1)} 전체" if cm else sgg_nm
    note = (f" {e(sgg_nm)}의 구별 값이 따로 없어 {e(cm.group(1))} 전체 값입니다." if cm else "")
    span = f"{w[0]:%Y.%m}~{m:%Y.%m}"

    def nw(x):
        return (f"<b>{x:,.0f}명 순유입</b>(전입이 더 많음)" if x > 0 else f"<b>{-x:,.0f}명 순유출</b>(전출이 더 많음)"
                if x < 0 else "<b>순이동 0명</b>")
    lead = (f"국가데이터처 국내인구이동통계로 최근 12개월({span}) {e(label)}에는 {ins:,.0f}명이 전입하고 "
            f"{outs:,.0f}명이 전출해 {nw(nv)}입니다.")
    if len(pw) == 12:
        pv = net[pw].sum()
        if pv == nv:
            lead += " 그 전 12개월과 같습니다."
        else:
            lead += (f" 그 전 12개월({pw[0]:%Y.%m}~{pw[-1]:%Y.%m})은 "
                     + (f"{pv:,.0f}명 순유입" if pv > 0 else f"{-pv:,.0f}명 순유출" if pv < 0 else "순이동 0명")
                     + "이었습니다.")
    # 시도 안 순위(구가 있는 시는 시 하나로)
    cur = P["순이동"][w].sum(axis=1, min_count=12)
    units = {}
    for c in cur.index:
        if len(c) == 5 and c[:2] == sido and pd.notna(cur[c]):
            units[c[:4] if c in city else c] = cur[c]
    if len(units) >= 3:
        rk = 1 + sum(1 for x in units.values() if x > nv)
        lead += (f" 같은 기간 {e(sido_short)} 시군구 {len(units)}곳(구가 있는 시는 하나로) 가운데 순이동(전입−전출) "
                 f"기준 {rk}위입니다.")
    pos = int((net[w] > 0).sum())
    lead += f" 12개월 중 순유입인 달은 {pos}개월입니다."
    md_ = pd.DataFrame({"v": net.values, "상태": ""}, index=net.index)
    chart = month_chart(f"{label} 월별 인구 순이동 (명, {net.index[0]:%Y.%m}~{m:%Y.%m})", md_, "v", "bar",
                        lambda x: f"{x:+,.0f}명", "0 위는 순유입, 아래는 순유출")
    return (f"<h2 id='move'>{e(sgg_nm)} 인구 이동(전입·전출)</h2><p class='sub'>{lead}{note}</p>"
            + (f'<div class="charts">{chart}</div>' if chart else "")
            + "<p class='sub'>출처: 국가데이터처 「국내인구이동통계」(KOSIS). 순이동은 전입에서 전출을 뺀 값이며, "
            "주민등록 전입 신고 기준이라 아파트 거래와 직접 대응하지는 않습니다.</p>")


def sido_people_section(sido, short, subs, MG, UN, show=12):
    """시도 페이지: 시군구별 최근 12개월 인구 순이동(전입·전출)과 최신 미분양을 한 표로.
    구가 있는 시는 구별 값이 없어 시 하나로 묶고, 구 페이지로 링크한다."""
    if MG is None:
        return ""
    P, city = MG
    net = P["순이동"]
    m = net.columns[-1]
    w = net.columns[net.columns > m - pd.DateOffset(months=12)]
    pw = net.columns[(net.columns <= m - pd.DateOffset(months=12)) & (net.columns > m - pd.DateOffset(months=24))]
    if len(w) < 12:
        return ""
    UP, ucity, mu = (None, set(), None) if UN is None else (UN[0], UN[1], UN[0].columns[-1])
    units = {}  # 단위키 → (표시 이름, [(코드, 구 이름)], 대표 코드)
    for r in subs.itertuples():
        c = r.sggcd
        if c not in net.index:
            continue
        cm = re.match(r"^(\S+?시)\s+(\S+)$", r.sggnm) if c in city else None
        if cm:
            k = c[:4]
            u = units.setdefault(k, (cm.group(1), [], c))
            u[1].append((c, cm.group(2)))
        else:
            units[c] = (r.sggnm, [], c)
    rows = []
    for k, (nm, gus, c) in units.items():
        nv = net.loc[c, w].sum(min_count=12)
        if pd.isna(nv):
            continue
        ins, outs = P["전입"].loc[c, w].sum(), P["전출"].loc[c, w].sum()
        pv = net.loc[c, pw].sum(min_count=12) if len(pw) == 12 else np.nan
        uv = uy = np.nan
        if UP is not None:
            uc = c if c in UP.index else None
            if uc:
                uv = UP.loc[uc, mu]
                uy = UP.loc[uc].get(mu - pd.DateOffset(months=12), np.nan)
        rows.append(dict(nm=nm, gus=gus, c=c, nv=nv, ins=ins, outs=outs, pv=pv, uv=uv, uy=uy))
    if len(rows) < 3:
        return ""
    rows.sort(key=lambda x: -x["nv"])
    span = f"{w[0]:%Y.%m}~{m:%Y.%m}"

    def sg(x):
        return "-" if pd.isna(x) else f"{x:+,.0f}".replace("-", "−")

    def name(x):
        if not x["gus"]:
            return f'<a href="{x["c"]}.html#move">{e(x["nm"])}</a>'
        return (f'{e(x["nm"])}<br><small>' + "·".join(f'<a href="{c}.html#move">{e(g)}</a>' for c, g in x["gus"])
                + "</small>")

    def ucell(x):
        if pd.isna(x["uv"]):
            return "-", "-"
        d = "-" if pd.isna(x["uy"]) else ("0" if x["uv"] == x["uy"] else sg(x["uv"] - x["uy"]))
        return f"{x['uv']:,.0f}호", d
    trs = []
    for x in rows:
        u1, u2 = ucell(x)
        nvs, pvs = sg(x["nv"]), sg(x["pv"])
        trs.append((name(x), f'<b class="{sign_cls(nvs)}">{nvs}명</b>', f"{x['ins']:,.0f}", f"{x['outs']:,.0f}",
                    f'<span class="{sign_cls(pvs)}">{pvs}</span>', u1,
                    f'<span class="{sign_cls(u2)}">{u2}</span>' if u2 not in ("-", "0") else u2))
    pos = [x for x in rows if x["nv"] > 0]
    lead = (f"국가데이터처 국내인구이동통계로 최근 12개월({span}) {e(short)} 시군구 {len(rows)}곳(구가 있는 시는 하나로) 중 "
            f"전입이 전출보다 많은 순유입 지역은 <b>{len(pos)}곳</b>입니다.")
    hi, lo = rows[0], rows[-1]
    if hi["nv"] > 0:
        lead += f" 순유입이 가장 많은 곳은 {e(hi['nm'])}({hi['nv']:+,.0f}명)"
        lead += (f", 순유출이 가장 많은 곳은 {e(lo['nm'])}({lo['nv']:,.0f}명)입니다.".replace("(-", "(−")
                 if lo["nv"] < 0 else "입니다.")
    elif lo["nv"] < 0:
        lead += f" 순유출이 가장 많은 곳은 {e(lo['nm'])}({-lo['nv']:,.0f}명)입니다."
    if sido in net.index and pd.notna(tot := net.loc[sido, w].sum(min_count=12)):
        lead += (f" {e(short)} 전체로는 다른 시도와 오간 인구 기준 " + (f"{tot:,.0f}명 순유입" if tot > 0 else
                 f"{-tot:,.0f}명 순유출" if tot < 0 else "순이동 0명") + "입니다.")
    uu = [x for x in rows if pd.notna(x["uv"])]
    if uu and mu is not None:
        ut = sum(x["uv"] for x in uu)
        top = max(uu, key=lambda x: x["uv"])
        if ut > 0:
            sh = top["uv"] / ut * 100
            lead += (f" 미분양 주택은 {mu:%Y년 %-m월} 말 {e(top['nm'])}{josa(top['nm'], '이', '가')} {top['uv']:,.0f}호로 가장 많아 표에 있는 "
                     f"{e(short)} 시군구 합계 {ut:,.0f}호의 {sh:.0f}%입니다.")
        else:
            lead += f" {mu:%Y년 %-m월} 말 미분양 주택은 모든 시군구가 0호입니다."
    head = ["시군구", "순이동(12개월)", "전입", "전출", "그 전 12개월", f"미분양({mu:%y.%m})" if mu is not None else "미분양",
            "1년 전 대비"]
    tbl = table(head, trs[:show])
    if len(trs) > show:
        tbl += (f"<details><summary>나머지 {len(trs) - show}곳 보기</summary>" + table(head, trs[show:]) + "</details>")
    return (f"<h2 id='people'>{e(short)} 시군구별 인구 이동·미분양</h2><p class='sub'>{lead} 시군구 이름을 누르면 월별 그래프를 "
            f'볼 수 있습니다. <a href="../unsold.html">전국 미분양 현황</a></p>' + tbl
            + "<p class='sub'>출처: 국가데이터처 「국내인구이동통계」, 국토교통부 「시·군·구별 미분양현황」(KOSIS). 순이동은 전입에서 "
            "전출을 뺀 값이고, 구가 있는 시는 구별 값이 공개되지 않아 시 전체 값입니다. "
            "주민등록·분양 통계라 아파트 실거래와 직접 대응하지는 않습니다.</p>")


def load_completion():
    """KOSIS 시도별 아파트 준공 실적(data 브랜치 ext_completion.parquet) → 코드×월 표('00'은 전국)."""
    f = OUT_DIR / "ext_completion.parquet"
    if not f.exists():
        return None
    c = pd.read_parquet(f)
    c["월"] = pd.to_datetime(c["월"])
    return c.pivot_table(index="코드", columns="월", values="아파트준공", aggfunc="max").sort_index(axis=1)


def sido_completion_section(sido, short, CP):
    """시도 페이지: 최근 12개월 아파트 준공 호수, 그 전 12개월 대비, 전국 비중·시도 순위, 월별 그래프."""
    if CP is None or sido not in CP.index or "00" not in CP.index:
        return ""
    s = CP.loc[sido]
    m = CP.columns[-1]
    w = CP.columns[CP.columns > m - pd.DateOffset(months=12)]
    pw = CP.columns[(CP.columns <= m - pd.DateOffset(months=12)) & (CP.columns > m - pd.DateOffset(months=24))]
    if len(w) < 12 or s[w].notna().sum() < 12:
        return ""
    v = s[w].sum()
    span = f"{w[0]:%Y.%m}~{m:%Y.%m}"
    lead = f"국토교통부 주택건설 준공 실적으로 최근 12개월({span}) {e(short)}에서 준공된 아파트는 <b>{v:,.0f}호</b>입니다."
    if len(pw) == 12 and s[pw].notna().sum() == 12:
        pv = s[pw].sum()
        if pv == v:
            lead += " 그 전 12개월과 같습니다."
        elif pv > 0:
            lead += (f" 그 전 12개월({pw[0]:%Y.%m}~{pw[-1]:%Y.%m}) {pv:,.0f}호보다 {abs(v - pv):,.0f}호"
                     f"({abs(v / pv - 1) * 100:.0f}%) {'많습니다' if v > pv else '적습니다'}.")
        else:
            lead += f" 그 전 12개월({pw[0]:%Y.%m}~{pw[-1]:%Y.%m})은 0호였습니다."
    nat = CP.loc["00", w].sum()
    tot12 = CP.loc[[c for c in CP.index if c != "00"], w].sum(axis=1, min_count=12).dropna()
    if v > 0 and nat > 0:
        sh = v / nat * 100
        rk = 1 + int((tot12 > v).sum())
        lead += (f" 같은 기간 전국 {nat:,.0f}호의 " + (f"{sh:.1f}%" if sh >= 0.1 else "0.1% 미만")
                 + f"로, {len(tot12)}개 시도 중 {rk}번째로 많습니다.")
    if v > 0:
        zero = int((s[w] == 0).sum())
        pk = s[w].idxmax()
        lead += (f" 가장 많았던 달은 {pk:%Y년 %-m월}({s[pk]:,.0f}호)이고, "
                 + (f"준공이 없었던 달은 {zero}개월입니다." if zero else "12개월 모두 준공이 있었습니다."))
    ss = s.dropna()
    md_ = pd.DataFrame({"v": ss.values, "상태": ""}, index=ss.index)
    chart = month_chart(f"{short} 월별 아파트 준공 (호, {ss.index[0]:%Y.%m}~{m:%Y.%m})", md_, "v", "bar",
                        lambda x: f"{x:,.0f}호") if ss.max() > 0 else ""
    return (f"<h2 id='supply'>{e(short)} 아파트 준공 실적</h2><p class='sub'>{lead} "
            '<a href="../unsold.html">전국 미분양 현황</a></p>' + (f'<div class="charts">{chart}</div>' if chart else "")
            + "<p class='sub'>출처: 국토교통부 「주택건설실적통계(준공)」(KOSIS). 사용승인(준공) 기준 호수로, 실제 입주 시기와는 "
            "다를 수 있고 공공·민간 분양과 임대가 모두 포함됩니다.</p>")


def top10(g):
    return g.sort_values(["거래금액", "계약일자"], ascending=[False, False]).drop_duplicates("단지키").head(10)


def rank_table(top):
    rows = [(i + 1, cx_name(r.단지키, r.단지명), f'<b>{eok(r.거래금액_억)}</b>', f"{r.전용면적:.0f}㎡",
             f"{int(r.층)}층" if pd.notna(r.층) else "-", f"{r.계약일자:%m.%d}", e(r.법정동))
            for i, r in enumerate(top.itertuples())]
    return table(["순위", "단지", "거래가", "전용", "층", "계약일", "법정동"], rows, "rank")


def riser_table(sub, n=None, fall=False):
    sub = sub.sort_values("1년전대비", ascending=fall)
    if n:
        sub = sub.head(n)
    cls = "down" if fall else "up"
    rows = [(cx_name(r["평형키"].split("#")[0], r["단지명"]) + f" {r['면적타입']}㎡", f'<b class="{cls}">{r["1년전대비"]:+.1f}%</b>', eok(r["최근"]),
             eok(r["1년전"]), e(f"{r['시군구']} {r['법정동']}"),
             int(r["건축년도"]) if pd.notna(r["건축년도"]) else "-") for _, r in sub.iterrows()]
    return table(["단지", "변동", "최근", "1년 전", "지역", "준공"], rows)


def band_section(pc, label, sgg_level):
    if pc.empty:
        return ""
    cnt = pc["구간"].value_counts()
    n10, n20, n30 = (int(cnt.get(k, 0)) for k in ["10~20%", "20~30%", "30% 이상"])
    out = [f'<h2 id="rise">1년 전보다 많이 오른 아파트</h2><p class="sub">{e(label)}에서 1년 전과 비교할 수 있는 '
           f'{len(pc):,}곳(같은 단지·같은 면적, 두 시점 각 2건 이상)의 최근 3개월과 1년 전 같은 3개월 '
           "중위 거래가를 비교했습니다.</p>"
           f'<div class="bands"><a href="#b30"><small>30% 이상</small><b>{n30}곳</b></a>'
           f'<a href="#b20"><small>20~30%</small><b>{n20}곳</b></a><a href="#b10"><small>10~20%</small><b>{n10}곳</b></a></div>']
    if not sgg_level and pc["시군구"].nunique() > 1:
        ct = pd.crosstab(pc["시군구"], pc["구간"]).reindex(columns=["30% 이상", "20~30%", "10~20%"], fill_value=0)
        ct = ct.reindex(pc["시군구"].unique(), fill_value=0)
        ct["비교"] = pc.groupby("시군구").size()
        ct = ct.fillna(0)
        ct = ct.sort_values(["30% 이상", "20~30%", "10~20%"], ascending=False)
        out.append(table(["시군구", "30% 이상", "20~30%", "10~20%", "비교한 곳"],
                         [(e(i), *map(int, r.values)) for i, r in ct.iterrows()]))
    for b, n in [("30% 이상", None), ("20~30%", None), ("10~20%", 30)]:
        sub = pc[pc["구간"] == b]
        if len(sub):
            more = f" (상위 {n}곳)" if n and len(sub) > n else ""
            anchor = {"30% 이상": "b30", "20~30%": "b20", "10~20%": "b10"}[b]
            out.append(f'<h3 id="{anchor}">{b} 오른 곳{more}</h3>' + riser_table(sub, n))
    return "".join(out)


def change_mix_section(pc, label, min_n=5, min_fall=3, show=10):
    """1년 전 대비 오른·내린 곳의 분포와 많이 내린 곳. 오른 곳만 보여 주던 데서 균형을 맞춘다."""
    if len(pc) < min_n:
        return ""
    v = pc["1년전대비"]
    n, up, dn = len(v), int((v >= 1).sum()), int((v <= -1).sum())
    flat = n - up - dn
    med = float(v.median())
    lead = (f"{e(label)}에서 1년 전과 비교할 수 있는 단지·면적 {n:,}개 중 1% 넘게 오른 곳은 {up:,}개"
            f"({up / n * 100:.0f}%), 1% 넘게 내린 곳은 {dn:,}개({dn / n * 100:.0f}%), 거의 그대로(±1% 안)인 곳은 "
            f"{flat:,}개이고, 변동률 중위값은 {med:+.1f}%입니다.")
    out = [f'<h2 id="fall">1년 전과 비교: 오른 곳·내린 곳</h2><p class="sub">{lead} 최근 3개월과 1년 전 같은 3개월의 '
           "중위 거래가를 같은 단지·같은 면적끼리 비교했고, 두 시점 모두 거래가 2건 이상인 곳만 셉니다"
           "(아래 시장 브리핑의 단지 단위 집계와 기준이 다릅니다).</p>"]
    fall = pc[v <= -1]
    if len(fall) >= min_fall:
        w = fall.nsmallest(1, "1년전대비").iloc[0]
        out.append(f'<h3>1년 전보다 내린 아파트{f" (하락 폭 상위 {show}곳)" if len(fall) > show else ""}</h3>'
                   f'<p class="sub">가장 많이 내린 곳은 {e(w["단지명"])} {e(str(w["면적타입"]))}㎡로 '
                   f'{eok(w["1년전"])} → {eok(w["최근"])}({w["1년전대비"]:+.1f}%)입니다. 거래 몇 건의 중위값이라 '
                   "층·향 차이에 따라 크게 움직일 수 있습니다.</p>" + riser_table(fall, show, fall=True))
    return "".join(out)


def briefing_html(s, parent, child_word, sido_short):
    parts = [("시장 전체", B.market_section(s, child_word)), ("왜 오르고 내리나", A.drivers(s, parent)),
             ("수요와 공급 (공공통계)", A.external_factors(s, sido_short)),
             ("신축과 구축", B.age_section(s)), ("면적별", B.area_section(s)),
             ("집을 살 때 볼 숫자", B.buyer_section(s))]
    out = []
    for t, lines in parts:
        if lines:
            out.append(f"<h3>{t}</h3>{ul(lines)}")
    lead = s.get("상승주도") or []
    if lead:
        out.append("<p>상승 폭이 큰 단지: " + e(", ".join(f"{x['단지']}({x['지역']}) {pct(x['변동'])}"
                                                      for x in lead[:5])) + "</p>")
    return "".join(out)


def hero(name, parent_name, s):
    j = s.get("판정", "판단 보류")
    why = ("거래가 적어 방향을 판단하기 어렵습니다." if j == "판단 보류" else
           f"같은 단지·같은 면적 기준 가격지수는 최근 3개월 {pct(s.get('3개월'))}, 1년 {pct(s.get('1년'))}입니다.")
    p = f'<span class="eyebrow">{e(parent_name)}</span>' if parent_name else ""
    return (f'<section class="hero card"><div class="hero-top"><div>{p}<h1>{e(name)} 아파트 실거래가</h1></div>'
            f'</div><p class="why">{why} 최근 3개월 판정은 {badge(j)}입니다.</p>'
            f'{sigtable([(e(name), s)])}</section>')


def page_desc(name, s, top, n, ref, tail, where=""):
    """검색 결과 설명문: 그 지역의 실제 숫자(최고가 거래·가격지수 변동)로 페이지마다 다르게 쓴다."""
    parts = [f"{name} 아파트 실거래가({ref:%Y년 %m월} 기준)."]
    if top is not None:
        w = f"{where} " if where else ""
        parts.append(f"최근 한 달 {n:,}건 중 최고가는 {w}{top.단지명} {top.전용면적:.0f}㎡ {eok(top.거래금액_억)}.")
    j = s.get("판정")
    if isinstance(j, str) and j != "판단 보류" and pd.notna(s.get("3개월")):
        parts.append(f"동일단지 가격지수 3개월 {pct(s.get('3개월'))}, 1년 {pct(s.get('1년'))}({j}).")
    parts.append(tail + ".")
    return " ".join(parts)


# ───────────────────────── 생성 ─────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--base-url", default=os.environ.get("SITE_URL", "https://mapcityne.github.io/daegu-apt-dashboard"))
    a = ap.parse_args()
    out = BASE / a.out
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    shutil.copy(BASE / "site_assets" / "style.css", out / "style.css")
    shutil.copy(BASE / "assets" / "logo.png", out / "logo.png")
    shutil.copy(BASE / "site_assets" / "logo-mark.png", out / "logo-mark.png")
    shutil.copy(BASE / "site_assets" / "og.png", out / "og.png")
    (out / "mark.svg").write_text(MARK.replace('class="mark" ', 'xmlns="http://www.w3.org/2000/svg" '), encoding="utf-8")

    meta = json.loads((OUT_DIR / "meta.json").read_text(encoding="utf-8"))
    ref = pd.Timestamp(meta["기준월"] + "-01")
    stats = pd.read_parquet(OUT_DIR / "stats.parquet")
    S = stats.set_index("코드")
    row = lambda c: B.row_dict(S.loc[c]) if c in S.index else {"판정": "판단 보류"}  # noqa: E731
    reg = regions()
    sname = reg.set_index("sggcd")["sggnm"]
    # '전국'의 값이 빈 문자열이면 검색 스크립트가 디렉터리 경로(./, ../)로 이동한다(index.html 회피).
    rmap = {"전국": ""} | {v: f"r/{k}.html" for k, v in SIDO_SHORT.items()} | {
        f"{SIDO_SHORT[r.sidocd]} {r.sggnm}": f"r/{r.sggcd}.html" for r in reg.itertuples()}
    (out / "regions.js").write_text(
        "window.K_REGIONS=" + json.dumps(rmap, ensure_ascii=False) + ";\n" + SEARCH_JS, encoding="utf-8")
    nbmap, regi = sgg_neighbors(), reg.set_index("sggcd")
    dong_all = pd.read_parquet(OUT_DIR / "dong.parquet")
    dong_g = {k: g for k, g in dong_all.groupby("시군구코드")}
    UN = load_unsold()
    MG = load_migration()
    CP = load_completion()
    RW = REB.load()  # 한국부동산원 주간 지수 (없으면 None)
    # 부동산원(매매·전세, 권역 포함)과 실거래를 같은 기간으로 비교하는 데 쓰는 숫자
    RG, RJ = REB.load("매매", groups=True), REB.load("전세", groups=True)
    RM = {c: C.reb_metrics(RG, c) for c in (RG.index if RG is not None else [])}
    JM = {c: C.reb_metrics(RJ, c) for c in (RJ.index if RJ is not None else [])}
    RM, JM = {c: v for c, v in RM.items() if v}, {c: v for c, v in JM.items() if v}
    data_end = pd.Timestamp(meta["데이터_끝"])
    TM, t_pool = {}, {}
    Y1 = {c: v for c, v in stats.set_index("코드")["1년"].items() if pd.notna(v)}
    full_nm = {r.sggcd: f"{SIDO_SHORT.get(r.sidocd, '')} {r.sggnm}" for r in reg.itertuples()}
    full_nm.update(SIDO_SHORT)
    Y3 = {c: v for c, v in stats.set_index("코드")["3개월"].items() if pd.notna(v)}
    CX = C.Ctx(RM, JM, TM, Y1, dict(zip(reg["sggcd"], reg["sggnm"])), full_nm, RW, Y3=Y3,
               wk=(RG.columns[-1] if RG is not None else None), data_end=data_end, ref=ref)
    site = Site(out, a.base_url)
    site.has_weekly = RW is not None and REB.changes(RW, "00") is not None
    site.tree = [(sd, SIDO_SHORT[sd], [(r.sggcd, r.sggnm) for r in reg[reg["sidocd"] == sd].sort_values("sggcd").itertuples()])
                 for sd in SIDO_SHORT if (OUT_DIR / f"trades_{sd}.parquet").exists()]
    site.lastmod = meta["생성"][:10]
    stamp = f"{ref:%Y년 %m월} 기준 · 갱신 {meta['생성'][:10]}"
    nat = row("00")
    gen = pd.Timestamp(meta["생성"][:10])
    idx_all = pd.read_parquet(OUT_DIR / "index.parquet")
    idx_g = {c: g.set_index("계약월")["지수"] for c, g in idx_all.groupby("코드")}
    fresh = ST.Fresh(meta["생성"][:10])
    fresh_by_sido, sido_month, nat_cnt, nat_px = {}, {}, [], []
    sgg_month = {}
    size_all = []  # 전국 84㎡·59㎡ 순위 페이지용 최근 거래
    high_all = []  # 전국 신고가 페이지용 최근 4개월 거래(신고가 표시 포함)
    py_all = []  # 전국 3.3㎡당 시세 순위 페이지용 최근 4개월 거래
    pc_all = []  # 전국 오른 곳·내린 곳 페이지용(같은 단지·면적 1년 전 대비)
    vol_all = []  # 전국 거래 많은 단지 페이지용 최근 약 16개월 거래(해제 제외, 직거래 포함)

    sido_rows, sido_first = [], {}
    PX, nat_frames = {}, []
    for sido in SIDO_SHORT:
        if not (OUT_DIR / f"trades_{sido}.parquet").exists():
            continue
        recent, pc, last, q3, raw, t_all, t_px = load_sido(sido, ref)
        TM.update(C.trade_periods(t_px, data_end, sido, t_pool))  # 실거래 이번 주·1개월·3개월
        # 정책 판단용 보조 지수: 반복매매·가치가중·가격대별 (전국은 루프 뒤에 모아서)
        PX[sido] = {"fe": idx_g.get(sido), "w": PI.weighted_indices(t_px), "rs": PI.repeat_sales(t_px)}
        nat_frames.append(t_px[["평형키", "계약월", "거래금액", "층"]])
        cx_by_sgg = complex_pages(site, sido, SIDO_SHORT[sido], t_all, t_px, pc, last,
                                  f"{ref:%Y년 %m월} 기준 · 갱신 {meta['생성'][:10]}")
        new = fresh.pick(raw, last)
        new = new[~new["해제"]]
        new_cnt = new.groupby("시군구코드").size().to_dict()
        fresh_by_sido[sido] = (new, new_cnt)
        fresh.recent[sido] = raw[~raw["해제"] & (raw["계약일자"] > last - pd.Timedelta(days=3))]
        cut = last.to_period("M").to_timestamp() - pd.DateOffset(months=26)
        nat_cnt.append(t_all.loc[t_all["계약월"] >= cut, "계약월"].value_counts())
        nat_px.append(t_px.loc[t_px["계약월"] >= cut, ["계약월", "거래금액_억", "평당가"]])
        sido_month[sido] = ST.monthly(t_all, t_px, idx_g.get(sido), last)
        size_all.append(t_px.loc[(t_px["계약일자"] > last - pd.Timedelta(days=120))
                                 & (t_px["전용면적"] >= 55) & (t_px["전용면적"] < 86),
                                 ["시군구코드", "단지키", "단지명", "법정동", "전용면적", "거래금액_억", "계약일자"]])
        py_all.append(t_px.loc[t_px["계약일자"] > last - pd.Timedelta(days=120),
                               ["시군구코드", "단지키", "단지명", "법정동", "평당가", "계약일자"]])
        pc_all.append(pc[["평형키", "시군구코드", "단지명", "면적타입", "법정동", "최근", "1년전", "최근_건수",
                          "1년전_건수", "1년전대비"]])
        vol_all.append(t_all.loc[t_all["계약일자"] > last - pd.Timedelta(days=490),
                                 ["시군구코드", "단지키", "단지명", "법정동", "면적타입", "거래금액_억", "거래유형", "계약일자"]])
        nh = A.mark_new_highs(t_px)
        high_all.append(nh.loc[nh["계약일자"] > last - pd.Timedelta(days=120),
                               ["시군구코드", "단지키", "단지명", "법정동", "전용면적", "층", "거래금액", "직전최고가",
                                "신고가", "계약일자"]])
        h3 = nh.loc[nh["계약일자"] > last - pd.Timedelta(days=90),
                    ["시군구코드", "단지키", "단지명", "법정동", "전용면적", "층", "거래금액", "직전최고가", "신고가",
                     "계약일자"]]
        h3_sh = h3["신고가"].mean() * 100 if len(h3) >= 30 else np.nan
        h3_g = dict(tuple(h3.groupby("시군구코드")))
        del nh
        s = row(sido)
        short = SIDO_SHORT[sido]
        subs = reg[reg["sidocd"] == sido].sort_values("sggcd")
        sib = stats[(stats["단계"] == "시군구") & (stats["상위"] == sido)].copy()
        sib["nm"] = sib["코드"].map(sname)
        sib = sib.dropna(subset=["nm"]).sort_values("코드")
        # ── 시군구 페이지
        firsts, has_high = [], set()
        for _, rg in subs.iterrows():
            code = rg["sggcd"]
            ss = row(code)
            r_sgg = recent[recent["시군구코드"] == code]
            p_sgg = pc[pc["시군구코드"] == code]
            name = f"{short} {rg['sggnm']}"
            body = [hero(rg["sggnm"], short, ss), f'<p class="stamp">{stamp}</p>', None, site.ad()]
            nav = []
            rsec = C.region_block(CX, code, name, [], [(sido, short), ("00", "전국")], focus=code,
                                  map_codes=list(subs["sggcd"]),
                                  chart_html=(f'<div class="charts">{REB.chart(f"{name} 주간 아파트 매매가격지수 (최근 1년)", RW.loc[code])}</div>'
                                              if RW is not None and code in RW.index else ""))
            body.append(rsec)
            nav.append(("reb", "부동산원·실거래 비교") if rsec else (None, None))
            n_sgg = new[new["시군구코드"] == code]
            if len(n_sgg):
                nav.append(("today", "오늘 공개"))
                body.append(f'<h2 id="today">오늘 새로 공개된 거래</h2><p class="sub">{gen:%Y.%m.%d} 갱신에서 처음 '
                            f"나타난 {rg['sggnm']} 거래 {len(n_sgg):,}건 중 비싼 순서 10건입니다(해제 거래 제외). "
                            f'<a href="../today.html">전국 보기</a></p>'
                            + table(FRESH_HEAD, fresh_rows(n_sgg, False), "rank"))
            if len(r_sgg):
                tp = top10(r_sgg)
                firsts.append((code, rg["sggnm"], tp.iloc[0], len(r_sgg)))
                nav.append(("rank", "실거래 순위"))
                body.append(f"<h2 id='rank'>최근 한 달 실거래가 순위</h2><p class='sub'>계약일 "
                            f"{last - pd.Timedelta(days=29):%Y.%m.%d}~{last:%Y.%m.%d}, 거래 {len(r_sgg):,}건 중 "
                            "단지별 가장 비싼 거래 10곳입니다(직거래 제외).</p>" + rank_table(tp))
            sz = size_section(q3[q3["시군구코드"] == code], name, last)
            body.append(sz)
            nav.append(("size", "면적별 시세") if sz else (None, None))
            bud = ST.budget_section(q3[q3["시군구코드"] == code], e(name), last, eok, table, cx_name)
            body.append(bud)
            nav.append(("budget", "가격대별 단지") if bud else (None, None))
            asec = ST.age_section(q3[q3["시군구코드"] == code], e(rg["sggnm"]), last, eok, table, cx_name)
            body.append(asec)
            nav.append(("age", "신축·구축") if asec else (None, None))
            hsec = sgg_highs_section(h3_g.get(code, h3.iloc[0:0]), rg["sggnm"], short, h3_sh, last)
            body.append(hsec)
            nav.append(("high", "신고가") if hsec else (None, None))
            if hsec:
                has_high.add(code)
            dsec = dong_section(dong_g.get(code, dong_all.iloc[0:0]), rg["sggnm"], ref)
            body.append(dsec)
            nav.append(("dong", "동네별 시세") if dsec else (None, None))
            csec = cx_section(rg["sggnm"], cx_by_sgg.get(code, []))
            body.append(csec)
            nav.append(("cx", "단지별 시세") if csec else (None, None))
            dm = ST.monthly(t_all[t_all["시군구코드"] == code], t_px[t_px["시군구코드"] == code], idx_g.get(code), last)
            sgg_month[code] = (short, rg["sggnm"], dm)
            mon = monthly_section(name, dm, last, gen)
            body.append(mon)
            nav.append(("monthly", "월별 통계") if mon else (None, None))
            usec = sgg_unsold_section(code, rg["sggnm"], sido, short, UN, sname)
            body.append(usec)
            nav.append(("unsold", "미분양") if usec else (None, None))
            msec = sgg_migration_section(code, rg["sggnm"], sido, short, MG, sname)
            body.append(msec)
            nav.append(("move", "인구 이동") if msec else (None, None))
            bs = band_section(p_sgg, name, True)
            body.append(bs)
            fsec = change_mix_section(p_sgg, rg["sggnm"])
            body.append(fsec)
            near = neighbor_section(code, rg["sggnm"], sido, nbmap.get(code, []), S, regi)
            nav += [("rise", "많이 오른 곳") if bs else (None, None), ("fall", "오른 곳·내린 곳") if fsec else (None, None),
                    ("brief", "시장 브리핑"),
                    ("near", "인근 비교") if near else (None, None)]
            body[2] = subnav(nav)
            body.append(f"<h2 id='brief'>{e(rg['sggnm'])} 시장 브리핑</h2><div class='card brief'>"
                        + briefing_html(ss, row(sido), "법정동", short) + "</div>")
            body.append(near)
            body.append(sibling_section(short, code, sib))
            body.append(site.coupang)
            site.write(f"r/{code}.html", f"{name} 아파트 실거래가 순위와 시세 흐름 | 실거래가 리포트",
                       page_desc(name, ss, tp.iloc[0] if len(r_sgg) else None, len(r_sgg), ref,
                                 ("최근 한 달 실거래가 순위 10, " + ("84㎡·59㎡ 단지별 시세, " if sz else "") + ("84㎡ 가격대별 단지, " if bud else "")
                                  + ("신축·구축 연차별 시세, " if asec else "")
                                  + ("최근 3개월 신고가 거래, " if hsec else "")
                                  + ("동네별 시세, " if dsec else "")
                                  + "1년 전보다 많이 오른 아파트" + ("·내린 아파트" if fsec else "")
                                  + (", 미분양 추이" if usec else "") + (", 인구 전입·전출" if msec else "")) if len(r_sgg)
                                 else "시장 브리핑과 같은 시도 다른 시군구 시세"),
                       "".join(body), [("전국", "index.html"), (short, f"r/{sido}.html"), (rg["sggnm"], None)])
        # ── 시도 페이지
        firsts.sort(key=lambda x: -x[2]["거래금액"])
        body = [hero(short, None, s), f'<p class="stamp">{stamp}</p>', None, site.ad()]
        nav = []
        rsec = C.region_block(CX, sido, short, [(r.sggcd, r.sggnm) for r in subs.itertuples()], [("00", "전국")],
                              map_codes=list(subs["sggcd"]),
                              chart_html=(f'<div class="charts">{REB.chart(f"{short} 주간 아파트 매매가격지수 (최근 1년)", RW.loc[sido])}</div>'
                                          if RW is not None and sido in RW.index else ""))
        body.append(rsec)
        if rsec:
            nav.append(("reb", "지도·부동산원 비교"))
        if len(new):
            nav.append(("today", "오늘 공개"))
            body.append(f'<h2 id="today">오늘 새로 공개된 거래 · 시군구별 최고</h2><p class="sub">{gen:%Y.%m.%d} '
                        f"갱신에서 처음 나타난 {short} 거래 {len(new):,}건을 시군구마다 가장 비싼 1건씩 모았습니다"
                        f'(해제 거래 제외). <a href="../today.html">전국 보기</a></p>'
                        + table(FRESH_HEAD_SGG, fresh_rows(new, "link", new_cnt)))
        if firsts:
            nav.append(("rank", "시군구별 1위"))
            rows = [(f'<a href="{c}.html">{e(n)}</a>', cx_name(t.단지키, t.단지명), f"<b>{eok(t.거래금액_억)}</b>",
                     f"{t.전용면적:.0f}㎡", f"{t.계약일자:%m.%d}", f"{k:,}건") for c, n, t, k in firsts]
            body.append("<h2 id='rank'>최근 한 달 시군구별 1위 거래</h2><p class='sub'>시군구 이름을 누르면 10위까지 볼 수 있습니다."
                        "</p>" + table(["시군구", "단지", "거래가", "전용", "계약일", "한 달 거래"], rows))
            sido_first[sido] = firsts[0]
        sg = stats[(stats["단계"] == "시군구") & (stats["상위"] == sido)].copy()
        sg["nm"] = sg["코드"].map(sname)
        sg = sg.sort_values("3개월", ascending=False, na_position="last")
        ssz = sido_size_section(q3, subs, short, last)
        body.append(ssz)
        if ssz:
            nav.append(("size", "면적별 시세"))
        shs = sido_highs_section(h3, subs, short, last, has_high)
        body.append(shs)
        if shs:
            nav.append(("high", "신고가"))
        mon = monthly_section(short, sido_month[sido], last, gen)
        body.append(mon)
        if mon:
            nav.append(("monthly", "월별 통계"))
        csec = sido_completion_section(sido, short, CP)
        psec = sido_people_section(sido, short, subs, MG, UN)
        nav += [("flow", "시군구별 흐름"), ("rise" if len(pc) else None, "많이 오른 곳"),
                ("supply" if csec else None, "준공 실적"), ("people" if psec else None, "인구 이동·미분양"),
                ("brief", "시장 브리핑")]
        body[2] = subnav(nav)
        body.append("<h2 id='flow'>시군구별 가격 흐름</h2><p class='sub'>같은 단지끼리 비교한 가격지수입니다. 최근 3개월 "
                    "상승 폭이 큰 순서이고, 누르면 그 지역 순위와 브리핑을 볼 수 있습니다.</p><div class='rgrid'>"
                    + "".join(region_card(f"{r['코드']}.html", r["nm"], B.row_dict(r)) for _, r in sg.iterrows())
                    + "</div>")
        body.append(band_section(pc, short, False) if len(pc) else '')
        body.append(csec)
        body.append(psec)
        body.append(f"<h2 id='brief'>{e(short)} 시장 브리핑</h2><div class='card brief'>" + briefing_html(s, nat, "시군구", None)
                    + "</div>")
        body.append(site.coupang)
        site.write(f"r/{sido}.html", f"{short} 아파트 실거래가 순위와 시군구별 시세 | 실거래가 리포트",
                   page_desc(short, s, firsts[0][2] if firsts else None, len(recent), ref,
                             "시군구별 1위 거래" + (", 84㎡·59㎡ 시군구별 시세" if ssz else "") + (", 시군구별 신고가 거래" if shs else "") + "와 가격 흐름, 많이 오른 아파트" + (", 아파트 준공 실적" if csec else "") + (", 시군구별 인구 이동·미분양" if psec else ""), firsts[0][1] if firsts else ""),
                   "".join(body), [("전국", "index.html"), (short, None)])
        sido_rows.append((sido, short, s))
        print(f"{short}: 시군구 {len(subs)}쪽", flush=True)

    # ── 전국 월별 통계 · 월간 통계 페이지
    last_all = pd.Timestamp(meta["데이터_끝"])
    nc = pd.concat(nat_cnt, axis=1, sort=True).sum(axis=1)
    npx = pd.concat(nat_px)
    nat_m = ST.monthly(pd.DataFrame({"계약월": nc.index.repeat(nc.astype(int).values)}), npx, idx_g.get("00"),
                       last_all)
    sm = summary_month(nat_m)
    build_stats_page(site, nat_m, sido_month, sgg_month, sm, last_all, gen, stamp)
    # ── 전국 면적별(84㎡·59㎡) 단지 순위 페이지
    build_size_page(site, pd.concat(size_all), sname, last_all, stamp)
    # ── 전국 3.3㎡당(평당) 시세 순위 페이지
    build_pyeong_page(site, pd.concat(py_all), sname, last_all, stamp)
    del py_all
    # ── 전국 거래 많은 아파트 단지 페이지
    build_volume_page(site, pd.concat(vol_all), sname, last_all, stamp)
    del vol_all
    # ── 전국 오른 곳·내린 곳 페이지
    build_change_page(site, pd.concat(pc_all), sname, last_all, stamp)
    del pc_all
    # ── 전국 신고가 거래 페이지
    build_highs_page(site, pd.concat(high_all), sname, last_all, stamp)
    # ── 전국 미분양 현황 페이지(KOSIS)
    build_unsold_page(site, sname, stamp)
    # ── 주간 시세 동향 페이지(한국부동산원)
    if site.has_weekly:
        REB.build_page(site, RW, SIDO_SHORT, reg.set_index("sggcd")["지역명"], RELATED, site.coupang)
        C.build_map_page(site, CX, SIDO_SHORT, reg)
    # ── 오늘 공개된 거래 페이지
    today_counts = {c: int(len(v[0])) for c, v in fresh_by_sido.items()}
    build_today_page(site, fresh, fresh_by_sido, today_counts, gen, last_all)
    fresh.save(today_counts)

    # ── 첫 화면
    j = nat.get("판정", "판단 보류")
    sg = stats[stats["단계"] == "시군구"].copy()
    sg["nm"] = sg["코드"].map(lambda c: f"{SIDO_SHORT.get(c[:2], '')} {sname.get(c, c)}")
    up = sg[sg["판정"] == "상승"].sort_values("3개월", ascending=False).head(12)
    dn = sg[sg["판정"] == "하락"].sort_values("3개월").head(12)

    def plates(df):
        return '<div class="plates">' + "".join(
            f'<a class="plate" href="r/{r["코드"]}.html"><i style="background:{VCOLOR[r["판정"]]}"></i>'
            f'<span>{e(r["nm"])}</span><b class="{sign_cls(pct(r["3개월"]))}">{pct(r["3개월"])}</b></a>'
            for _, r in df.iterrows()) + "</div>"

    n_sgg = int((stats["단계"] == "시군구").sum())
    by_sido = {c: (short, st) for c, short, st in sido_rows}
    data_end = pd.Timestamp(meta["데이터_끝"])
    pres = {}
    for c, _, sd, excl in FOCUS:
        fb = focus_base(sd, excl)
        pres[c] = {lb: period_row(fb, data_end, d) for lb, d in PERIODS}
    TM["00"] = C.pool_national(t_pool)
    nf = pd.concat(nat_frames)
    PX["00"] = {"fe": idx_g.get("00"), "w": PI.weighted_indices(nf), "rs": PI.repeat_sales(nf)}
    del nf, nat_frames
    hx = {"gen": gen, "data_end": data_end, "nat_idx": idx_g.get("00"), "nat_y1": nat.get("1년")}
    # 신고 지연: 오늘 새로 공개된 거래의 공개까지 걸린 날을 쌓고, 최근 계약의 신고 완료율 추정
    try:
        new_all = pd.concat([v[0][["계약일자"]] for v in fresh_by_sido.values() if len(v[0])]) if fresh_by_sido else None
        PI.log_lags(fresh.dir, gen, new_all)
        curve, lag_days = PI.completion_curve(fresh.dir)
        if curve is not None:
            mtd = int(data_end.day)
            cnt_m = sum(int(vc.get(data_end.to_period("M").to_timestamp(), 0)) for vc in nat_cnt)
            hx["comp"] = {"7": PI.window_completion(curve, 7), "30": PI.window_completion(curve, 30),
                          "days": lag_days, "월": data_end.to_period("M").to_timestamp(), "월누계": cnt_m,
                          "월완료": PI.window_completion(curve, mtd)}
    except Exception as ex:  # noqa: BLE001  보조 지표라 실패해도 사이트는 만든다
        print("신고 지연 추정 건너뜀:", ex)
    # 계절조정 거래량(시범)
    try:
        vol = pd.concat(nat_cnt, axis=1).sum(axis=1).sort_index()
        if sm is not None:
            sa = PI.seasonal_adjust(vol[vol.index <= sm])
            if sa is not None and len(sa) >= 2:
                hx["vol_sa"] = (sa.iloc[-1] / sa.iloc[-2] - 1) * 100
    except Exception as ex:  # noqa: BLE001
        print("계절조정 건너뜀:", ex)
    # 선행성 검증: 부동산원 월말 지수 vs 실거래 월간 지수의 월 변동 상관
    LL = []
    if RG is not None:
        for code, nm in [("00", "전국"), ("11", "서울"), ("41", "경기"), ("28", "인천"), ("26", "부산"), ("27", "대구"),
                         ("11680", "서울 강남구"), ("11710", "서울 송파구")]:
            if code in RG.index and code in idx_g:
                rb = RG.loc[code].dropna()
                rb.index = pd.to_datetime(rb.index)
                rb = rb.resample("MS").last().pct_change() * 100
                tr = idx_g[code].pct_change() * 100
                tr.index = pd.to_datetime(tr.index)
                rb, tr = rb[rb.index < ref], tr[tr.index < ref]
                LL.append((nm, PI.lead_lag(rb, tr)))
    if sm is not None and sm in nat_m.index:
        hx["vol"] = {"월": sm, "거래량": nat_m.at[sm, "거래량"], "전월": nat_m.at[sm, "거래량_전월"], "전년": nat_m.at[sm, "거래량_전년"],
                     "잠정": "잠정" in str(nat_m.at[sm, "상태"])}
    w11 = pres.get("11", {}).get("1개월")
    if w11 and w11["거래"] >= 30:
        hx["high"] = {"비중": w11["신고가"] / w11["거래"] * 100, "건수": w11["신고가"], "거래": w11["거래"],
                      "시작": w11["시작"], "끝": w11["끝"]}
    # 첫 화면 맨 위 '지역별 시세 지도': 시도마다 지도·숫자 파일(maps/<시도>.json), 서울은 화면에 바로
    (site.out / "maps").mkdir(parents=True, exist_ok=True)
    ex_first = None
    for sd, short in SIDO_SHORT.items():
        pl = C.sido_payload(CX, sd, short, list(reg.loc[reg["sidocd"] == sd, "sggcd"]))
        (site.out / "maps" / f"{sd}.json").write_text(json.dumps(pl, ensure_ascii=False), encoding="utf-8")
        if sd == "11":
            ex_first = pl
    if UN is not None and "00" in UN[0].index:
        us = UN[0].loc["00"].dropna()
        if len(us) >= 2:
            hx["unsold"] = {"월": us.index[-1], "호수": us.iloc[-1], "증감": us.iloc[-1] - us.iloc[-2]}
    top = C.home_top(CX, SIDO_SHORT, list(reg["sggcd"]), hx) if RM else ""
    if top and ex_first:
        top = C.explorer(CX, SIDO_SHORT, ex_first) + top
    if top:
        up_share = {c: v for c, v in stats.set_index("코드")["상승비율"].items() if pd.notna(v)}
        top += C.policy_section(PX, [("00", "전국", None)] + [(c, SIDO_SHORT[c], f"r/{c}.html") for c in SIDO_SHORT if c in PX],
                                ref, up_share, SIDO_SHORT) + C.leadlag_section(LL)
    body = [(C.EX_CSS + top + C.BOARD_CSS + C.CSS + C.MAP_JS + '<section class="home">') if top else
            (f'<section class="home"><p class="dateline">{gen:%Y년 %-m월 %-d일} 갱신 · 국토교통부 실거래가 '
             f'{meta["거래수"] / 1e4:,.0f}만 건, 전국 {n_sgg}개 시군구</p>'
             f"<h1>전국 아파트값 3개월 {pct(nat.get('3개월'))}, 1년 {pct(nat.get('1년'))}</h1>"
             f'<p class="lead">{ref:%Y년 %-m월} 기준, 같은 단지끼리 비교한 가격지수입니다. 최근 3개월 흐름은 '
             f'<b>{e(j)}</b>{"로" if j.endswith("류") else "으로"} 판정했습니다.</p>')
            + '<p class="home-links"><a href="news.html">주요 뉴스</a><a href="today.html">오늘 공개된 거래</a><a href="stats.html">월간 통계</a>'
            '<a href="size.html">전국 84㎡ 시세 순위</a><a href="pyeong.html">평당가 순위</a><a href="volume.html">거래 많은 단지</a><a href="highs.html">신고가 거래</a><a href="change.html">오른 곳·내린 곳</a><a href="unsold.html">미분양 현황</a><a href="r/27.html">대구 실거래가 순위</a></p></section>',
            '<section class="signal"><h2>지역별 기간 시세 (실거래)</h2><p class="sub">이번 주(최근 7일)·1개월·2개월·3개월 계약을 '
            '바로 앞 같은 길이 기간과 같은 단지·같은 면적끼리 비교했습니다.</p>'
            f"{period_charts(pres)}"
            f'<details class="as-table"><summary>표로 보기</summary>{period_table(pres)}</details>'
            f'<p class="sig-note">{PERIOD_BASIS}<br>{FOCUS_NOTE}.<br>최근 계약은 신고기한(계약 후 30일) 전이라 바뀔 수 있습니다.<br>'
            f'<span class="ai-note">{AI_NOTE}</span></p>'
            '<p class="dl"><a href="data/region_period.csv" download>표 데이터 내려받기 (CSV)</a></p></section>',
            site.ad()]
    news_body = story_items(pres, gen, data_end, page=True)  # 주요 뉴스는 메뉴 페이지에만
    # 주요 뉴스 전용 페이지(메뉴)
    if news_body:
        site.write("news.html", f"주요 뉴스 · 아파트 실거래가에서 눈에 띄는 숫자 ({gen:%Y.%m.%d}) | 실거래가 리포트",
                   "서울·경기남부·부산·대구 아파트의 기간별 가격 변동, 최근 최고가 거래, 신고가 거래를 매일 정리합니다.", news_body + site.ad(), [("전국", "index.html"), ("주요 뉴스", None)])
    (site.out / "data").mkdir(parents=True, exist_ok=True)
    # 주요 뉴스를 SNS 게시·숏폼 자동화가 읽을 수 있게 JSON으로도 남긴다
    base = site.base_url or "https://k-apts.co.kr"
    news = [dict(x, 링크=f"{base}/{x['링크']}") for x in getattr(story_items, "last", [])]
    (site.out / "data" / "news.json").write_text(json.dumps(
        {"날짜": f"{gen:%Y-%m-%d}", "뉴스": news}, ensure_ascii=False, indent=1), encoding="utf-8")
    (site.out / "data" / "region_period.csv").write_text(period_csv(pres), encoding="utf-8")
    if sm is not None:
        ln, src = news_lines("전국", nat_m, sm, last_all, gen)
        body.append(f"<h2>{sm:%-m월} 전국 아파트 매매 통계</h2><p class='sub'>시도·시군구별 거래량과 가격지수 비교는 "
                    "월간 통계에서 볼 수 있습니다.</p>"
                    + quote_card(sm, ln, src, '<p class="more-in"><a href="stats.html">월간 통계 전체 보기 →</a></p>'))

    def first_line(c):
        if c not in sido_first:
            return ""
        _, nm, t, _ = sido_first[c]
        return (f'<div class="rc-foot">한 달 최고가 <b>{eok(t.거래금액_억)}</b><br><span>{e(nm)} '
                f'{e(t.단지명)}</span></div>')

    body.append("<h2>시도별 시세</h2><p class='sub'>색은 최근 3개월 판정입니다. 누르면 시군구별 순위로 갑니다.</p>"
                "<div class='rgrid'>" + "".join(region_card(f"r/{c}.html", n, s, first_line(c))
                                               for c, n, s in sido_rows) + "</div>")
    body.append('<div class="two"><div><h2>지금 오르는 곳</h2><p class="sub">최근 3개월 가격지수가 1% 넘게 오른 '
                f'시군구 중 상승 폭이 큰 순서입니다.</p>{plates(up)}</div><div><h2>지금 내리는 곳</h2>'
                f'<p class="sub">1% 넘게 내린 시군구 중 하락 폭이 큰 순서입니다.</p>{plates(dn)}</div></div>')
    body.append("<h2>이번 달 전국 시장 이야기</h2><div class='card brief'>" + briefing_html(nat, None, "시도", None)
                + "</div>")
    body.append(latest_report_card())
    if RM:
        body.append(C.basis_section(CX))
    body.append(site.coupang)
    site.write("index.html", "전국 아파트 실거래가 순위와 시세 흐름 | 실거래가 리포트",
               f"전국 시군구 아파트 실거래가 순위, 1년 전보다 많이 오른 아파트, 지역별 상승·하락 판정을 매일 갱신합니다. "
               f"{ref:%Y년 %m월} 기준 전국 동일단지 가격지수 3개월 {pct(nat.get('3개월'))}, 1년 {pct(nat.get('1년'))}.",
               "".join(body))

    site.write("about.html", "기준 안내 | 실거래가 리포트", "실거래가 리포트가 숫자를 만드는 방법과 데이터 출처.", ABOUT,
               [("전국", "index.html"), ("기준 안내", None)])
    site.write("reports.html", "월간 시장 리포트 | 실거래가 리포트",
               "매달 아파트 실거래가 집계를 운영자가 직접 해석해 정리하는 월간 시장 리포트.", REPORTS_INDEX,
               [("전국", "index.html"), ("월간 시장 리포트", None)])
    site.write("report-2026-11.html", "2026년 11월 아파트 시장 리포트 | 실거래가 리포트",
               "2026년 11월 전국 아파트 거래 32,360건, 거래는 줄고 가격은 서울·경기만 오른 양극화를 실거래가로 정리했습니다.",
               REPORT_2026_11, [("전국", "index.html"), ("월간 시장 리포트", "reports.html"), ("2026년 11월", None)])
    privacy = PRIVACY.replace("<h2>접속 기록</h2>", (GA_NOTE if site.ga else "") + (TRACKER_NOTE if site.tr else "")
                              + "<h2>접속 기록</h2>")
    if site.tr:
        privacy = privacy.replace("이용자의 개인정보를 직접 수집하지 않습니다.",
                                  "아래 '접속 기록 수집'에 적은 접속 정보 외에는 이용자의 개인정보를 수집하지 않습니다.")
    site.write("privacy.html", "개인정보처리방침 | 실거래가 리포트", "실거래가 리포트 개인정보처리방침.", privacy,
               [("전국", "index.html"), ("개인정보처리방침", None)])
    # 404는 임의의 깊은 경로에서 열릴 수 있어 상대 경로가 어긋난다. 첫 화면은 절대 주소로 건다.
    site.write("404.html", "페이지를 찾을 수 없습니다 | 실거래가 리포트", "", '<h1>페이지를 찾을 수 없습니다</h1>'
               f'<p><a href="{site.url("index.html")}">전국 첫 화면으로 가기</a></p>', index=False)
    # 검색창 단지 찾기: 단지 이름 목록은 크므로 따로 두고 검색창을 누를 때만 불러온다
    cxmap = {}
    for _, lab, href in sorted(CX_SEARCH, key=lambda x: -x[0]):
        cxmap.setdefault(lab, href)
    (out / "cx.js").write_text("window.K_CX=" + json.dumps(cxmap, ensure_ascii=False, separators=(",", ":"))
                               + ";kCxReady();\n", encoding="utf-8")
    site.finish()
    print(f"완료: {len(site.pages)}쪽 → {out}")


def build_size_page(site, d, sname, last, stamp, top_n=50, min_n=3):
    """전국 84㎡·59㎡ 안팎 최근 3개월 거래: 시도별 중위 비교와 단지별 중위 거래가 순위(거래 min_n건 이상)."""
    d = d[d["계약일자"] > last - pd.Timedelta(days=90)].copy()
    d["시도"] = d["시군구코드"].str[:2]
    start = last - pd.Timedelta(days=89)
    nm = lambda c: f"{SIDO_SHORT.get(c[:2], '')} {sname.get(c, c)}"  # noqa: E731
    bands = {k: d[(d["전용면적"] >= lo) & (d["전용면적"] < hi)] for k, _, lo, hi in SIZES}
    if len(bands["84"]) < 50:
        return
    # 시도별 비교
    srows = []
    for c, short in SIDO_SHORT.items():
        a, b = bands["84"][bands["84"]["시도"] == c], bands["59"][bands["59"]["시도"] == c]
        if len(a) < 5 and len(b) < 5:
            continue
        top = None
        if len(a) >= 5:
            g = a.groupby("단지키").agg(단지명=("단지명", "first"), 중위=("거래금액_억", "median"), 건수=("거래금액_억", "size"))
            g = g[g["건수"] >= min_n]
            top = g.sort_values(["중위", "건수"], ascending=False).iloc[0] if len(g) else None
        srows.append(dict(c=c, short=short, m84=a["거래금액_억"].median() if len(a) >= 5 else np.nan, n84=len(a),
                          m59=b["거래금액_억"].median() if len(b) >= 5 else np.nan, n59=len(b), top=top))
    srows.sort(key=lambda r: -(r["m84"] if pd.notna(r["m84"]) else -1))

    def cell(m, n):
        return f"<b>{eok(m)}</b> <span class='muted'>{n:,}건</span>" if pd.notna(m) else "-"
    st = table(["시도", "84㎡ 중위", "59㎡ 중위", "84㎡ 중위가 가장 높은 단지"], [
        (f'<a href="r/{r["c"]}.html#size">{e(r["short"])}</a>', cell(r["m84"], r["n84"]), cell(r["m59"], r["n59"]),
         f"{cx_name(r['top'].name, r['top'].단지명, '')} {eok(r['top'].중위)}" if r["top"] is not None else "-")
        for r in srows])

    def ranking(g):
        agg = (g.groupby("단지키").agg(단지명=("단지명", "first"), sgg=("시군구코드", "first"), 동=("법정동", "first"),
                                     중위=("거래금액_억", "median"), 최저=("거래금액_억", "min"),
                                     최고=("거래금액_억", "max"), 건수=("거래금액_억", "size")))
        return agg[agg["건수"] >= min_n].sort_values(["중위", "건수"], ascending=False)
    secs, lead = [], []
    for k, label, _, _ in SIZES:
        g = bands[k]
        rk = ranking(g)
        if len(rk) < 10:
            continue
        top = rk.head(top_n)
        rows = [(i + 1, cx_name(r.Index, r.단지명, ""), f'<a href="r/{r.sgg}.html#size">{e(nm(r.sgg))}</a> {e(r.동)}',
                 f"<b>{eok(r.중위)}</b>", eok(r.최저), eok(r.최고), f"{r.건수}건") for i, r in enumerate(top.itertuples())]
        n_sgg = top["sgg"].map(nm).value_counts()
        secs.append(f'<h2 id="s{k}">{label} 단지 순위 {len(top)}</h2><p class="sub">전국 거래 {len(g):,}건, 중위 거래가 '
                    f'{eok(g["거래금액_억"].median())}. 거래 {min_n}건 이상 단지 {len(rk):,}곳 중 중위 거래가가 높은 '
                    f'{len(top)}곳입니다. 상위 {len(top)}곳이 가장 많은 시군구는 {e(n_sgg.index[0])}({n_sgg.iloc[0]}곳)입니다.</p>'
                    + table(["순위", "단지", "지역", "중위", "최저", "최고", "거래"], rows, "rank"))
        t1 = top.iloc[0]
        lead.append(f"{label.split('(')[0].replace('안팎', '').strip()} 거래는 {len(g):,}건, 중위 {eok(g['거래금액_억'].median())}이고 "
                    f"단지별 중위가 가장 높은 곳은 {nm(t1.sgg)} {t1.단지명}({eok(t1.중위)})입니다.")
    if not secs:
        return
    v = [r for r in srows if pd.notna(r["m84"])]
    if len(v) >= 2:
        lead.append(f"시도별 84㎡ 중위 거래가는 {v[0]['short']} {eok(v[0]['m84'])}으로 가장 높고 "
                    f"{v[-1]['short']} {eok(v[-1]['m84'])}으로 가장 낮아 {v[0]['m84'] / v[-1]['m84']:.1f}배 차이입니다.")
    body = (f'<h1>전국 국민평형(84㎡)·59㎡ 아파트 시세 순위</h1><p class="stamp">{stamp}</p>'
            + subnav([("sido", "시도별 비교")] + [(f"s{k}", f"{k}㎡ 단지 순위") for k, *_ in SIZES])
            + f'<p class="lead">계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래(해제·직거래 제외)를 같은 면적대끼리 '
            f'모았습니다. {e(" ".join(lead))}</p>' + site.ad()
            + f'<h2 id="sido">시도별 84㎡·59㎡ 중위 거래가</h2><p class="sub">거래 5건 미만은 \'-\'로 두었습니다. '
            '시도를 누르면 시군구별 비교를 볼 수 있습니다.</p>' + st + "".join(secs)
            + '<p class="sub">중위 거래가는 그 단지의 해당 면적대 거래를 금액순으로 세웠을 때 가운데 값입니다. 층·향·면적 '
            '차이를 보정하지 않았고, 최근 계약은 신고기한(계약 후 30일) 전이라 바뀔 수 있습니다. '
            '<a href="about.html">기준 안내</a></p>' + RELATED + site.coupang)
    t84 = ranking(bands["84"]).iloc[0]
    desc = (f"{last:%Y.%m.%d}까지 최근 3개월 전국 전용 84㎡ 아파트 거래 {len(bands['84']):,}건의 단지별 중위 거래가 순위. "
            f"1위 {nm(t84.sgg)} {t84.단지명} {eok(t84.중위)}. 59㎡ 순위와 시도별 비교 포함.")
    site.write("size.html", f"전국 84㎡·59㎡ 아파트 실거래가 순위 ({last:%Y.%m}) | 실거래가 리포트", desc, body,
               [("전국", "index.html"), ("84㎡·59㎡ 순위", None)])


def build_pyeong_page(site, d, sname, last, stamp):
    """전국 시도·시군구·단지별 전용 3.3㎡당 중위 거래가 순위(최근 3개월). 본문은 site_stats.pyeong_page."""
    nm = lambda c: f"{SIDO_SHORT.get(c[:2], '')} {sname.get(c, c)}"  # noqa: E731
    r = ST.pyeong_page(d, last, SIDO_SHORT, nm, lambda k, n: cx_name(k, n, ""), table, subnav, e)
    if not r:
        return
    (upper, lower), desc = r
    body = (f'<h1>전국 아파트 3.3㎡당(평당) 시세 순위</h1><p class="stamp">{stamp}</p>' + upper + site.ad() + lower
            + '<p class="sub">3.3㎡당 거래가는 거래금액을 전용면적(공급면적 아님)으로 나눈 뒤 3.3을 곱한 값이라, 공급면적 '
            '기준으로 흔히 쓰는 평당가보다 높게 나옵니다. 중위값은 거래를 금액순으로 세웠을 때 가운데 값이며 면적·층·연식을 '
            '보정하지 않았고, 최근 계약은 신고기한(계약 후 30일) 전이라 바뀔 수 있습니다. '
            '<a href="about.html">기준 안내</a></p>' + RELATED + site.coupang)
    site.write("pyeong.html", f"전국 아파트 평당가(3.3㎡당) 순위 · 시도·시군구·단지 ({last:%Y.%m}) | 실거래가 리포트",
               desc, body, [("전국", "index.html"), ("3.3㎡당 시세 순위", None)])


def build_volume_page(site, d, sname, last, stamp):
    """전국 거래가 많은 아파트 단지 순위(최근 3개월)와 1년 전보다 거래가 늘어난 단지. 본문은 site_stats.volume_page."""
    nm = lambda c: f"{SIDO_SHORT.get(c[:2], '')} {sname.get(c, c)}"  # noqa: E731
    r = ST.volume_page(d, last, SIDO_SHORT, nm, lambda k, n: cx_name(k, n, ""), table, subnav, e, eok)
    if not r:
        return
    (upper, lower), desc = r
    body = (f'<h1>전국 거래 많은 아파트 단지 순위</h1><p class="stamp">{stamp}</p>' + upper + site.ad() + lower
            + '<p class="sub">국토교통부 실거래가 신고 자료를 계약일 기준으로 센 값이며, 최근 계약은 신고기한(계약 후 30일) '
            '전이라 늘어날 수 있습니다. 시세 예측이나 투자 권유가 아닙니다. <a href="about.html">기준 안내</a></p>'
            + RELATED + site.coupang)
    site.write("volume.html", f"전국 거래 많은 아파트 단지 순위 · 거래량 상위 50 ({last:%Y.%m}) | 실거래가 리포트",
               desc, body, [("전국", "index.html"), ("거래 많은 단지", None)])


def build_change_page(site, pc, sname, last, stamp):
    """전국 1년 전 대비 오른 곳·내린 곳(같은 단지·같은 면적). 본문은 site_stats.change_page."""
    nm = lambda c: f"{SIDO_SHORT.get(c[:2], '')} {sname.get(c, c)}"  # noqa: E731
    r = ST.change_page(pc, last, SIDO_SHORT, nm, lambda k, n: cx_name(k, n, ""), table, subnav, e, eok)
    if not r:
        return
    (upper, lower), desc = r
    body = (f'<h1>1년 전보다 오른 아파트·내린 아파트 전국 현황</h1><p class="stamp">{stamp}</p>' + upper + site.ad() + lower
            + '<p class="sub">국토교통부 실거래가 신고 자료로 계산한 과거 거래의 비교이며, 앞으로의 가격을 뜻하지 않습니다. '
            '시세 예측이나 투자 권유가 아닙니다. 최근 계약은 신고기한(계약 후 30일) 전이라 바뀔 수 있습니다. '
            '<a href="about.html">기준 안내</a></p>' + RELATED + site.coupang)
    site.write("change.html", f"1년 전보다 오른·내린 아파트 순위 · 시도·시군구별 상승·하락 비중 ({last:%Y.%m}) | 실거래가 리포트",
               desc, body, [("전국", "index.html"), ("오른 곳·내린 곳", None)])


def build_highs_page(site, d, sname, last, stamp, top_n=50, min_sgg=30):
    """최근 3개월 전국 신고가 거래: 시도별 비중, 신고가가 많은 시군구, 금액이 큰 신고가 거래.
    신고가 = 수집 기간(2023년 12월 이후) 안에서 같은 단지·같은 면적의 이전 날짜 최고가를 넘은 거래(analysis.mark_new_highs)."""
    d = d[d["계약일자"] > last - pd.Timedelta(days=90)].copy()
    if len(d) < 1000 or d["신고가"].sum() < 50:
        return
    start = last - pd.Timedelta(days=89)
    d["시도"] = d["시군구코드"].str[:2]
    h = d[d["신고가"]].copy()
    h["오른폭"] = (h["거래금액"] - h["직전최고가"]) / 1e4
    nm = lambda c: f"{SIDO_SHORT.get(c[:2], '')} {sname.get(c, c)}"  # noqa: E731
    share = lambda a, b: a / b * 100 if b else np.nan  # noqa: E731
    n_all, n_h = len(d), len(h)

    # 시도별
    srows = []
    for c, short in SIDO_SHORT.items():
        a, b = d[d["시도"] == c], h[h["시도"] == c]
        if len(a) < 30:
            continue
        top = b.sort_values(["거래금액", "계약일자"], ascending=[False, True]).iloc[0] if len(b) else None
        srows.append(dict(c=c, short=short, n=len(a), k=len(b), sh=share(len(b), len(a)), top=top))
    srows.sort(key=lambda r: -r["sh"])
    st = table(["시도", "거래", "신고가", "비중", "가장 비싼 신고가 거래"], [
        (f'<a href="r/{r["c"]}.html">{e(r["short"])}</a>', f"{r['n']:,}건", f"<b>{r['k']:,}건</b>", f"{r['sh']:.1f}%",
         (f"{cx_name(r['top'].단지키, r['top'].단지명, '')} {eok(r['top'].거래금액 / 1e4)} "
          f"<span class='muted'>{r['top'].전용면적:.0f}㎡</span>") if r["top"] is not None else "-")
        for r in srows])

    # 시군구별(거래 min_sgg건 이상)
    g = d.groupby("시군구코드").agg(n=("신고가", "size"), k=("신고가", "sum"))
    g = g[g["n"] >= min_sgg]
    g["sh"] = g["k"] / g["n"] * 100
    by_k = g.sort_values(["k", "sh"], ascending=False).head(20)
    by_sh = g.sort_values(["sh", "k"], ascending=False).head(20)

    def sgg_rows(t):
        return [(i + 1, f'<a href="r/{c}.html#high">{e(nm(c))}</a>', f"{int(r.n):,}건", f"<b>{int(r.k):,}건</b>",
                 f"{r.sh:.1f}%") for i, (c, r) in enumerate(t.iterrows())]

    # 금액이 큰 신고가 거래
    big = h.sort_values(["거래금액", "계약일자"], ascending=[False, True]).head(top_n)
    brows = [(i + 1, cx_name(r.단지키, r.단지명, ""), f'<a href="r/{r.시군구코드}.html">{e(nm(r.시군구코드))}</a> {e(r.법정동)}',
              f"{r.전용면적:.0f}㎡", f"{int(r.층)}층" if pd.notna(r.층) else "-", f"<b>{eok(r.거래금액 / 1e4)}</b>",
              eok(r.직전최고가 / 1e4), f"+{eok(r.오른폭)}", f"{r.계약일자:%m.%d}")
             for i, r in enumerate(big.itertuples())]

    hi, lo = srows[0], srows[-1]
    t1 = big.iloc[0]
    lead = (f"계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 전국 아파트 거래(해제·직거래 제외) {n_all:,}건 중 "
            f"<b>{n_h:,}건({share(n_h, n_all):.1f}%)</b>이 신고가였습니다. 신고가 비중은 {e(hi['short'])}{josa(hi['short'], '이', '가')} "
            f"{hi['sh']:.1f}%로 가장 높고 {e(lo['short'])}{josa(lo['short'], '이', '가')} {lo['sh']:.1f}%로 가장 낮습니다. 신고가 거래가 가장 많은 "
            f"시군구는 {e(nm(by_k.index[0]))}({int(by_k.iloc[0].k):,}건)이고, 금액이 가장 큰 신고가 거래는 "
            f"{e(nm(t1.시군구코드))} {e(t1.단지명)} 전용 {t1.전용면적:.0f}㎡ {eok(t1.거래금액 / 1e4)}입니다.")
    body = (f'<h1>전국 아파트 신고가 거래 (최근 3개월)</h1><p class="stamp">{stamp}</p>'
            + subnav([("sido", "시도별 비중"), ("sgg", "시군구별"), ("big", "금액 큰 신고가 거래")])
            + f'<p class="lead">{lead}</p>' + site.ad()
            + '<h2 id="sido">시도별 신고가 비중</h2><p class="sub">비중이 높은 순서입니다. 시도를 누르면 시군구별 시세를 '
            '볼 수 있습니다.</p>' + st
            + f'<h2 id="sgg">신고가 거래가 많은 시군구 {len(by_k)}</h2><p class="sub">최근 3개월 거래 {min_sgg}건 이상인 '
            f'시군구 {len(g):,}곳 중 신고가 건수 순입니다.</p>'
            + table(["순위", "시군구", "거래", "신고가", "비중"], sgg_rows(by_k), "rank")
            + f'<h2 id="sgg-share">신고가 비중이 높은 시군구 {len(by_sh)}</h2><p class="sub">같은 기준(거래 {min_sgg}건 '
            '이상)에서 거래 중 신고가 비중 순입니다.</p>'
            + table(["순위", "시군구", "거래", "신고가", "비중"], sgg_rows(by_sh), "rank")
            + f'<h2 id="big">금액이 큰 신고가 거래 {len(big)}</h2><p class="sub">직전 최고가는 같은 단지·같은 면적의 '
            '이전 날짜 거래 중 가장 높은 금액입니다.</p>'
            + table(["순위", "단지", "지역", "전용", "층", "거래가", "직전 최고", "차이", "계약일"], brows, "rank")
            + '<p class="sub">신고가: 2023년 12월 이후 수집된 거래 안에서 같은 단지·같은 전용면적(㎡ 반올림)의 이전 날짜 '
            '최고가를 넘은 거래입니다. 이전 날짜 거래가 2건 이상 있을 때만 판단하며, 수집 기간 이전 거래는 보지 않으므로 '
            '\'역대 최고가\'와 다를 수 있습니다. 층·향을 보정하지 않았고, 최근 계약은 신고기한(계약 후 30일) 전이라 바뀔 수 '
            '있습니다. <a href="about.html">기준 안내</a></p>' + RELATED + site.coupang)
    desc = (f"{last:%Y.%m.%d}까지 최근 3개월 전국 아파트 거래 {n_all:,}건 중 신고가 {n_h:,}건"
            f"({share(n_h, n_all):.1f}%). 시도별 비중 1위 {hi['short']} {hi['sh']:.1f}%, 신고가 최다 "
            f"{nm(by_k.index[0])}. 금액이 큰 신고가 거래 {len(big)}건과 직전 최고가.")
    site.write("highs.html", f"전국 아파트 신고가 거래 · 시도·시군구별 ({last:%Y.%m}) | 실거래가 리포트", desc, body,
               [("전국", "index.html"), ("신고가 거래", None)])


def build_unsold_page(site, sname, stamp, top_n=30, chg_n=15):
    """전국 미분양 주택 현황(KOSIS 시·군·구별 미분양현황, data 브랜치 ext_unsold.parquet).
    구가 있는 시(수원·천안·창원 등)는 시 전체 값만 공개되므로 시 하나로 묶어 순위를 매긴다."""
    f = OUT_DIR / "ext_unsold.parquet"
    if not f.exists():
        return
    u = pd.read_parquet(f)
    u["월"] = pd.to_datetime(u["월"])
    m = u["월"].max()
    pm, ym = m - pd.DateOffset(months=1), m - pd.DateOffset(months=12)
    P = u.pivot_table(index="코드", columns="월", values="미분양", aggfunc="max")
    if "00" not in P.index or pm not in P.columns or ym not in P.columns:
        return
    val = lambda c, mm: P.at[c, mm] if mm in P.columns and pd.notna(P.at[c, mm]) else np.nan  # noqa: E731

    def chg(a, b):
        if pd.isna(a) or pd.isna(b):
            return "-"
        dlt = a - b
        cls = "up" if dlt > 0 else "down" if dlt < 0 else ""
        pc = f" ({dlt / b * 100:+.0f}%)" if b >= 100 else ""  # 작은 기준값의 % 는 과장돼 보여 생략
        return f'<span class="{cls}">{dlt:+,.0f}호{pc}</span>'

    n0, n1, n12 = val("00", m), val("00", pm), val("00", ym)
    s_peak = P.loc["00"].dropna()
    peak_m, peak_v = s_peak.idxmax(), s_peak.max()

    # 시도
    srows = []
    for c, short in SIDO_SHORT.items():
        if c not in P.index or pd.isna(val(c, m)):
            continue
        srows.append(dict(c=c, short=short, v=val(c, m), p=val(c, pm), y=val(c, ym)))
    srows.sort(key=lambda r: -r["v"])
    vmax = max(r["v"] for r in srows) or 1
    st = table(["시도", f"{m:%Y.%m}", "전월 대비", "1년 전 대비"], [
        (f'<a href="r/{r["c"]}.html">{e(r["short"])}</a>', vol_bar(r["v"], vmax), chg(r["v"], r["p"]), chg(r["v"], r["y"]))
        for r in srows])

    # 시군구(구가 있는 시는 시 하나로)
    sg = u[(u["코드"].str.len() == 5) & (u["월"] == m)]
    units, seen = [], set()
    for r in sg.sort_values("코드").itertuples():
        if r.코드 in seen:
            continue
        sd = SIDO_SHORT.get(r.코드[:2], "")
        if r.시단위:
            kids = [c for c in sg[sg["시단위"] & (sg["코드"].str[:4] == r.코드[:4])]["코드"]]
            seen.update(kids)
            city = re.match(r"^(\S+?시)", sname.get(r.코드, "")) or None
            cname = city.group(1) if city else sname.get(r.코드, r.코드)
            gus = "·".join(f'<a href="r/{k}.html#unsold">{e(sname.get(k, k).split()[-1])}</a>' for k in kids)
            label = f'{e(sd)} {e(cname)} <span class="muted">({gus})</span>'
            plain = f"{sd} {cname}"
        else:
            seen.add(r.코드)
            label = f'<a href="r/{r.코드}.html#unsold">{e(sd)} {e(sname.get(r.코드, r.코드))}</a>'
            plain = f"{sd} {sname.get(r.코드, r.코드)}"
        units.append(dict(c=r.코드, label=label, plain=plain, v=val(r.코드, m), p=val(r.코드, pm), y=val(r.코드, ym)))
    U = pd.DataFrame(units)
    U["d12"] = U["v"] - U["y"]
    top = U.sort_values("v", ascending=False).head(top_n)
    tmax = top["v"].max() or 1
    rk = lambda t: [(i + 1, r.label, vol_bar(r.v, tmax), chg(r.v, r.p), chg(r.v, r.y))  # noqa: E731
                    for i, r in enumerate(t.itertuples())]
    inc = U[U["d12"] > 0].sort_values("d12", ascending=False).head(chg_n)
    dec = U[U["d12"] < 0].sort_values("d12").head(chg_n)
    zero = int((U["v"] == 0).sum())

    # 전국 월별
    nm_ = P.loc["00"].dropna()
    md_ = pd.DataFrame({"v": nm_.values, "상태": ""}, index=nm_.index)
    chart = month_chart(f"전국 미분양 주택 (호, {nm_.index[0]:%Y.%m}~{m:%Y.%m})", md_, "v", "bar",
                        lambda x: f"{x:,.0f}호")
    mrows = [(f"{mm:%Y.%m}", f"{v:,.0f}호", chg(v, nm_.get(mm - pd.DateOffset(months=1), np.nan)))
             for mm, v in list(nm_.items())[::-1][:13]]

    hi, t1 = srows[0], top.iloc[0]
    lead = (f"국토교통부 집계 {m:%Y년 %-m월} 말 전국 미분양 주택은 <b>{n0:,.0f}호</b>로 전월보다 "
            + (f"{abs(n0 - n1):,.0f}호 {'늘었습니다' if n0 > n1 else '줄었습니다'}" if n0 != n1 else "변동이 없었습니다")
            + f"(1년 전 {n12:,.0f}호 대비 {(n0 - n12) / n12 * 100:+.0f}%). "
            f"{nm_.index[0]:%Y년 %-m월} 이후 가장 많았던 달은 {peak_m:%Y년 %-m월}({peak_v:,.0f}호)입니다. "
            f"시도별로는 {e(hi['short'])}{josa(hi['short'], '이', '가')} {hi['v']:,.0f}호로 가장 많고, 시군구(구가 있는 시는 시 전체)로는 "
            f"{e(t1.plain)}{josa(t1.plain, '이', '가')} {t1.v:,.0f}호로 가장 많습니다. 미분양이 0호인 시군구는 {zero}곳입니다.")
    if len(inc):
        i1 = inc.iloc[0]
        lead += f" 1년 새 가장 많이 늘어난 곳은 {e(i1.plain)}(+{i1.d12:,.0f}호)"
        if len(dec):
            d1 = dec.iloc[0]
            lead += f", 가장 많이 줄어든 곳은 {e(d1.plain)}({d1.d12:,.0f}호)"
        lead += "입니다."
    body = (f'<h1>전국 미분양 주택 현황 ({m:%Y년 %-m월})</h1><p class="stamp">{stamp} · 미분양 {m:%Y.%m} 집계</p>'
            + subnav([("sido", "시도별"), ("sgg", "시군구 순위"), ("chg", "1년 변화"), ("month", "전국 월별")])
            + f'<p class="lead">{lead}</p>' + site.ad()
            + f'<h2 id="sido">시도별 미분양</h2><p class="sub">{m:%Y년 %-m월} 말 미분양 주택 수가 많은 순서입니다. '
            '시도를 누르면 그 지역 아파트 실거래가를 볼 수 있습니다.</p>' + st
            + f'<h2 id="sgg">미분양이 많은 시군구 {len(top)}</h2><p class="sub">구가 있는 시(수원·천안·창원 등)는 '
            '시 전체 값만 공개돼 시 하나로 묶었습니다.</p>'
            + table(["순위", "시군구", f"{m:%Y.%m}", "전월 대비", "1년 전 대비"], rk(top), "rank")
            + (f'<h2 id="chg">1년 새 미분양이 늘어난 시군구 {len(inc)}</h2><p class="sub">{ym:%Y.%m} → {m:%Y.%m} '
               '늘어난 호수 순입니다.</p>' + table(["순위", "시군구", f"{m:%Y.%m}", "전월 대비", "1년 전 대비"], rk(inc), "rank")
               if len(inc) else "")
            + (f'<h2 id="chg-down">1년 새 미분양이 줄어든 시군구 {len(dec)}</h2><p class="sub">{ym:%Y.%m} → {m:%Y.%m} '
               '줄어든 호수 순입니다.</p>' + table(["순위", "시군구", f"{m:%Y.%m}", "전월 대비", "1년 전 대비"], rk(dec), "rank")
               if len(dec) else "")
            + f'<h2 id="month">전국 미분양 월별 추이</h2><div class="charts">{chart}</div>'
            + '<details class="as-table"><summary>표로 보기 (최근 13개월)</summary>'
            + table(["월", "전국 미분양", "전월 대비"], mrows) + "</details>"
            + '<p class="sub">출처: 국토교통부 「시·군·구별 미분양현황」(KOSIS 국가통계포털). 매달 말 기준이며 보통 다음 달 말에 '
            '공개됩니다. 구가 있는 시는 구별 값이 따로 없어 시 전체 값입니다. 실거래가 페이지의 아파트 거래와 집계 대상이 '
            '다릅니다. <a href="about.html">기준 안내</a></p>' + RELATED + site.coupang)
    desc = (f"{m:%Y년 %-m월} 말 전국 미분양 주택 {n0:,.0f}호(전월 대비 {n0 - n1:+,.0f}호, 1년 전 대비 "
            f"{(n0 - n12) / n12 * 100:+.0f}%). 시도 1위 {hi['short']} {hi['v']:,.0f}호, 시군구 1위 {t1.plain} {t1.v:,.0f}호. "
            "시도·시군구별 순위와 1년 변화, 월별 추이.")
    site.write("unsold.html", f"전국 미분양 주택 현황 · 시도·시군구별 ({m:%Y.%m}) | 실거래가 리포트", desc, body,
               [("전국", "index.html"), ("미분양 현황", None)])


def build_stats_page(site, nat_m, sido_month, sgg_month, m, last, gen, stamp):
    """전국·시도·시군구 월별 통계를 한 페이지에서 비교(기사 근거용)."""
    if m is None:
        return
    prev = m - pd.DateOffset(months=1)
    st = nat_m.loc[m, "상태"]
    tag = " (잠정)" if st == "잠정" else ""

    def cells(d):
        r = d.loc[m] if m in d.index else None
        if r is None or pd.isna(r["거래량"]):
            return ["-"] * 6
        f = lambda v, n=1: f'<span class="{sign_cls(pct(v))}">{pct(v, n)}</span>'  # noqa: E731
        return [f"{int(r['거래량']):,}", f(r["거래량_전월"], 0), f(r["거래량_전년"], 0), eok(r["중위가"]),
                f(r["지수_전월"]), f(r["지수_전년"])]

    head = ["거래량", f"전월({prev:%-m월}) 대비", "전년 동월 대비", "중위 거래가", "가격지수 전월 대비", "가격지수 1년"]
    sido_rows = [(f'<a href="r/{c}.html">{SIDO_SHORT[c]}</a>', *cells(d)) for c, d in sido_month.items()]
    sg = []
    for c, (sh, nm, d) in sgg_month.items():
        if m in d.index and pd.notna(d.loc[m, "거래량"]) and d.loc[m, "거래량"] >= 30:
            sg.append((c, sh, nm, d.loc[m]))
    by_vol = sorted(sg, key=lambda x: -x[3]["거래량"])[:15]
    yoy = [x for x in sg if pd.notna(x[3]["거래량_전년"])]
    up = sorted(yoy, key=lambda x: -x[3]["거래량_전년"])[:10]
    dn = sorted(yoy, key=lambda x: x[3]["거래량_전년"])[:10]
    idx_up = sorted([x for x in sg if pd.notna(x[3]["지수_전월"])], key=lambda x: -x[3]["지수_전월"])[:10]
    idx_dn = sorted([x for x in sg if pd.notna(x[3]["지수_전월"])], key=lambda x: x[3]["지수_전월"])[:10]

    def sgg_tbl(lst, col, n=1):
        rows = [(i + 1, f'<a href="r/{c}.html">{e(sh)} {e(nm)}</a>', f"{int(r['거래량']):,}",
                 f'<b class="{sign_cls(pct(r[col]))}">{pct(r[col], n)}</b>') for i, (c, sh, nm, r) in enumerate(lst)]
        return table(["순위", "시군구", "거래량", "변동"], rows, "rank")

    body = [f'<h1>{m:%Y년 %-m월} 아파트 매매 월간 통계{tag}</h1><p class="stamp">{stamp}</p>',
            subnav([("nat", "전국 월별"), ("sido", "시도 비교"), ("vol", "거래 많은 시군구"), ("yoy", "거래량 증감"),
                    ("idx", "가격지수 변동")]),
            monthly_section("전국", nat_m, last, gen, "nat"),
            f'<h2 id="sido">시도별 {m:%-m월} 비교</h2><p class="sub">시도 이름을 누르면 그 시도의 월별 통계와 '
            "시군구별 순위로 갑니다.</p>" + table(["시도", *head], sido_rows),
            f'<h2 id="vol">{m:%-m월} 거래가 많은 시군구</h2><p class="sub">해제 거래를 뺀 매매 신고 건수 순서입니다.</p>'
            + sgg_tbl(by_vol, "거래량_전년", 0).replace("<th>변동</th>", "<th>전년 동월 대비</th>"),
            f'<h2 id="yoy">1년 전보다 거래가 많이 늘어난·줄어든 시군구</h2><p class="sub">{m:%-m월} 거래 30건 이상인 '
            "시군구만 비교했습니다.</p><div class='two'><div><h3>늘어난 곳</h3>" + sgg_tbl(up, "거래량_전년", 0)
            + "</div><div><h3>줄어든 곳</h3>" + sgg_tbl(dn, "거래량_전년", 0) + "</div></div>",
            f'<h2 id="idx">가격지수가 전월보다 많이 오른·내린 시군구</h2><p class="sub">같은 단지·같은 면적끼리 비교한 '
            "지수의 전월 대비 변동입니다. 한 달 변동은 거래 구성에 따라 흔들릴 수 있어 3개월 흐름과 함께 보세요.</p>"
            "<div class='two'><div><h3>오른 곳</h3>" + sgg_tbl(idx_up, "지수_전월") + "</div><div><h3>내린 곳</h3>"
            + sgg_tbl(idx_dn, "지수_전월") + "</div></div>",
            latest_report_card(),
            RELATED, site.coupang]
    nat = nat_m.loc[m]
    desc = (f"{m:%Y년 %-m월} 전국 아파트 매매 {int(nat['거래량']):,}건(전월 대비 {pct(nat['거래량_전월'], 0)}, "
            f"전년 동월 대비 {pct(nat['거래량_전년'], 0)}). 시도·시군구별 거래량과 중위 거래가, 가격지수 변동을 "
            "요약 문장과 함께 정리했습니다.")
    site.write("stats.html", f"{m:%Y년 %-m월} 아파트 매매 월간 통계 · 시도·시군구 거래량 | 실거래가 리포트", desc,
               "".join(body), [("전국", "index.html"), ("월간 통계", None)])


def build_today_page(site, fresh, by_sido, counts, gen, last):
    """이번 갱신에서 처음 공개된 실거래: 시도별 건수와 시군구별 최고가."""
    total = sum(counts.values())
    if fresh.ready:
        log = dict(fresh.log)
        log[fresh.today] = counts
        days = sorted(log)[-14:]
        daily = [(d, sum(log[d].values())) for d in days]
        trend = ""
        if len(daily) >= 2:
            vmax = max(v for _, v in daily) or 1
            trend = ("<h2 id='trend'>날짜별 공개 건수</h2><p class='sub'>매일 새벽 갱신 때 새로 나타난 거래 수입니다"
                     "(주말·공휴일 신고분은 다음 평일에 몰립니다).</p>"
                     + table(["갱신일", "전국 새 거래"], [(d[5:].replace("-", "."), vol_bar(v, vmax))
                                                       for d, v in reversed(daily)]))
            if len(daily) >= 14:
                w1, w0 = sum(v for _, v in daily[-7:]), sum(v for _, v in daily[-14:-7])
                trend = (f"<p class='lead'>최근 7일 공개 {w1:,}건, 그 전 7일 {w0:,}건"
                         f"({pct((w1 / w0 - 1) * 100 if w0 else None, 0)}).</p>" + trend)
        intro = (f"<p class='lead'>{gen:%Y년 %-m월 %-d일} 새벽 갱신에서 전국 <b>{total:,}건</b>의 아파트 매매 실거래가 "
                 f"새로 공개됐습니다({fresh.base_date} 갱신과 비교, 해제 거래 제외).</p>")
        sido_rows = [(f'<a href="#s{c}">{SIDO_SHORT[c]}</a>', f"{n:,}건") for c, n in
                     sorted(counts.items(), key=lambda x: -x[1]) if n]
        parts = [intro, subnav([("bysido", "시도별 건수"), ("trend" if trend else None, "날짜별 추이")]
                               + [(f"s{c}", SIDO_SHORT[c]) for c, n in counts.items() if n]),
                 "<h2 id='bysido'>시도별 새 거래</h2>" + table(["시도", "새로 공개"], sido_rows), trend]
        for c, (new, cnt) in by_sido.items():
            if len(new):
                parts.append(f'<h2 id="s{c}"><a href="r/{c}.html">{SIDO_SHORT[c]}</a> 시군구별 최고 거래 '
                             f'<small class="muted">{len(new):,}건</small></h2>'
                             + table(FRESH_HEAD_SGG, fresh_rows(new, True, cnt, "")))
        title = f"오늘 공개된 아파트 실거래가 · 시군구별 최고 ({gen:%Y.%m.%d}) | 실거래가 리포트"
        desc = (f"{gen:%Y년 %-m월 %-d일} 새로 공개된 전국 아파트 매매 실거래 {total:,}건을 시도·시군구별 최고가로 "
                "정리했습니다. 매일 새벽 국토교통부 실거래가 갱신분 기준.")
    else:
        # 비교할 전날 목록이 아직 없을 때(첫 실행): 최근 계약일 기준으로 대신 보여 준다.
        lo = last - pd.Timedelta(days=2)
        parts = [f"<p class='lead'>새로 공개된 거래 집계는 다음 갱신부터 시작합니다. 그동안은 최근 3일"
                 f"({lo:%m.%d}~{last:%m.%d}) 계약된 거래를 시군구별 최고가로 보여 드립니다.</p>",
                 subnav([(f"s{c}", SIDO_SHORT[c]) for c in by_sido])]
        for c, (new, cnt) in by_sido.items():
            rec = fresh.recent.get(c)
            if rec is not None and len(rec):
                rc = rec.groupby("시군구코드").size().to_dict()
                parts.append(f'<h2 id="s{c}"><a href="r/{c}.html">{SIDO_SHORT[c]}</a> 시군구별 최고 거래</h2>'
                             + table(FRESH_HEAD_SGG[:-1] + ["3일 거래"], fresh_rows(rec, True, rc, "")))
        title = "최근 공개된 아파트 실거래가 · 시군구별 최고 | 실거래가 리포트"
        desc = "최근 계약된 전국 아파트 매매 실거래를 시도·시군구별 최고가로 정리했습니다. 매일 새벽 갱신."
    body = (f'<h1>오늘 공개된 아파트 실거래가</h1><p class="sub">아파트 매매는 계약 후 30일 안에 신고하고, '
            "신고된 거래는 국토교통부 실거래가 자료로 공개됩니다. 신고일은 공개되지 않아, 매일 새벽 갱신 때 처음 나타난 거래를 '새로 공개된 거래'로 "
            "셉니다.</p>" + "".join(parts) + RELATED + site.coupang)
    site.write("today.html", title, desc, body, [("전국", "index.html"), ("오늘 공개 거래", None)])


COPY_JS = """<script>function kNav(b){var o=document.body.classList.toggle('nav-open');
var x=document.querySelector('.navbtn');if(x)x.setAttribute('aria-expanded',o?'true':'false');}
document.addEventListener('keydown',function(ev){if(ev.key==='Escape')document.body.classList.remove('nav-open');});document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('.copy');
if(!b)return;var t=b.getAttribute('data-copy');var done=function(){b.textContent='복사됨';setTimeout(function(){b.textContent='문장 복사'},1500)};
if(navigator.clipboard){navigator.clipboard.writeText(t).then(done,function(){})}else{var a=document.createElement('textarea');
a.value=t;document.body.appendChild(a);a.select();try{document.execCommand('copy');done()}catch(e){}a.remove()}});</script>"""

SEARCH_JS = """(function(){var d=document.getElementById('k-regions');if(!d)return;
Object.keys(window.K_REGIONS).forEach(function(k){var o=document.createElement('option');o.value=k;d.appendChild(o);});})();
var kCxWait=null;function kCx(cb){if(cb)kCxWait=cb;if(window.K_CX){kCxReady();return;}if(window.kCxLoading)return;window.kCxLoading=1;
var s=document.createElement('script');s.src=(window.K_UP||'')+'cx.js';s.onerror=function(){var w=kCxWait;kCxWait=null;if(w)w();};document.head.appendChild(s);}
function kCxReady(){var d=document.getElementById('k-regions');if(d&&!d.getAttribute('data-cx')){d.setAttribute('data-cx','1');
Object.keys(window.K_CX).forEach(function(k){var o=document.createElement('option');o.value=k;d.appendChild(o);});}
var w=kCxWait;kCxWait=null;if(w)w();}
function kFind(R,q){var hit=R[q];if(hit!==undefined)return hit;var z=q.replace(/ /g,''),ks=Object.keys(R);
for(var i=0;i<ks.length;i++){if(ks[i].replace(/ /g,'').indexOf(z)>=0)return R[ks[i]];}}
function kGo(f){var q=(f.q.value||'').trim().replace(/\\s+/g,' ');if(!q)return false;var R=window.K_REGIONS||{},C=window.K_CX;
var hit=R[q];if(hit===undefined&&C)hit=C[q];if(hit===undefined)hit=kFind(R,q);
if(hit===undefined&&!C&&!kCxWait){kCx(function(){if(window.K_CX)kGo(f);else{f.q.value='';f.q.placeholder='찾는 지역·단지가 없습니다';}});return false;}
if(hit===undefined&&C)hit=kFind(C,q);
if(hit!==undefined){location.href=hit?(window.K_UP||'')+hit:(window.K_UP||'./');}else{f.q.value='';f.q.placeholder='찾는 지역·단지가 없습니다';}return false;}"""


ABOUT = """<h1>기준 안내</h1>
<h2>무엇을 보여 주나요</h2>
<p>국토교통부가 공개하는 아파트 매매 실거래가 신고 자료를 매일 받아, 전국 시도·시군구마다 아파트값이 오르는지
내리는지와 그 이유를 정리합니다. 개인이 운영하는 비영리 성격의 참고용 사이트입니다.</p>
<h2>누가 운영하나요</h2>
<p>대구에 사는 개인이 직접 만들고 운영하는 사이트입니다. 아파트 시세를 볼 때 평균 가격만으로는 어떤 단지가 거래됐는지에 따라 숫자가 흔들리는 점이 답답해서, 같은 단지·같은 면적끼리 비교하는 지표를 직접 계산해 공개하고 있습니다. 숫자의 계산 기준과 한계는 이 페이지에 모두 적어 두었고, 원본 데이터 출처도 함께 밝힙니다.</p>
<h2>상승·보합·하락 판정</h2>
<ul><li>같은 단지·같은 전용면적 거래끼리만 비교한 <b>동일단지 가격지수</b>를 씁니다. 비싼 단지가 많이 팔린 달에
평균이 오르는 착시를 걷어 내기 위해서입니다.</li>
<li>최근 3개월 평균 지수가 직전 3개월보다 1% 넘게 오르면 상승, 1% 넘게 내리면 하락, 그 사이면 보합입니다.</li>
<li>거래가 적은 곳은 판단을 보류합니다.</li></ul>
<h2>실거래가 순위</h2>
<ul><li>최근 30일 계약 거래 중 단지별 가장 비싼 1건을 골라 순위를 매깁니다. 해제 거래와 직거래는 뺍니다.</li>
<li>실거래는 계약 후 30일 안에 신고되므로 최근 며칠 거래는 이후에 더 들어올 수 있습니다.</li></ul>
<h2>많이 오른 아파트</h2>
<ul><li>같은 단지·같은 면적의 최근 3개월 중위 거래가를 1년 전 같은 3개월 중위 거래가와 비교합니다.</li>
<li>두 시점 모두 2건 이상 거래된 곳만 셉니다. 거래가 적으면 층·향 차이로 변동률이 크게 나올 수 있습니다.</li></ul>
<h2>월별 통계</h2>
<ul><li>계약월 기준입니다. 거래량은 해제 거래를 뺀 전체 매매 신고 건수(직거래 포함), 중위 거래가·평당가는 직거래를
뺀 거래로 계산합니다.</li>
<li>계약 후 30일 안에 신고하므로 이번 달은 '집계 중', 신고기한이 남은 지난달은 '잠정'으로 표시합니다.</li>
<li>월별 요약 문장은 표의 숫자를 그대로 문장으로 옮긴 것이며, 인용할 때 자료 출처와 집계일을 함께 적어 주세요.</li></ul>
<h2>오늘 공개된 거래</h2>
<ul><li>실거래가 자료에는 신고일이 없어, 매일 새벽 갱신 때 전날 갱신에 없던 거래(최근 2개월 계약분)를 새로 공개된
거래로 셉니다. 해제 거래는 뺍니다.</li></ul>
<h2>이 자료로 알 수 없는 것</h2>
<ul><li>호가·매물 수, 전세가, 동·층·향별 선호, 급매 여부</li><li>미래 가격. 이 자료는 과거 계약 기록입니다.</li></ul>
<h2>데이터 출처</h2>
<ul><li>실거래가: 국토교통부 아파트 매매 실거래가 상세 자료(공공데이터포털)</li>
<li>미분양·아파트 준공: 국토교통부, 인구 이동: 국가데이터처 (KOSIS 공유서비스)</li>
<li>행정구역 경계: 통계청 SGIS, vuski/admdongkor 가공 (CC BY 4.0)</li></ul>
<h2 id="contact">문의</h2>
<p>데이터 오류 제보, 계산 기준에 대한 질문, 제안은 이메일 <a href="mailto:jinkypia@gmail.com">jinkypia@gmail.com</a>으로 보내 주세요. GitHub를 쓰시는 분은 <a href="https://github.com/mapcityne/daegu-apt-dashboard/issues">GitHub 이슈</a>로 남겨 주셔도 됩니다.</p>"""

REPORT_2026_11 = """<h1>2026년 11월 아파트 시장 리포트: 거래는 줄고, 가격은 수도권만 올랐다</h1>
<p class="stamp">2026년 12월 13일 집계 · 국토교통부 아파트 매매 실거래가 신고 자료 기준(11월분은 신고기한 전 잠정치)</p>
<h2>한 줄 요약</h2>
<p>2026년 11월 전국 아파트 매매 거래는 32,360건으로 전월보다 21.5%, 1년 전 같은 달보다 25.7% 줄었습니다. 그런데 같은 단지·같은 면적끼리 비교한 가격지수는 1년 전보다 5.5% 올랐습니다. 거래가 줄었는데 가격은 오른 셈인데, 이 상승은 사실상 서울과 경기가 만든 숫자입니다.</p>
<h2>수도권과 지방의 온도 차</h2>
<p>시도별 가격지수 1년 변동을 보면 서울 +14.5%, 경기 +11.5%로 두 자릿수 상승인 반면, 나머지 시도는 대부분 -2%에서 +2% 사이에 머물렀습니다. 부산 +0.2%, 대구 +0.2%, 경북 +0.1%로 지방 대도시는 사실상 보합이었고, 충남 -1.7%, 강원 -1.3%, 제주 -1.4%는 오히려 내렸습니다. 전국 평균 +5.5%라는 숫자만 보면 전국 집값이 오르는 것 같지만, 실제로는 수도권 두 곳이 평균을 끌어올린 구조입니다.</p>
<h2>거래량 감소를 어떻게 봐야 하나</h2>
<p>11월 거래량 감소는 계절 요인도 있습니다. 다만 전년 동월 대비로도 -25.7%라 계절만으로 설명되지는 않습니다. 흥미로운 점은 거래가 가장 많이 늘어난 곳이 경기 성남 분당구(+243%), 중원구(+211%), 안양 동안구(+117%), 서울 강동구(+98%)처럼 수도권 핵심지라는 것입니다. 살 사람은 수도권 핵심지로 몰리고, 그 외 지역은 거래 자체가 마르는 양극화가 거래량에서도 확인됩니다.</p>
<h2>대구에서 보는 11월</h2>
<p>이 사이트 운영자가 사는 대구는 11월 거래 1,315건으로 전년 동월보다 53% 줄었고, 가격지수는 1년 +0.2%로 보합입니다. 달서구 거래는 289건으로 전년보다 62% 줄었습니다. 대구처럼 거래가 크게 줄어든 지역에서는 중위 거래가 같은 평균 지표가 몇 건의 거래에 흔들리기 쉬워서, 이 사이트는 같은 단지·같은 면적 비교 지수를 함께 보여 줍니다. 대구 숫자를 볼 때는 가격보다 거래량이 먼저 회복되는지를 보는 편이 현실적이라고 생각합니다.</p>
<h2>이 리포트를 읽을 때 주의할 점</h2>
<ul><li>11월분은 신고기한(계약 후 30일)이 남아 있어 거래량이 더 늘어날 수 있는 잠정치입니다.</li><li>가격지수는 같은 단지·같은 면적 거래끼리만 비교한 자체 계산 지표로, 공식 지수와 다를 수 있습니다.</li><li>과거 계약 기록의 정리이며, 가격 예측이나 투자 권유가 아닙니다.</li></ul>
<p>원본 숫자는 <a href="stats.html">월간 통계</a>에서, 계산 기준은 <a href="about.html">기준 안내</a>에서 확인할 수 있습니다.</p>"""

# 월간 시장 리포트 목록(최신이 앞). 첫 화면·월간 통계에서 최신 리포트로 링크하고, 리포트 페이지엔 Article 구조화 데이터를 단다.
REPORTS = [("report-2026-11.html", "2026년 11월 아파트 시장 리포트: 거래는 줄고, 가격은 수도권만 올랐다", "2026-12-13")]
REPORT_META = {h: (t, d) for h, t, d in REPORTS}


def latest_report_card(up=""):
    """최신 월간 리포트로 가는 짧은 안내(본문 흐름 안의 일반 링크)."""
    if not REPORTS:
        return ""
    h, t, d = REPORTS[0]
    return (f'<div class="card report-link"><p class="rl-k">월간 시장 리포트 · {d.replace("-", ".")}</p>'
            f'<p class="rl-t"><a href="{up}{h}">{e(t)}</a></p>'
            '<p class="rl-s">그달 실거래가 숫자가 무엇을 말하는지 운영자가 직접 해석해 정리한 글입니다. '
            f'<a href="{up}reports.html">지난 리포트 보기</a></p></div>')


REPORTS_INDEX = """<h1>월간 시장 리포트</h1>
<p>매달 실거래가 집계가 끝나면, 숫자를 나열하는 데서 그치지 않고 그달 시장이 어떻게 움직였는지 운영자가 직접 해석해 정리합니다.</p>
<ul><li><a href="report-2026-11.html">2026년 11월 아파트 시장 리포트: 거래는 줄고, 가격은 수도권만 올랐다</a> (2026년 12월 13일)</li></ul>"""

GA_NOTE = """<h2>방문 통계</h2>
<ul><li>사이트 개선을 위해 Google 애널리틱스로 방문 수, 본 페이지, 유입 경로, 기기 종류 같은 통계를 수집합니다.
개인을 식별하는 정보는 수집하지 않으며, 운영자는 집계된 통계만 봅니다.</li>
<li>Google 애널리틱스는 쿠키를 사용하며, <a href="https://tools.google.com/dlpage/gaoptout">차단 부가기능</a>이나
브라우저의 쿠키 거부로 수집을 막을 수 있습니다.</li></ul>
"""

TRACKER_NOTE = """<h2>접속 기록 수집</h2>
<ul><li>수집 항목: 접속 IP 주소, 접속 일시, 본 페이지 주소와 들어온 주소(리퍼러), 사이트 안에서 누른 메뉴·링크(이름과 이동한 주소),
IP 주소로 추정한 대략적 위치(국가·시도·시군구 수준)와 통신사, 브라우저 정보(User-Agent: 기기 종류·운영체제·브라우저), 화면·창 크기, 언어, 시간대</li>
<li>수집 방법: 페이지를 열거나 사이트 안 링크를 누를 때 자동으로 기록됩니다. 쿠키나 기기 식별자는 사용하지 않습니다.</li>
<li>이용 목적: 부정 이용·과도한 접속 확인과 차단, 많이 찾는 메뉴를 파악해 사이트를 개선하는 데에만 씁니다.</li>
<li>보관 기간: 수집일로부터 1년이 지나면 자동으로 삭제합니다.</li>
<li>제3자 제공·외부 위탁: 없습니다. 기록은 운영자가 관리하는 서버(Cloudflare 데이터센터)에 저장되며 운영자만 볼 수 있습니다.</li></ul>
"""

PRIVACY = """<h1>개인정보처리방침</h1>
<p>실거래가 리포트(이하 '사이트')는 이용자의 개인정보를 직접 수집하지 않습니다. 회원 가입, 로그인, 게시판, 문의 양식이 없습니다.</p>
<h2>쿠키와 광고</h2>
<ul><li>사이트에는 Google AdSense, 카카오 애드핏, 쿠팡 파트너스 광고가 표시될 수 있습니다.</li>
<li>Google을 포함한 제3자 광고 사업자는 쿠키를 사용해 이용자의 이 사이트 및 다른 사이트 방문 기록을 바탕으로
광고를 게재할 수 있습니다.</li>
<li>Google의 광고 쿠키 사용은 <a href="https://adssettings.google.com">광고 설정</a>에서 해제할 수 있고,
자세한 내용은 <a href="https://policies.google.com/technologies/ads">Google 광고 정책</a>에서 볼 수 있습니다.</li>
<li>쿠팡 파트너스 배너를 통해 구매가 이루어지면 사이트 운영자는 일정액의 수수료를 받습니다.</li>
<li>브라우저 설정에서 쿠키 저장을 거부할 수 있습니다.</li></ul>
<h2>접속 기록</h2>
<p>사이트는 GitHub Pages에서 제공되며, 호스팅 사업자가 보안과 운영을 위해 접속 기록(IP 주소 등)을 처리할 수 있습니다.</p>
<h2>문의</h2>
<p>사이트 관련 문의는 이메일 <a href="mailto:jinkypia@gmail.com">jinkypia@gmail.com</a> 또는 <a href="https://github.com/mapcityne/daegu-apt-dashboard/issues">GitHub 이슈</a>로 남겨 주세요.</p>
<p>시행일: 2026년 11월 23일</p>"""

if __name__ == "__main__":
    main()
