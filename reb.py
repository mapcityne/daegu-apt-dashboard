"""한국부동산원(R-ONE) 주간 아파트 매매가격지수 수집.

사용법:  REB_API_KEY=... python reb.py [--since 202501]
결과:    data/out/ext_reb_weekly.parquet  (종류, 코드, 주, 지수)  종류: 매매/전세
         코드: '00' 전국, 2자리 시도, 5자리 시군구, 'X:수도권'처럼 X:로 시작하면 부동산원 권역 묶음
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
LIST_URL = "https://www.reb.or.kr/r-one/openapi/SttsApiTbl.do"
GROUPS = {"수도권", "지방권", "5대광역시", "8개도", "강북지역", "강남지역", "도심권", "동북권", "서북권", "서남권", "동남권"}


def find_table(key, word):
    """통계표 목록에서 주간 표 하나를 이름으로 찾는다 (예 '전세가격지수')."""
    r = requests.get(LIST_URL, params={"KEY": key, "Type": "json", "pIndex": 1, "pSize": 1000}, timeout=60).json()
    rows = r.get("SttsApiTbl", [{}, {}])[1].get("row", [])
    hit = [x for x in rows if x.get("DTACYCLE_CD") == "WK" and word in str(x.get("STATBL_NM"))
           and "변동률" not in str(x.get("STATBL_NM"))]
    if not hit:
        raise RuntimeError(f"주간 '{word}' 통계표를 찾지 못함")
    log(f"  {word}: {hit[0]['STATBL_ID']} {hit[0]['STATBL_NM']}")
    return hit[0]["STATBL_ID"]


def log(*a):
    print(re.sub(r"(KEY=)[^&\s]+", r"\1***", " ".join(str(x) for x in a)), flush=True)


def fetch(key, statbl, since, size=300):
    """부동산원 서버가 큰 요청에서 연결을 자주 끊어, 작은 쪽(300행)으로 나눠 받고 끊기면 쉬었다 다시 받는다."""
    rows, page = [], 1
    ses = requests.Session()
    while True:
        for attempt in range(10):
            try:
                r = ses.get(URL, params={"KEY": key, "Type": "json", "STATBL_ID": statbl, "DTACYCLE_CD": "WK",
                                              "START_WRTTIME": since, "pIndex": page, "pSize": size}, timeout=(20, 90))
                j = r.json()
                body = j.get("SttsApiTblData")
                if not body:
                    raise RuntimeError(f"R-ONE 응답 오류 {str(j)[:200]}")
                break
            except Exception as ex:  # noqa: BLE001
                if attempt == 9:
                    raise
                log(f"  재시도 {page}쪽: {type(ex).__name__}")
                ses = requests.Session()
                time.sleep(min(10 * (attempt + 1), 60))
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
        if len(parts) == 1 and parts[0] in GROUPS:
            out.append((full, "X:" + parts[0])); continue  # 수도권·지방권·5대광역시·8개도
        if len(parts) == 2 and parts[0] == "서울" and parts[1] in GROUPS:
            out.append((full, "X:서울" + parts[1])); continue  # 서울 강북·강남지역, 5개 생활권
        sido = SIDO_BY_NAME.get(parts[0])
        if not sido:
            continue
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
    p.add_argument("--since", default="202301")  # 연속 상승·하락 주수를 세려고 넉넉히
    p.add_argument("--full", action="store_true", help="기존 파일을 무시하고 처음부터 받기")
    a = p.parse_args()
    load_env()
    key = (os.environ.get("REB_API_KEY") or "").strip()
    if not key:
        sys.exit("REB_API_KEY가 없습니다.")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    f = OUT_DIR / "ext_reb_weekly.parquet"
    old, since = None, a.since
    if f.exists() and not a.full:
        old = pd.read_parquet(f)
        if "종류" in old.columns and set(old["종류"]) >= {"매매", "전세"}:
            # 이어 받기: 최근 6주만 다시 받아 덮어쓴다(부동산원이 직전 주 값을 고치는 경우 대비)
            cut = old["주"].max() - pd.Timedelta(weeks=6)
            y, w, _ = cut.isocalendar()
            since = f"{y}{w:02d}"
            log(f"  이어 받기: {since}부터 (기존 {old['주'].min():%Y-%m-%d}~{old['주'].max():%Y-%m-%d})")
        else:
            old = None
    parts = []
    for kind, tid in (("매매", SALE), ("전세", None)):
        try:
            tid = tid or find_table(key, "전세가격지수")
            df = fetch(key, tid, since)
        except Exception as ex:  # noqa: BLE001  전세가 실패해도 매매는 저장
            if kind == "매매":
                raise
            log(f"  전세 수집 실패: {type(ex).__name__} {ex}")
            continue
        df["코드"] = df["CLS_FULLNM"].map(to_codes(df))
        df = df[df["코드"].notna() & (df["ITM_NM"] == "지수")]
        parts.append(pd.DataFrame({"종류": kind, "코드": df["코드"], "주": pd.to_datetime(df["WRTTIME_DESC"]),
                                   "지수": pd.to_numeric(df["DTA_VAL"], errors="coerce")}).dropna())
    out = pd.concat(parts)
    if old is not None:
        new_min = out.groupby("종류")["주"].min()
        keep = old[old.apply(lambda r: r["종류"] in new_min and r["주"] < new_min[r["종류"]], axis=1)
                   | ~old["종류"].isin(new_min.index)]
        out = pd.concat([keep, out])
    out = out.groupby(["종류", "코드", "주"], as_index=False)["지수"].mean().sort_values(["종류", "코드", "주"])
    out.to_parquet(f, index=False)
    log(f"  종류별 행: {out.groupby('종류').size().to_dict()}, 권역 {sorted(out.loc[out['코드'].str.startswith('X:'), '코드'].unique())}")
    out = out[out["종류"] == "매매"]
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
