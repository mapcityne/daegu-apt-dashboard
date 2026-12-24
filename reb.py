"""한국부동산원(R-ONE) 주간 아파트 매매가격지수 수집.

사용법:  REB_API_KEY=... python reb.py [--since 202501]
결과:    data/out/ext_reb_weekly.parquet  (코드, 주, 지수)  코드: '00' 전국, 2자리 시도, 5자리 시군구
부동산원 표본 조사(시세·호가 반영)라 실거래 집계와 따로 보여 준다. 실패해도 실거래 집계에는 영향 없음.
키는 로그에 남기지 않는다.
"""
import argparse
import os
import re
import sys
import time

import pandas as pd
import requests

from common import OUT_DIR, load_env
from kosis import SIDO_BY_NAME, name_index, norm

URL = "https://www.reb.or.kr/r-one/openapi/SttsApiTblData.do"
SALE = "T244183132827305"  # (주) 매매가격지수 (아파트)


def log(*a):
    print(re.sub(r"(KEY=)[^&\s]+", r"\1***", " ".join(str(x) for x in a)), flush=True)


def fetch(key, statbl, since, size=300):
    """부동산원 서버가 큰 요청에서 연결을 자주 끊어, 작은 쪽(300행)으로 나눠 받고 끊기면 쉬었다 다시 받는다."""
    rows, page = [], 1
    ses = requests.Session()
    while True:
        for attempt in range(6):
            try:
                r = ses.get(URL, params={"KEY": key, "Type": "json", "STATBL_ID": statbl, "DTACYCLE_CD": "WK",
                                              "START_WRTTIME": since, "pIndex": page, "pSize": size}, timeout=60)
                j = r.json()
                body = j.get("SttsApiTblData")
                if not body:
                    raise RuntimeError(f"R-ONE 응답 오류 {str(j)[:200]}")
                break
            except Exception as ex:  # noqa: BLE001
                if attempt == 5:
                    raise
                log(f"  재시도 {page}쪽: {type(ex).__name__}")
                ses = requests.Session()
                time.sleep(5 * (attempt + 1))
        total = body[0]["head"][0]["list_total_count"]
        part = body[1]["row"] if len(body) > 1 else []
        rows += part
        if not part or len(rows) >= total:
            break
        page += 1
        time.sleep(0.5)
    log(f"  {statbl}: {len(rows)}/{total}행")
    return pd.DataFrame(rows)


def to_codes(df):
    """부동산원 지역 이름(예 '경기>경부1권>안양시>만안구') → 우리 지역 코드. 권역 묶음(수도권·경부1권 등)은 버린다."""
    idx = name_index()
    out, miss = [], set()
    for full in df["CLS_FULLNM"].dropna().unique():
        parts = [norm(p) for p in str(full).split(">")]
        if parts == ["전국"]:
            out.append((full, "00")); continue
        sido = SIDO_BY_NAME.get(parts[0])
        if not sido:
            continue  # 수도권·지방권·5대광역시 등
        if len(parts) == 1:
            out.append((full, sido)); continue
        last = parts[-1]
        if parts[0] == "전남광주" and len(parts) == 2:
            continue  # 전남광주>광주, 전남광주>전남 (옛 시도 단위)
        cands = []
        if len(parts) >= 3 and parts[-2].endswith("시") and last.endswith("구"):
            cands.append(parts[-2] + last)  # 안양시>만안구 → 안양시만안구
        cands.append(last)
        hit = None
        for c in cands:
            codes = idx.get((sido, c))
            if codes and len(codes) == 1:
                hit = codes[0]; break
        if hit:
            out.append((full, hit))
        elif not any(idx.get((sido, c)) for c in cands) and not re.search(r"(권|지역)$", last):
            miss.add(full)
    if miss:
        log(f"  지역명 미대응 {len(miss)}개: {sorted(miss)[:20]}")
    return dict(out)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--since", default=str(pd.Timestamp.now().year - 1) + "01")
    a = p.parse_args()
    load_env()
    key = (os.environ.get("REB_API_KEY") or "").strip()
    if not key:
        sys.exit("REB_API_KEY가 없습니다.")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df = fetch(key, SALE, a.since)
    cmap = to_codes(df)
    df["코드"] = df["CLS_FULLNM"].map(cmap)
    df = df[df["코드"].notna() & (df["ITM_NM"] == "지수")]
    out = pd.DataFrame({"코드": df["코드"], "주": pd.to_datetime(df["WRTTIME_DESC"]),
                        "지수": pd.to_numeric(df["DTA_VAL"], errors="coerce")}).dropna()
    out = out.groupby(["코드", "주"], as_index=False)["지수"].mean().sort_values(["코드", "주"])
    out.to_parquet(OUT_DIR / "ext_reb_weekly.parquet", index=False)
    last = out["주"].max()
    log(f"  저장: {out['코드'].nunique()}개 지역, {out['주'].nunique()}주, 최근 {last:%Y-%m-%d}")
    lw = out[out["주"] == last].set_index("코드")["지수"]
    pw = out[out["주"] == out.loc[out["주"] < last, "주"].max()].set_index("코드")["지수"]
    chg = ((lw / pw - 1) * 100).round(2)
    for c in ["00", "11", "27", "41", "11680", "27260"]:
        if c in chg:
            log(f"   {c} 주간 변동 {chg[c]:+.2f}%")


if __name__ == "__main__":
    main()
