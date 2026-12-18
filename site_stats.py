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
