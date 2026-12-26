"""정책 판단용 보조 지수 (개선안 2·3순위).

1) 가치가중 지수: 같은 단지·면적 비교는 그대로, 비싼 집의 변동이 그 가격만큼 크게 반영되게(자산가치 기준).
2) 가격대별 지수: 단지·면적의 중위가로 지역 안에서 저가·중가·고가 3분위로 나눠 따로 계산.
3) 반복매매 지수: 같은 단지·면적·층그룹의 연속된 두 거래를 한 쌍으로, 부동산원 실거래가격지수와 같은 반복매매모형.
   Case-Shiller처럼 두 거래 사이가 길수록 오차가 커지는 만큼 가중을 낮춘다(3단계 간격 가중).
4) 기간 변동: 월 대 월, 3개월 점 대 점과 연율 환산, 12개월.
5) 신고 지연: 매일 새로 공개된 거래의 '계약 후 공개까지 걸린 날'을 쌓아, 최근 계약의 신고 완료율을 추정.
6) 계절조정 거래량(시범): STL로 월별 거래량의 계절 성분을 뺀다. 자료가 3년이라 시범.
7) 선행성 검증: 두 지표의 월별 변동 상관을 시차별로.
"""
from pathlib import Path

import numpy as np
import pandas as pd

MIN_MONTH_N = 20


def _fe_index(lp, kcode, mcode, nmonth, w=None, iters=30):
    """로그가격 = 평형 고정효과 + 월 효과 (가중 교대 평균). 첫 달 = 0."""
    w = np.ones(len(lp)) if w is None else w
    m = np.zeros(nmonth)
    wk = np.bincount(kcode, w)
    wm = np.bincount(mcode, w, minlength=nmonth)
    for _ in range(iters):
        fe = np.bincount(kcode, w * (lp - m[mcode])) / np.maximum(wk, 1e-12)
        m = np.bincount(mcode, w * (lp - fe[kcode]), minlength=nmonth) / np.maximum(wm, 1e-12)
    return m - m[0]


def _prep(d):
    d = d[["평형키", "계약월", "거래금액", "층"]].dropna(subset=["거래금액"])
    cnt = d.groupby("계약월").size()
    d = d[d["계약월"].isin(cnt[cnt >= MIN_MONTH_N].index)]
    return d[d.groupby("평형키")["평형키"].transform("size") >= 2]


def weighted_indices(df):
    """→ DataFrame(index=월, 컬럼: 가치가중, 저가, 중가, 고가) 첫 달 = 100."""
    d = _prep(df)
    if d["계약월"].nunique() < 3:
        return pd.DataFrame()
    lp = np.log(d["거래금액"].to_numpy(float))
    mcode, months = pd.factorize(d["계약월"], sort=True)
    kcode, keys = pd.factorize(d["평형키"])
    med = pd.Series(lp).groupby(kcode).median().to_numpy()  # 평형별 대표 가격(로그)
    out = pd.DataFrame(index=pd.DatetimeIndex(months, name="계약월"))
    out["가치가중"] = np.exp(_fe_index(lp, kcode, mcode, len(months), w=np.exp(med[kcode]))) * 100
    q1, q2 = np.quantile(med, [1 / 3, 2 / 3])
    tier = np.where(med <= q1, 0, np.where(med <= q2, 1, 2))
    for t, nm in enumerate(["저가", "중가", "고가"]):
        sel = tier[kcode] == t
        if sel.sum() < 200:
            continue
        kc, _ = pd.factorize(kcode[sel])
        mc = mcode[sel]
        ok = np.bincount(mc, minlength=len(months)) >= 10
        m = _fe_index(lp[sel], kc, mc, len(months))
        s = pd.Series(np.exp(m) * 100, index=out.index)
        out[nm] = s.where(ok)
    return out


def repeat_sales(df):
    """반복매매 지수(간격 가중). 같은 평형키·층그룹(1~2층 / 3층 이상)의 연속 거래쌍. → Series(월→지수, 첫 달 100)."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.linalg import lsqr
    d = _prep(df).copy()
    d["층그룹"] = np.where(d["층"].fillna(10) <= 2, "L", "H")
    d["unit"] = d["평형키"] + "|" + d["층그룹"]
    d = d.sort_values(["unit", "계약월"])
    mcode, months = pd.factorize(d["계약월"], sort=True)
    d["m"] = mcode
    d["lp"] = np.log(d["거래금액"].to_numpy(float))
    prev = d.groupby("unit")[["m", "lp"]].shift()
    pr = d.assign(m0=prev["m"], lp0=prev["lp"]).dropna(subset=["m0"])
    pr = pr[pr["m"] > pr["m0"]]
    if len(pr) < 500 or len(months) < 3:
        return pd.Series(dtype=float)
    y = (pr["lp"] - pr["lp0"]).to_numpy()
    t0, t1 = pr["m0"].to_numpy(int), pr["m"].to_numpy(int)
    n, T = len(y), len(months)
    # 첫 달을 기준(0)으로 두고 1..T-1 열만 추정
    rows = np.concatenate([np.arange(n), np.arange(n)])
    cols = np.concatenate([t1, t0]) - 1
    vals = np.concatenate([np.ones(n), -np.ones(n)])
    keep = cols >= 0
    X = csr_matrix((vals[keep], (rows[keep], cols[keep])), shape=(n, T - 1))
    b = lsqr(X, y, atol=1e-10, btol=1e-10)[0]
    # 2단계: 잔차 제곱을 거래 간격에 회귀 → 3단계: 그 역수로 가중
    res2 = (y - X @ b) ** 2
    gap = (t1 - t0).astype(float)
    A = np.vstack([np.ones(n), gap]).T
    coef = np.linalg.lstsq(A, res2, rcond=None)[0]
    var = np.clip(A @ coef, np.percentile(res2, 5) + 1e-6, None)
    sw = 1 / np.sqrt(var)
    Xw = csr_matrix(X.multiply(sw[:, None]))
    b = lsqr(Xw, y * sw, atol=1e-10, btol=1e-10)[0]
    return pd.Series(np.exp(np.concatenate([[0], b])) * 100, index=pd.DatetimeIndex(months, name="계약월"))


def changes(s, ref):
    """월 대 월, 3개월 점 대 점(+연율), 12개월. s: 월→지수."""
    s = s.dropna()
    if ref not in s.index:
        return {}

    def back(k):
        t = ref - pd.DateOffset(months=k)
        return (s[ref] / s[t] - 1) * 100 if t in s.index else np.nan
    m3 = back(3)
    return {"1개월": back(1), "3개월": m3, "3개월연율": ((1 + m3 / 100) ** 4 - 1) * 100 if pd.notna(m3) else np.nan,
            "1년": back(12)}


# ───────────────────────── 신고 지연 ─────────────────────────
def log_lags(seen_dir, today, new_trades):
    """오늘 새로 공개된 거래의 '공개일 − 계약일'을 쌓아 둔다(data/seen/lag_log.parquet)."""
    if new_trades is None or not len(new_trades):
        return
    f = Path(seen_dir) / "lag_log.parquet"
    lag = (pd.Timestamp(today) - pd.to_datetime(new_trades["계약일자"])).dt.days
    cur = pd.DataFrame({"공개일": pd.Timestamp(today), "지연일": lag.clip(lower=0, upper=400)})
    cur = cur.groupby(["공개일", "지연일"]).size().rename("건수").reset_index()
    if f.exists():
        old = pd.read_parquet(f)
        old = old[old["공개일"] != pd.Timestamp(today)]
        cur = pd.concat([old, cur])
    cur = cur[cur["공개일"] > pd.Timestamp(today) - pd.Timedelta(days=400)]
    f.parent.mkdir(parents=True, exist_ok=True)
    cur.to_parquet(f, index=False)


def completion_curve(seen_dir):
    """→ (지연일→누적 신고 비율 Series, 쌓인 날 수). 한 해 넘게 늦은 신고는 무시."""
    f = Path(seen_dir) / "lag_log.parquet"
    if not f.exists():
        return None, 0
    g = pd.read_parquet(f)
    days = g["공개일"].nunique()
    h = g[g["지연일"] <= 120].groupby("지연일")["건수"].sum().reindex(range(121), fill_value=0)
    if h.sum() < 500:
        return None, days
    return h.cumsum() / h.sum(), days


def window_completion(curve, days):
    """최근 days일 계약(계약일이 균등하다고 보고)의 평균 신고 완료율."""
    if curve is None:
        return np.nan
    return float(np.mean([curve.get(k, 1.0) for k in range(days)]))


# ───────────────────────── 계절조정·선행성 ─────────────────────────
def seasonal_adjust(s):
    """STL(주기 12)로 계절 성분을 뺀 값. 24개월 미만이면 None."""
    s = s.dropna()
    if len(s) < 24:
        return None
    try:
        from statsmodels.tsa.seasonal import STL
    except ImportError:
        return None
    r = STL(np.log(s), period=12, robust=True).fit()
    return np.exp(np.log(s) - r.seasonal)


def lead_lag(a, b, lags=(-1, 0, 1)):
    """a, b: 월별 변동률. corr(a_t, b_{t+lag}). lag<0 이면 b가 앞섬."""
    df = pd.concat([a, b], axis=1, keys=["a", "b"]).dropna()
    if len(df) < 12:
        return {}
    r = {lag: float(df["a"].corr(df["b"].shift(-lag))) for lag in lags}
    r["방향일치"] = float((np.sign(df["a"].round(2)) == np.sign(df["b"].round(1))).mean())
    r["n"] = len(df)
    return r
