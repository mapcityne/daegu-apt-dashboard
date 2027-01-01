"""정적 사이트용 통계: 월별 통계(기사 인용용)와 '오늘 새로 공개된 거래'.

오늘 공개 거래는 실거래가 API에 신고일이 없어서, 전날 빌드 때 본 거래 목록(해시)과 비교해
이번 갱신에서 처음 나타난 거래를 '새로 공개된 거래'로 본다. 목록은 SEEN_DIR(기본 data/seen)에
날짜별로 저장하고, GitHub Actions 캐시로 다음 빌드에 넘긴다.
"""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

KEY_COLS = ["단지키", "계약일자", "거래금액", "전용면적", "층"]
KEEP_SNAPSHOTS = 4
KEEP_LOG_DAYS = 60


# ───────────────────────── 오늘 공개 거래 ─────────────────────────
def trade_hash(t: pd.DataFrame) -> np.ndarray:
    """같은 단지·계약일·금액·면적·층 거래가 여러 건이어도 구분되도록 순번을 붙여 해시한다."""
    k = t[KEY_COLS].copy()
    k["계약일자"] = pd.to_datetime(k["계약일자"]).dt.strftime("%Y%m%d")
    k["층"] = k["층"].fillna(-99).astype(int)
    k["전용면적"] = (k["전용면적"].astype(float) * 100).round().astype(int)
    k["n"] = k.groupby(list(k.columns)).cumcount()
    return pd.util.hash_pandas_object(k, index=False).to_numpy(np.uint64)


class Fresh:
    """전날 스냅샷과 비교해 새로 공개된 거래를 찾는다."""

    def __init__(self, today: str, seen_dir: str | None = None):
        self.dir = Path(seen_dir or os.environ.get("SEEN_DIR", "data/seen"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.today = today
        prev = sorted(p for p in self.dir.glob("seen_*.npy") if p.stem[5:] < today)
        self.base_date = prev[-1].stem[5:] if prev else None
        self.base = np.load(prev[-1]) if prev else None
        self.current = []
        self.recent = {}
        self.log_path = self.dir / "log.json"
        try:
            self.log = json.loads(self.log_path.read_text(encoding="utf-8"))
        except Exception:
            self.log = {}

    @property
    def ready(self):
        return self.base is not None

    def pick(self, t_raw: pd.DataFrame, last: pd.Timestamp) -> pd.DataFrame:
        """t_raw: 해당 시도 전체 거래(enrich 후). 새로 공개된 거래 행을 돌려준다(해제 포함 여부 그대로)."""
        # 수집기는 최근 2개월(이번 달·지난달)을 매일 다시 받는다. 그보다 오래된 달은 주 1회 재수집이라
        # 정정분이 '새 거래'로 섞이지 않도록 비교 범위를 최근 2개월로 한정한다.
        start = last.to_period("M").to_timestamp() - pd.DateOffset(months=1)
        w = t_raw[t_raw["계약일자"] >= start]
        h = trade_hash(w)
        self.current.append(h)
        if not self.ready:
            return w.iloc[0:0]
        return w[~np.isin(h, self.base)]

    def save(self, counts: dict):
        np.save(self.dir / f"seen_{self.today}.npy", np.unique(np.concatenate(self.current)) if self.current
                else np.array([], np.uint64))
        for p in sorted(self.dir.glob("seen_*.npy"))[:-KEEP_SNAPSHOTS]:
            p.unlink()
        if self.ready:
            self.log[self.today] = counts
        self.log = dict(sorted(self.log.items())[-KEEP_LOG_DAYS:])
        self.log_path.write_text(json.dumps(self.log, ensure_ascii=False), encoding="utf-8")


# ───────────────────────── 월별 통계 ─────────────────────────
def month_status(m: pd.Timestamp, last: pd.Timestamp) -> str:
    """실거래는 계약 후 30일 안에 신고하므로, 기한이 지나지 않은 달은 숫자가 더 늘 수 있다."""
    end = m + pd.offsets.MonthEnd(0)
    if last <= end:
        return "집계 중"
    if last <= end + pd.Timedelta(days=30):
        return "잠정"
    return ""


def monthly(t_all: pd.DataFrame, t_price: pd.DataFrame, idx: pd.Series, last: pd.Timestamp, n=13):
    """월별 거래량(해제 제외, 직거래 포함)·중위 거래가·중위 평당가(직거래 제외)·가격지수."""
    cnt = t_all.groupby("계약월").size()
    med = t_price.groupby("계약월")["거래금액_억"].median()
    ppy = t_price.groupby("계약월")["평당가"].median()
    months = pd.date_range(end=last.to_period("M").to_timestamp(), periods=n + 12, freq="MS")
    d = pd.DataFrame(index=months)
    d["거래량"] = cnt.reindex(months)
    d["중위가"] = med.reindex(months)
    d["평당가"] = ppy.reindex(months)
    d["지수"] = idx.reindex(months) if idx is not None else np.nan
    d["거래량_전월"] = d["거래량"].pct_change(fill_method=None) * 100
    d["거래량_전년"] = (d["거래량"] / d["거래량"].shift(12) - 1) * 100
    d["지수_전월"] = d["지수"].pct_change(fill_method=None) * 100
    d["지수_전년"] = (d["지수"] / d["지수"].shift(12) - 1) * 100
    d["중위가_전년"] = (d["중위가"] / d["중위가"].shift(12) - 1) * 100
    d["상태"] = [month_status(m, last) for m in d.index]
    return d.iloc[-n:]


# ───────────────────────── 단지 페이지: 층별 시세 ─────────────────────────
FLOOR_BANDS = [(1, 5, "1~5층"), (6, 10, "6~10층"), (11, 15, "11~15층"), (16, 20, "16~20층"),
               (21, 30, "21~30층"), (31, 999, "31층 이상")]
FLOOR_MIN = 3  # 층대 비교 문장에 넣는 최소 거래 수


def floor_section(ma: pd.DataFrame, area, fmt, table, min_total=10) -> str:
    """대표 면적의 최근 1년 거래(해제·직거래 제외)를 층대로 묶어 거래 수·중위·최저·최고·최근 거래를 보여 준다.
    층 정보가 있는 거래가 min_total건 미만이거나, 거래 FLOOR_MIN건 이상인 층대가 2개 미만이면 그리지 않는다."""
    f = ma.dropna(subset=["층"])
    f = f[f["층"] >= 1]
    if len(f) < min_total:
        return ""
    rows, stat = [], []
    for lo, hi, lab in FLOOR_BANDS:
        b = f[(f["층"] >= lo) & (f["층"] <= hi)].sort_values("계약일자")
        if not len(b):
            continue
        lt = b.iloc[-1]
        med = b["거래금액_억"].median()
        rows.append((f"<b>{lab}</b>", f"{len(b):,}건", f"<b>{fmt(med)}</b>", fmt(b["거래금액_억"].min()),
                     fmt(b["거래금액_억"].max()),
                     f"{fmt(lt['거래금액_억'])} <span class='muted'>{lt['계약일자']:%y.%m.%d} {int(lt['층'])}층</span>"))
        stat.append((lab, len(b), med))
    ok = [s for s in stat if s[1] >= FLOOR_MIN]
    if len(ok) < 2:
        return ""
    most = max(stat, key=lambda s: s[1])
    top, low = max(ok, key=lambda s: s[2]), min(ok, key=lambda s: s[2])
    text = (f"전용 {area}㎡ 최근 1년 거래 {len(f):,}건 중 가장 많이 거래된 층대는 <b>{most[0]}</b>({most[1]:,}건)입니다. ")
    if top[2] == low[2]:
        text += f"거래 {FLOOR_MIN}건 이상인 층대끼리 보면 중위 거래가가 모두 {fmt(top[2])}으로 같습니다."
    else:
        text += (f"거래 {FLOOR_MIN}건 이상인 층대끼리 보면 중위 거래가는 {top[0]}이 <b>{fmt(top[2])}</b>으로 가장 높고 "
                 f"{low[0]}이 <b>{fmt(low[2])}</b>으로 가장 낮아 {top[2] - low[2]:,.2f}억"
                 f"({(top[2] / low[2] - 1) * 100:.1f}%) 차이가 납니다.")
    return (f"<h2 id='floor'>전용 {area}㎡ 층별 시세</h2><p class='sub'>가장 많이 거래된 면적의 최근 1년 거래(해제·직거래 "
            "제외)를 층대로 묶었습니다. 같은 층대라도 동·향·계약 시기에 따라 가격이 달라 단순 비교에는 한계가 있습니다.</p>"
            f"<p>{text}</p>" + table(["층대", "거래", "중위", "최저", "최고", "최근 거래"], rows))


# ───────────────────────── 시군구 페이지: 84㎡ 가격대별 단지 ─────────────────────────
PRICE_BANDS = [(0, 3, "3억 미만"), (3, 5, "3억~5억"), (5, 7, "5억~7억"), (7, 10, "7억~10억"),
               (10, 15, "10억~15억"), (15, 20, "15억~20억"), (20, np.inf, "20억 이상")]


def budget_section(q3: pd.DataFrame, name, last, fmt, table, link, lo=80, hi=86,
                   min_trades=2, min_cx=5, show=5) -> str:
    """최근 3개월 전용 84㎡ 안팎 거래가 min_trades건 이상인 단지를 단지별 중위 거래가로 가격대에 나눠
    가격대별 단지 수·비중과 거래가 많은 단지(최대 show곳)를 보여 준다.
    단지가 min_cx곳 미만이거나 가격대가 2개 미만이면 그리지 않는다. link(단지키, 단지명) → HTML."""
    g = q3[(q3["전용면적"] >= lo) & (q3["전용면적"] < hi)]
    if not len(g):
        return ""
    agg = g.groupby("단지키").agg(단지명=("단지명", "first"), 법정동=("법정동", "first"),
                                중위=("거래금액_억", "median"), 건수=("거래금액_억", "size"))
    agg = agg[agg["건수"] >= min_trades]
    if len(agg) < min_cx:
        return ""
    rows, stat = [], []
    for a, b, lab in PRICE_BANDS:
        s = agg[(agg["중위"] >= a) & (agg["중위"] < b)].sort_values(["건수", "중위"], ascending=False)
        if not len(s):
            continue
        ex = ", ".join(f"{link(k, r.단지명)} <span class='muted'>{fmt(r.중위)}</span>"
                       for k, r in s.head(show).iterrows())
        more = f" <span class='muted'>외 {len(s) - show}곳</span>" if len(s) > show else ""
        rows.append((f"<b>{lab}</b>", f"{len(s):,}곳", f"{len(s) / len(agg) * 100:.0f}%", ex + more))
        stat.append((lab, len(s), a, b))
    if len(stat) < 2:
        return ""
    most = max(stat, key=lambda x: x[1])
    under5 = int((agg["중위"] < 5).sum())
    over10 = int((agg["중위"] >= 10).sum())
    text = (f"최근 3개월 전용 84㎡ 안팎 거래가 {min_trades}건 이상인 단지 <b>{len(agg):,}곳</b> 가운데 단지별 중위 거래가가 "
            f"가장 많이 몰린 가격대는 <b>{most[0]}</b>({most[1]:,}곳, {most[1] / len(agg) * 100:.0f}%)입니다. "
            f"5억 미만 단지는 {under5:,}곳, 10억 이상 단지는 {over10:,}곳이고, 단지별 중위 거래가는 "
            f"{fmt(agg['중위'].min())}부터 {fmt(agg['중위'].max())}까지 걸쳐 있습니다.")
    return (f"<h2 id='budget'>{name} 84㎡ 가격대별 단지</h2><p class='sub'>계약일 "
            f"{last - pd.Timedelta(days=89):%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래(해제·직거래 제외) 중 전용 84㎡ 안팎"
            f"({lo}~{hi}㎡ 미만) 거래가 {min_trades}건 이상인 단지를 단지별 중위 거래가로 나눴습니다. 가격대마다 거래가 "
            f"많은 단지 {show}곳까지 적었고, 층·동·계약 시기에 따라 실제 거래가는 이 범위를 벗어날 수 있습니다.</p>"
            f"<p>{text}</p>" + table(["가격대", "단지 수", "비중", "거래 많은 단지(중위 거래가)"], rows))


# ───────────────────────── 시군구 페이지: 준공 연차별(신축·구축) 시세 ─────────────────────────
AGE_BANDS = [(0, 5, "준공 5년 이내"), (6, 10, "6~10년"), (11, 20, "11~20년"), (21, 30, "21~30년"),
             (31, 999, "30년 초과")]


def age_section(q3: pd.DataFrame, name, last, fmt, table, link, lo=80, hi=86,
                min_total=20, min_band=3, show=3) -> str:
    """최근 3개월 거래(해제·직거래 제외)를 '계약 연도 - 건축년도' 연차로 묶어 연차별 거래 수·단지 수·
    전용 3.3㎡당 중위가·84㎡ 안팎 중위가(3건 이상)와 거래 많은 단지를 보여 준다.
    거래가 min_total건 미만이거나 min_band건 이상인 연차가 2개 미만이면 그리지 않는다."""
    d = q3.dropna(subset=["건축년도"])
    if len(d) < min_total:
        return ""
    age = (d["계약일자"].dt.year - d["건축년도"].astype(float)).clip(lower=0)
    rows, stat = [], []
    for a, b, lab in AGE_BANDS:
        s = d[(age >= a) & (age <= b)]
        if len(s) < min_band:
            continue
        m84 = s[(s["전용면적"] >= lo) & (s["전용면적"] < hi)]["거래금액_억"]
        cx = s.groupby("단지키").agg(단지명=("단지명", "first"), 준공=("건축년도", "max"),
                                    건수=("거래금액", "size")).sort_values(["건수", "준공"], ascending=False)
        ex = ", ".join(f"{link(k, r.단지명)} <span class='muted'>{int(r.준공)}년·{r.건수}건</span>"
                       for k, r in cx.head(show).iterrows())
        more = f" <span class='muted'>외 {len(cx) - show}곳</span>" if len(cx) > show else ""
        py = float(s["평당가"].median())
        rows.append((f"<b>{lab}</b>", f"{len(s):,}건", f"{len(cx):,}곳", f"{py:,.0f}만원",
                     fmt(m84.median()) if len(m84) >= 3 else "-", ex + more))
        stat.append((lab, len(s), py, float(m84.median()) if len(m84) >= 3 else np.nan))
    if len(stat) < 2:
        return ""
    n = len(d)
    new = next((x for x in stat if x[0] == AGE_BANDS[0][2]), None)
    parts = []
    if new:
        parts.append(f"최근 3개월 거래 <b>{n:,}건</b> 가운데 준공 5년 이내 신축 거래는 <b>{new[1]:,}건</b>"
                     f"({new[1] / n * 100:.0f}%)입니다.")
    else:
        parts.append(f"최근 3개월 거래 <b>{n:,}건</b> 가운데 준공 5년 이내 신축 거래는 {min_band}건 미만이었습니다.")
    top = max(stat, key=lambda x: x[1])
    parts.append(f"거래가 가장 많았던 연차는 <b>{top[0]}</b>({top[1]:,}건, {top[1] / n * 100:.0f}%)입니다.")
    first, oldest = stat[0], stat[-1]
    if first is not oldest:
        r = first[2] / oldest[2]
        tail = ("비슷한 수준입니다." if abs(r - 1) < 0.1 else f"<b>{r:.1f}배</b> 차이가 납니다." if r > 1
                else f"오히려 {oldest[0]} 쪽이 {(1 / r - 1) * 100:.0f}% 높습니다.")
        parts.append(f"전용 3.3㎡당 중위 거래가는 {first[0]} {first[2]:,.0f}만원, {oldest[0]} {oldest[2]:,.0f}만원으로 "
                     + tail)
        if pd.notna(first[3]) and pd.notna(oldest[3]):
            parts.append(f"84㎡ 안팎 중위 거래가는 각각 {fmt(first[3])}, {fmt(oldest[3])}입니다.")
    return (f"<h2 id='age'>{name} 신축·구축 아파트 시세</h2><p class='sub'>계약일 "
            f"{last - pd.Timedelta(days=89):%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래(해제·직거래 제외)를 "
            "준공 연차(계약 연도 − 건축년도)로 묶었습니다. 84㎡ 안팎은 전용 "
            f"{lo}~{hi}㎡ 미만 거래가 3건 이상일 때만 적었고, 입지·면적·층이 다른 거래가 섞인 단순 비교입니다.</p>"
            f"<p>{' '.join(parts)}</p>"
            + table(["준공 연차", "거래", "단지 수", "3.3㎡당 중위", "84㎡ 중위", "거래 많은 단지"], rows))


# ───────────────────────── 단지 페이지: 최고가와 비교 ─────────────────────────
def peak_section(g: pd.DataFrame, gy: pd.DataFrame, main, last, fmt, table, min_area=5, show=6) -> str:
    """단지 페이지: 면적별 수집 기간 최고가(계약일·층)와 최근 3개월 중위 거래가를 견주고, 최근 3개월 동안
    그 전까지의 최고가를 넘은 거래(신고가) 수를 센다. g: 이 단지 전체 거래(해제·직거래 제외), gy: 최근 1년.
    최근 1년 거래가 있고 전체 거래가 min_area건 이상인 면적만 쓰며, 최근 3개월 거래 2건 이상인 면적이 없으면 그리지 않는다."""
    q0 = last - pd.Timedelta(days=89)
    areas = gy["면적타입"].value_counts()
    rows, stat = [], {}
    for a in areas.index[:show]:
        ag = g[g["면적타입"] == a].sort_values(["계약일자", "거래금액_억"])
        if len(ag) < min_area:
            continue
        pk = ag.loc[ag["거래금액_억"].idxmax()]
        prev = ag["거래금액_억"].cummax().shift(1)
        aq = ag[ag["계약일자"] > q0]
        new_hi = int((aq["거래금액_억"] > prev[aq.index]).sum()) if len(aq) else 0
        med = aq["거래금액_억"].median() if len(aq) >= 2 else np.nan
        ratio = med / pk["거래금액_억"] * 100 if pd.notna(med) else np.nan
        lt = ag.iloc[-1]
        fl = f" {int(pk['층'])}층" if pd.notna(pk["층"]) else ""
        rows.append((f"<b>{a}㎡</b>", f"<b>{fmt(pk['거래금액_억'])}</b> <span class='muted'>{pk['계약일자']:%y.%m.%d}{fl}</span>",
                     f"{fmt(lt['거래금액_억'])} <span class='muted'>{lt['계약일자']:%y.%m.%d}</span>",
                     f"{fmt(med)} <span class='muted'>{len(aq)}건</span>" if pd.notna(med) else "-",
                     f"{ratio:.0f}%" if pd.notna(ratio) else "-", f"{new_hi}건" if len(aq) else "-"))
        stat[a] = (pk, med, ratio, new_hi, len(aq))
    if not any(pd.notna(s[1]) for s in stat.values()):
        return ""
    a = main if main in stat and pd.notna(stat[main][1]) else next(x for x, s in stat.items() if pd.notna(s[1]))
    pk, med, ratio, new_hi, nq = stat[a]
    fl = f", {int(pk['층'])}층" if pd.notna(pk["층"]) else ""
    text = (f"전용 {a}㎡의 수집 기간 최고가는 <b>{fmt(pk['거래금액_억'])}</b>({pk['계약일자']:%Y.%m.%d}{fl})입니다. "
            f"최근 3개월 중위 거래가 {fmt(med)}({nq}건)은 이 최고가의 <b>{ratio:.0f}%</b> 수준이고, ")
    text += (f"최근 3개월 안에 그 전까지의 최고가를 넘은 거래가 <b>{new_hi}건</b> 있었습니다." if new_hi
             else "최근 3개월 동안 그 전까지의 최고가를 넘은 거래는 없었습니다.")
    n_new = sum(s[3] for s in stat.values())
    if len(stat) > 1:
        text += f" 표의 면적 {len(stat)}개를 합치면 최근 3개월 신고가 거래는 {n_new}건입니다."
    return (f"<h2 id='peak'>최고가와 비교</h2><p class='sub'>최고가는 2023년 12월 이후 수집 기간 안에서 같은 면적"
            "(전용 소수점 반올림) 최고 거래가이며, 그 이전 거래는 반영하지 않습니다. 해제·직거래는 뺐고, 최고가 대비는 "
            f"계약일 {q0:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 중위 거래가(2건 이상일 때) ÷ 최고가입니다. 층·동·향에 따라 "
            "같은 면적도 가격 차이가 큽니다.</p>"
            f"<p>{text}</p>" + table(["전용", "최고가(계약일·층)", "최근 거래", "3개월 중위", "최고가 대비", "3개월 신고가"], rows))


# ───────────────────────── 단지 페이지: 연도별 시세 ─────────────────────────
YEAR_MIN = 3  # 연도 중위가·전년 대비에 쓰는 최소 거래 수


def year_section(g: pd.DataFrame, main, start, last, fmt, table) -> str:
    """단지 페이지: 대표 면적의 계약 연도별 거래 수·중위·최저·최고 거래가와 전년 대비 중위가 변동.
    g: 이 단지 전체 거래(해제·직거래 제외). 수집이 1월부터 된 연도(start 이후)와 올해만 쓰고,
    대표 면적 거래가 YEAR_MIN건 이상인 연도가 2개 미만이면 그리지 않는다."""
    first = pd.Timestamp(start).to_period("M").to_timestamp()
    ma = g[g["면적타입"] == main]
    yrs = [y for y in sorted(ma["계약일자"].dt.year.unique())
           if pd.Timestamp(year=int(y), month=1, day=1) >= first or int(y) == last.year]
    stat = []
    for y in yrs:
        b = ma[ma["계약일자"].dt.year == y]["거래금액_억"]
        if len(b):
            stat.append((int(y), len(b), float(b.median()), float(b.min()), float(b.max()),
                         int((g["계약일자"].dt.year == y).sum())))
    ok = [s for s in stat if s[1] >= YEAR_MIN]
    if len(ok) < 2:
        return ""
    by_y = {s[0]: s for s in stat}
    rows = []
    for y, n, med, lo, hi, nall in sorted(stat, reverse=True):
        p = by_y.get(y - 1)
        c = (med / p[2] - 1) * 100 if p and p[1] >= YEAR_MIN and n >= YEAR_MIN else np.nan
        cls = "up" if pd.notna(c) and c > 0 else "down" if pd.notna(c) and c < 0 else ""
        lab = f"{y}년" + (f" <span class='muted'>(~{last:%m.%d})</span>" if y == last.year else "")
        rows.append((f"<b>{lab}</b>", f"{n:,}건", f"<b>{fmt(med)}</b>" if n >= YEAR_MIN else "-",
                     f'<span class="{cls}">{c:+.1f}%</span>' if pd.notna(c) else "-",
                     fmt(lo), fmt(hi), f"{nall:,}건"))
    path = " → ".join(f"{y}년 <b>{fmt(m)}</b>" for y, n, m, *_ in ok)
    text = f"전용 {main}㎡ 연간 중위 거래가는 {path}입니다."
    a, b = ok[0], ok[-1]
    d = (b[2] / a[2] - 1) * 100
    text += (f" {a[0]}년과 {b[0]}년 중위 거래가는 같습니다." if abs(d) < 0.05 else
             f" {b[0]}년 중위 거래가는 {a[0]}년보다 {abs(d):.1f}% {'높' if d > 0 else '낮'}습니다.")
    return (f"<h2 id='year'>전용 {main}㎡ 연도별 시세</h2><p class='sub'>가장 많이 거래된 면적의 계약 연도별 거래"
            f"(해제·직거래 제외)입니다. 수집이 {first:%Y년 %-m월}부터라 1월부터 다 모인 연도와 올해만 적었고, 올해는 "
            f"{last:%m.%d} 계약까지이며 최근 한 달은 신고기한 전이라 늘어날 수 있습니다. 중위·전년 대비는 거래 "
            f"{YEAR_MIN}건 이상일 때만 적었고, 층·동·향에 따라 같은 면적도 가격 차이가 큽니다.</p>"
            f"<p>{text}</p>" + table(["계약 연도", "거래", "중위", "전년 대비", "최저", "최고", "단지 전체 거래"], rows))



# ───────────────────────── 전국 3.3㎡당 시세 순위 페이지 ─────────────────────────
def _ro(w):
    """받침이 있으면 '으로', 없거나 ㄹ이면 '로'."""
    b = (ord(w[-1]) - 0xAC00) % 28 if "가" <= w[-1] <= "힣" else 0
    return "로" if b in (0, 8) else "으로"


def _ig(w):
    return "이" if "가" <= w[-1] <= "힣" and (ord(w[-1]) - 0xAC00) % 28 else "가"


def pyeong_page(d: pd.DataFrame, last, sido_short, nm, link_cx, table, subnav, e,
                min_sgg=30, min_cx=3, top_cx=50, show_sgg=50):
    """전국 최근 3개월 거래(해제·직거래 제외)의 전용 3.3㎡당 중위 거래가(만원)를 시도·시군구·단지별로 줄 세운다.
    d: 시군구코드·단지키·단지명·법정동·평당가·계약일자.
    기간 간 변동은 단지 구성 차이가 섞여 오해를 부르므로 넣지 않는다(변동은 시군구 페이지의 같은 단지 가격지수).
    돌려주는 값: ((광고 위 본문, 광고 아래 본문), 설명문) 또는 None."""
    now = d[(d["계약일자"] > last - pd.Timedelta(days=90)) & d["평당가"].notna()].copy()
    if len(now) < 1000:
        return None
    now["시도"] = now["시군구코드"].str[:2]
    man = lambda v: f"{v:,.0f}만원"  # noqa: E731
    nat_m = float(now["평당가"].median())

    # 시도별(거래 30건 이상)
    s = now.groupby("시도")["평당가"].agg(["median", "size"])
    srows = sorted([(c, short, float(s.loc[c, "median"]), int(s.loc[c, "size"]))
                    for c, short in sido_short.items() if c in s.index and s.loc[c, "size"] >= 30],
                   key=lambda r: -r[2])
    if len(srows) < 2:
        return None
    sido_tbl = table(["순위", "시도", "3.3㎡당 중위", "거래", "전국 대비"], [
        (i + 1, f'<a href="r/{c}.html">{e(short)}</a>', f"<b>{man(m)}</b>", f"{n:,}건", f"{m / nat_m:.2f}")
        for i, (c, short, m, n) in enumerate(srows)], "rank")

    # 시군구별(최근 3개월 거래 min_sgg건 이상)
    g = now.groupby("시군구코드").agg(m=("평당가", "median"), n=("평당가", "size"),
                                  q1=("평당가", lambda x: x.quantile(.25)), q3=("평당가", lambda x: x.quantile(.75)))
    g = g[g["n"] >= min_sgg].sort_values(["m", "n"], ascending=False)
    if len(g) < 10:
        return None
    sgg_rows = [(i + 1, f'<a href="r/{c}.html">{e(nm(c))}</a>', f"<b>{man(r.m)}</b>",
                 f"{r.q1:,.0f}~{r.q3:,.0f}만원", f"{int(r.n):,}건", f"{r.m / nat_m:.2f}")
                for i, (c, r) in enumerate(g.iterrows())]
    head = ["순위", "시군구", "3.3㎡당 중위", "가운데 절반 범위", "거래", "전국 대비"]
    sgg_tbl = table(head, sgg_rows[:show_sgg], "rank")
    if len(sgg_rows) > show_sgg:
        sgg_tbl += (f'<details class="as-table"><summary>나머지 {len(sgg_rows) - show_sgg}곳 보기</summary>'
                    + table(head, sgg_rows[show_sgg:], "rank") + "</details>")

    # 시도마다 3.3㎡당 중위가 가장 높은 시군구
    top_by_sido = []
    for c, short, m, n in srows:
        gi = g[g.index.str[:2] == c]
        if len(gi) >= 2:
            top_by_sido.append((f'<a href="r/{c}.html">{e(short)}</a>', f'<a href="r/{gi.index[0]}.html">{e(nm(gi.index[0]))}</a>',
                                f"<b>{man(gi.iloc[0].m)}</b>", f'<a href="r/{gi.index[-1]}.html">{e(nm(gi.index[-1]))}</a>',
                                man(gi.iloc[-1].m), f"{gi.iloc[0].m / gi.iloc[-1].m:.1f}배"))
    gap_tbl = table(["시도", "가장 높은 시군구", "3.3㎡당", "가장 낮은 시군구", "3.3㎡당", "차이"], top_by_sido) if top_by_sido else ""

    # 단지별(최근 3개월 거래 min_cx건 이상)
    cx = now.groupby("단지키").agg(단지명=("단지명", "first"), sgg=("시군구코드", "first"), 동=("법정동", "first"),
                                  m=("평당가", "median"), n=("평당가", "size"))
    cx = cx[cx["n"] >= min_cx].sort_values(["m", "n"], ascending=False)
    top = cx.head(top_cx)
    cx_rows = [(i + 1, link_cx(k, r.단지명), f'<a href="r/{r.sgg}.html">{e(nm(r.sgg))}</a> {e(r.동)}',
                f"<b>{man(r.m)}</b>", f"{int(r.n)}건") for i, (k, r) in enumerate(top.iterrows())]
    cx_tbl = table(["순위", "단지", "지역", "3.3㎡당 중위", "거래"], cx_rows, "rank")
    n_sgg = top["sgg"].map(nm).value_counts()

    # 요약 문단(실제 숫자)
    hi, lo = srows[0], srows[-1]
    t1, b1 = g.index[0], g.index[-1]
    over = int((g["m"] > nat_m).sum())
    lead = [f"최근 3개월 전국 아파트 거래 <b>{len(now):,}건</b>의 전용 3.3㎡당 중위 거래가는 <b>{man(nat_m)}</b>입니다.",
            f"시도 중에서는 {e(hi[1])}{_ig(hi[1])} {man(hi[2])}{_ro(man(hi[2]))} 가장 높고 {e(lo[1])}{_ig(lo[1])} "
            f"{man(lo[2])}{_ro(man(lo[2]))} 가장 낮아 {hi[2] / lo[2]:.1f}배 차이입니다.",
            f"거래 {min_sgg}건 이상 시군구 {len(g):,}곳 중 1위는 {e(nm(t1))}({man(g.iloc[0].m)}, 전국 중위의 "
            f"{g.iloc[0].m / nat_m:.1f}배), 가장 낮은 곳은 {e(nm(b1))}({man(g.iloc[-1].m)})이며, 전국 중위보다 높은 "
            f"시군구는 {over:,}곳입니다.",
            f"단지별로는 {e(nm(top.iloc[0].sgg))} {e(top.iloc[0].단지명)}({man(top.iloc[0].m)})이 가장 높고, 상위 "
            f"{len(top)}곳이 가장 많은 시군구는 {e(n_sgg.index[0])}({n_sgg.iloc[0]}곳)입니다."]
    desc = (f"{last:%Y.%m.%d}까지 최근 3개월 전국 아파트 전용 3.3㎡당(평당) 중위 거래가 {man(nat_m)}. "
            f"시도 1위 {hi[1]} {man(hi[2])}, 시군구 1위 {nm(t1)} {man(g.iloc[0].m)}. 시군구 {len(g)}곳 순위와 단지 순위 {len(top)}.")
    start = last - pd.Timedelta(days=89)
    upper = (subnav([("sido", "시도별"), ("sgg", "시군구 순위"), ("gap", "시도 안 격차") if gap_tbl else (None, None),
                     ("cx", "단지 순위")])
             + f'<p class="lead">계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 거래(해제·직거래 제외)의 '
             f'전용면적 3.3㎡당 거래가를 지역·단지별 중위값으로 모았습니다. {" ".join(lead)}</p>')
    lower = (f'<h2 id="sido">시도별 3.3㎡당 중위 거래가</h2><p class="sub">최근 3개월 거래 30건 이상인 시도입니다. '
             f'전국 대비는 전국 중위({man(nat_m)})를 1로 본 배수입니다.</p>' + sido_tbl
             + f'<h2 id="sgg">시군구 3.3㎡당 중위 거래가 순위</h2><p class="sub">최근 3개월 거래 {min_sgg}건 이상인 '
             f'시군구 {len(g):,}곳입니다. 가운데 절반 범위는 거래를 3.3㎡당 금액순으로 세웠을 때 하위 25%~상위 25% 사이 '
             '값입니다. 시군구를 누르면 같은 단지끼리 견준 가격 변동(가격지수)을 볼 수 있습니다.</p>' + sgg_tbl
             + (f'<h2 id="gap">시도 안 시군구 격차</h2><p class="sub">거래 {min_sgg}건 이상 시군구가 2곳 이상인 시도에서 '
                '3.3㎡당 중위 거래가가 가장 높은 곳과 가장 낮은 곳입니다.</p>' + gap_tbl if gap_tbl else "")
             + f'<h2 id="cx">3.3㎡당 중위 거래가가 높은 단지 {len(top)}</h2><p class="sub">최근 3개월 거래 {min_cx}건 이상 '
             f'단지 {len(cx):,}곳 중 상위 {len(top)}곳입니다.</p>' + cx_tbl)
    return (upper, lower), desc


def volume_page(d: pd.DataFrame, last, sido_short, nm, link_cx, table, subnav, e, eok,
                top_cx=50, top_up=30, min_up=10, bulk=10):
    """전국 거래가 많은 아파트 단지 순위(최근 3개월)와 1년 전보다 거래가 많이 늘어난 단지.
    d: 시군구코드·단지키·단지명·법정동·면적타입·거래금액_억·거래유형·계약일자(해제 제외, 최근 약 16개월).
    직거래와 같은 단지 하루 bulk건 이상 묶음 거래는 빼고 센다.
    증감 비교는 신고기한(계약 후 30일) 영향을 피하려고 최근 30일을 뺀 3개월과 1년 전 같은 3개월을 견준다.
    돌려주는 값: ((광고 위 본문, 광고 아래 본문), 설명문) 또는 None."""
    d = d[d["거래유형"] != "직거래"].copy()
    # 같은 단지에서 하루에 bulk건 이상 계약된 거래는 일괄 매각 등으로 보고 뺀다(순위가 한 번의 묶음 거래로 정해지지 않게)
    day_n = d.groupby(["단지키", "계약일자"])["단지명"].transform("size")
    d["묶음"] = day_n >= bulk
    d["시도"] = d["시군구코드"].str[:2]
    n_bulk = int(d.loc[d["계약일자"] > last - pd.Timedelta(days=90), "묶음"].sum())
    d = d[~d["묶음"]]
    now = d[d["계약일자"] > last - pd.Timedelta(days=90)]
    if len(now) < 1000:
        return None
    start = last - pd.Timedelta(days=89)

    # 단지별 최근 3개월 거래 수와 대표 면적(가장 많이 거래된 면적) 중위 거래가
    cnt = now.groupby("단지키").agg(단지명=("단지명", "first"), sgg=("시군구코드", "first"), 동=("법정동", "first"),
                                   n=("단지명", "size"))
    cnt = cnt.sort_values("n", ascending=False)
    top = cnt.head(top_cx)
    tq = now[now["단지키"].isin(top.index)]
    main = tq.groupby("단지키")["면적타입"].agg(lambda x: int(x.value_counts().idxmax()))
    med = tq.merge(main.rename("대표"), left_on="단지키", right_index=True)
    med = med[med["면적타입"] == med["대표"]].groupby("단지키")["거래금액_억"].agg(["median", "size"])
    rows = []
    for i, (k, r) in enumerate(top.iterrows()):
        m = med.loc[k] if k in med.index else None
        price = f"{eok(m['median'])} <span class='muted'>({int(m['size'])}건)</span>" if m is not None and m["size"] >= 3 else "-"
        rows.append((i + 1, link_cx(k, r.단지명), f'<a href="r/{r.sgg}.html">{e(nm(r.sgg))}</a> {e(r.동)}',
                     f"<b>{int(r.n):,}건</b>", f"{main[k]}㎡", price))
    cx_tbl = table(["순위", "단지", "지역", "3개월 거래", "대표 면적", "대표 면적 중위"], rows, "rank")

    # 시도별 거래 수와 거래 최다 단지
    srows = []
    for c, short in sido_short.items():
        s = now[now["시도"] == c]
        if len(s) < 30:
            continue
        cs = cnt[cnt["sgg"].str[:2] == c]
        k0 = cs.index[0]
        srows.append((c, short, len(s), k0, cs.iloc[0]))
    srows.sort(key=lambda x: -x[2])
    sido_tbl = table(["시도", "3개월 거래", "전국 중 비중", "거래가 가장 많은 단지", "거래"], [
        (f'<a href="r/{c}.html">{e(short)}</a>', f"{n:,}건", f"{n / len(now) * 100:.1f}%",
         f'{link_cx(k0, r0.단지명)} <span class="muted">{e(nm(r0.sgg))}</span>', f"{int(r0.n):,}건")
        for c, short, n, k0, r0 in srows])

    # 1년 전 같은 기간보다 거래가 늘어난 단지(최근 30일 제외)
    b_end = last - pd.Timedelta(days=30)
    b_start = b_end - pd.Timedelta(days=89)
    y_end, y_start = b_end - pd.DateOffset(years=1), b_start - pd.DateOffset(years=1)
    cur = d[(d["계약일자"] >= b_start) & (d["계약일자"] <= b_end)]
    old = d[(d["계약일자"] >= y_start) & (d["계약일자"] <= y_end)]
    up_tbl, up_line = "", ""
    if len(old) >= 1000 and len(cur) >= 1000:
        a = cur.groupby("단지키").agg(단지명=("단지명", "first"), sgg=("시군구코드", "first"), n=("단지명", "size"))
        a["o"] = old.groupby("단지키").size().reindex(a.index).fillna(0).astype(int)
        a = a[a["n"] >= min_up]
        a["inc"] = a["n"] - a["o"]
        ups = a[a["inc"] > 0].sort_values(["inc", "n"], ascending=False).head(top_up)
        if len(ups) >= 5:
            up_tbl = table(["순위", "단지", "지역", "1년 전", "최근", "증가"], [
                (i + 1, link_cx(k, r.단지명), f'<a href="r/{r.sgg}.html">{e(nm(r.sgg))}</a>', f"{int(r.o):,}건",
                 f"<b>{int(r.n):,}건</b>", f"+{int(r.inc):,}건" + (f" ({r.n / r.o:.1f}배)" if r.o >= 5 else ""))
                for i, (k, r) in enumerate(ups.iterrows())], "rank")
            n_more = int((a["inc"] > 0).sum())
            u0 = ups.iloc[0]
            chg = (len(cur) / len(old) - 1) * 100
            up_line = (f"{b_start:%Y.%m.%d}~{b_end:%Y.%m.%d} 전국 거래는 {len(cur):,}건으로 1년 전 같은 기간"
                       f"({len(old):,}건)보다 {abs(chg):.1f}% {'많았' if chg >= 0 else '적었'}고, 이 기간 {min_up}건 이상 "
                       f"거래된 단지 {len(a):,}곳 중 {n_more:,}곳은 1년 전보다 거래가 늘었습니다. 가장 많이 늘어난 곳은 "
                       f"{e(nm(u0.sgg))} {e(u0.단지명)}({int(u0.o):,}건→{int(u0.n):,}건)입니다.")

    # 요약 문단(실제 숫자)
    t0 = top.iloc[0]
    over = int((cnt["n"] >= 30).sum())
    top_share = top["n"].sum() / len(now) * 100
    n_sgg = top["sgg"].map(nm).value_counts()
    hi = srows[0]
    lead = [f"최근 3개월 전국 아파트 매매 거래는 <b>{len(now):,}건</b>(해제·직거래·하루 묶음 거래 제외), 거래된 단지는 "
            f"{len(cnt):,}곳입니다.",
            f"가장 많이 거래된 단지는 {e(nm(t0.sgg))} {e(t0.단지명)}(<b>{int(t0.n):,}건</b>)이고, 3개월에 30건 이상 거래된 "
            f"단지는 {over:,}곳, 상위 {len(top)}곳이 전국 거래의 {top_share:.1f}%를 차지합니다.",
            f"상위 {len(top)}곳이 가장 많은 시군구는 {e(n_sgg.index[0])}({n_sgg.iloc[0]}곳), 거래가 가장 많은 시도는 "
            f"{e(hi[1])}({hi[2]:,}건)입니다."]
    desc = (f"{last:%Y.%m.%d}까지 최근 3개월 전국 아파트 거래(직거래 제외) {len(now):,}건 중 거래가 많은 단지 순위 {len(top)}. "
            f"1위 {nm(t0.sgg)} {t0.단지명} {int(t0.n):,}건. 시도별 거래 최다 단지"
            + (", 1년 전보다 거래가 늘어난 단지." if up_tbl else "."))
    upper = (subnav([("cx", "거래 많은 단지"), ("sido", "시도별"), ("up", "거래 늘어난 단지") if up_tbl else (None, None)])
             + f'<p class="lead">계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월 아파트 매매 거래를 단지별로 셌습니다. '
             f'{" ".join(lead)}</p>')
    lower = (f'<h2 id="cx">거래가 많은 아파트 단지 {len(top)}</h2><p class="sub">최근 3개월 거래 수 순입니다. 해제·직거래와, '
             f'같은 단지에서 하루에 {bulk}건 이상 계약된 거래(일괄 매각 등, 이 기간 {n_bulk:,}건)는 뺐습니다. 대표 면적은 '
             '이 기간 가장 많이 거래된 전용면적이며, 중위 거래가는 그 면적 거래가 3건 이상일 때만 적었습니다. 세대 수가 많은 대단지일수록 거래도 많으므로, 거래 수는 인기나 가격 방향을 뜻하지 '
             '않습니다.</p>' + cx_tbl
             + '<h2 id="sido">시도별 거래와 거래 최다 단지</h2><p class="sub">최근 3개월 거래 30건 이상인 시도를 거래 수 '
             '순으로 놓았습니다.</p>' + sido_tbl
             + (f'<h2 id="up">1년 전보다 거래가 늘어난 단지 {top_up}</h2><p class="sub">최근 30일은 신고가 덜 들어와 '
                f'빼고, {b_start:%Y.%m.%d}~{b_end:%Y.%m.%d} 거래 수를 1년 전 같은 기간({y_start:%Y.%m.%d}~'
                f'{y_end:%Y.%m.%d})과 견줬습니다. 이 기간 {min_up}건 이상 거래된 단지 중 늘어난 건수 순이며, 신축 단지의 '
                f'입주 직후 거래처럼 1년 전엔 거래할 수 없던 경우도 포함됩니다. {up_line}</p>' + up_tbl if up_tbl else ""))
    return (upper, lower), desc


def change_page(pc: pd.DataFrame, last, sido_short, nm, link_cx, table, subnav, e, eok,
                min_sgg=30, min_list=3, top_n=30, show_sgg=15):
    """전국 같은 단지·같은 면적의 최근 3개월 vs 1년 전 같은 3개월 중위 거래가 비교: 오른 곳·내린 곳 분포.
    pc: 시도별 load_sido의 pc를 이은 것(최근·1년전 각 2건 이상). 시군구코드·평형키·단지명·면적타입·시군구·법정동·
    최근·1년전·최근_건수·1년전_건수·1년전대비.
    목록(많이 오른/내린 곳)은 거래 몇 건의 층·향 차이로 튀지 않게 두 시점 모두 min_list건 이상만.
    돌려주는 값: ((광고 위 본문, 광고 아래 본문), 설명문) 또는 None."""
    pc = pc.dropna(subset=["1년전대비"]).copy()
    if len(pc) < 500:
        return None
    pc["시도"] = pc["시군구코드"].str[:2]
    v = pc["1년전대비"]
    pc["up"], pc["dn"] = v >= 1, v <= -1
    n, up, dn = len(pc), int(pc["up"].sum()), int(pc["dn"].sum())
    med = float(v.median())
    pct = lambda a, b: f"{a / b * 100:.0f}%"  # noqa: E731

    def agg(g):
        return g.agg(n=("1년전대비", "size"), up=("up", "sum"), dn=("dn", "sum"), m=("1년전대비", "median"))

    # 시도별
    s = agg(pc.groupby("시도"))
    srows = sorted([(c, short, s.loc[c]) for c, short in sido_short.items() if c in s.index and s.loc[c, "n"] >= 20],
                   key=lambda r: -r[2]["m"])
    if len(srows) < 2:
        return None
    sido_tbl = table(["시도", "비교한 곳", "1% 넘게 오른 곳", "1% 넘게 내린 곳", "변동률 중위값"], [
        (f'<a href="r/{c}.html">{e(short)}</a>', f"{int(r.n):,}", f"{int(r.up):,} ({pct(r.up, r.n)})",
         f"{int(r.dn):,} ({pct(r.dn, r.n)})", f'<b class="{"up" if r.m >= 1 else "down" if r.m <= -1 else ""}">{r.m:+.1f}%</b>')
        for c, short, r in srows])
    rise_sd = [x for x in srows if x[2]["up"] > x[2]["dn"]]

    # 시군구별(비교 min_sgg곳 이상)
    g = agg(pc.groupby("시군구코드"))
    g = g[g["n"] >= min_sgg].sort_values("m", ascending=False)
    sgg_html, sgg_line = "", ""
    if len(g) >= 10:
        def sgg_tbl(sub):
            return table(["시군구", "비교한 곳", "오른 곳 비중", "내린 곳 비중", "변동률 중위값"], [
                (f'<a href="r/{c}.html">{e(nm(c))}</a>', f"{int(r.n):,}", pct(r.up, r.n), pct(r.dn, r.n),
                 f'<b class="{"up" if r.m >= 1 else "down" if r.m <= -1 else ""}">{r.m:+.1f}%</b>')
                for c, r in sub.iterrows()])
        k = min(show_sgg, len(g) // 2)
        n_up_sgg = int((g["m"] >= 1).sum())
        n_dn_sgg = int((g["m"] <= -1).sum())
        sgg_line = (f"비교한 곳이 {min_sgg}곳 이상인 시군구 {len(g)}곳 중 변동률 중위값이 +1% 넘는 곳은 {n_up_sgg}곳, "
                    f"-1% 밑인 곳은 {n_dn_sgg}곳입니다. 가장 높은 곳은 {e(nm(g.index[0]))}({g['m'].iloc[0]:+.1f}%), "
                    f"가장 낮은 곳은 {e(nm(g.index[-1]))}({g['m'].iloc[-1]:+.1f}%)입니다.")
        sgg_html = (f'<h2 id="sgg">시군구별: 오른 곳·내린 곳</h2><p class="sub">{sgg_line}</p>'
                    f'<h3>변동률 중위값이 높은 시군구 {k}</h3>' + sgg_tbl(g.head(k))
                    + f'<h3>변동률 중위값이 낮은 시군구 {k}</h3>' + sgg_tbl(g.tail(k).iloc[::-1]))

    # 많이 오른·내린 단지(두 시점 모두 min_list건 이상)
    lst = pc[(pc["최근_건수"] >= min_list) & (pc["1년전_건수"] >= min_list)]

    def cx_tbl(sub, cls):
        return table(["순위", "단지", "변동", "최근", "1년 전", "지역"], [
            (i + 1, link_cx(r["평형키"].split("#")[0], r["단지명"]) + f" {e(str(r['면적타입']))}㎡",
             f'<b class="{cls}">{r["1년전대비"]:+.1f}%</b>',
             f"{eok(r['최근'])} <span class='muted'>({int(r['최근_건수'])}건)</span>",
             f"{eok(r['1년전'])} <span class='muted'>({int(r['1년전_건수'])}건)</span>",
             f'<a href="r/{r["시군구코드"]}.html">{e(nm(r["시군구코드"]))}</a> {e(str(r["법정동"]))}')
            for i, (_, r) in enumerate(sub.iterrows())], "rank")
    ups = lst[lst["up"]].nlargest(top_n, "1년전대비")
    dns = lst[lst["dn"]].nsmallest(top_n, "1년전대비")
    if len(ups) < 5 or len(dns) < 5:
        return None
    u0, d0 = ups.iloc[0], dns.iloc[0]
    hi, lo = srows[0], srows[-1]
    lead = [f"1년 전과 비교할 수 있는 전국 아파트 단지·면적 <b>{n:,}개</b> 중 1% 넘게 오른 곳은 <b>{up:,}개({pct(up, n)})</b>, "
            f"1% 넘게 내린 곳은 <b>{dn:,}개({pct(dn, n)})</b>, 거의 그대로(±1% 안)인 곳은 {n - up - dn:,}개이고, "
            f"변동률 중위값은 {med:+.1f}%입니다.",
            f"시도별 변동률 중위값은 {e(hi[1])}{_ig(hi[1])} {hi[2]['m']:+.1f}%로 가장 높고 {e(lo[1])}{_ig(lo[1])} "
            f"{lo[2]['m']:+.1f}%로 가장 낮으며, 오른 곳이 내린 곳보다 많은 시도는 {len(srows)}곳 중 {len(rise_sd)}곳입니다."]
    start = last - pd.Timedelta(days=89)
    desc = (f"{last:%Y.%m.%d}까지 최근 3개월 전국 아파트 단지·면적 {n:,}개를 1년 전과 비교하면 1% 넘게 오른 곳 {pct(up, n)}, "
            f"내린 곳 {pct(dn, n)}, 변동률 중위값 {med:+.1f}%. 시도·시군구별 오른 곳·내린 곳 비중, "
            f"1년 전보다 많이 오른 아파트·많이 내린 아파트 순위 {top_n}.")
    upper = (subnav([("sido", "시도별"), ("sgg", "시군구별") if sgg_html else (None, None), ("up", "많이 오른 아파트"),
                     ("down", "많이 내린 아파트")])
             + f'<p class="lead">계약일 {start:%Y.%m.%d}~{last:%Y.%m.%d} 최근 3개월과 1년 전 같은 3개월의 중위 거래가를 '
             f'같은 단지·같은 전용면적끼리 견줬습니다(두 시점 모두 거래 2건 이상, 해제·직거래 제외). {" ".join(lead)}</p>')
    lower = (f'<h2 id="sido">시도별: 오른 곳·내린 곳</h2><p class="sub">비교한 단지·면적이 20개 이상인 시도를 변동률 '
             '중위값 순으로 놓았습니다. 중위값은 비교한 곳의 변동률을 줄 세웠을 때 가운데 값입니다. 시도 페이지의 가격지수와는 '
             '계산 방식이 달라 숫자가 다를 수 있습니다.</p>' + sido_tbl + sgg_html
             + f'<h2 id="up">1년 전보다 많이 오른 아파트 {len(ups)}</h2><p class="sub">순위의 흔들림을 줄이려고 두 시점 모두 '
             f'거래가 {min_list}건 이상인 곳만 넣었습니다. 1위는 {e(nm(u0["시군구코드"]))} {e(u0["단지명"])} '
             f'{e(str(u0["면적타입"]))}㎡({eok(u0["1년전"])} → {eok(u0["최근"])}, {u0["1년전대비"]:+.1f}%)입니다.</p>'
             + cx_tbl(ups, "up")
             + f'<h2 id="down">1년 전보다 많이 내린 아파트 {len(dns)}</h2><p class="sub">같은 기준입니다. 가장 많이 내린 곳은 '
             f'{e(nm(d0["시군구코드"]))} {e(d0["단지명"])} {e(str(d0["면적타입"]))}㎡({eok(d0["1년전"])} → '
             f'{eok(d0["최근"])}, {d0["1년전대비"]:+.1f}%)입니다. 거래 몇 건의 중위값이라 층·향·수리 상태 차이로 크게 '
             '움직일 수 있습니다.</p>' + cx_tbl(dns, "down"))
    return (upper, lower), desc
