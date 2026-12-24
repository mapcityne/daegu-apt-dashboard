"""R-ONE(한국부동산원) Open API 구조 점검. 키는 출력하지 않는다.
사용법: REB_API_KEY=... python reb_probe.py"""
import json, os, sys, requests

KEY = os.environ.get("REB_API_KEY", "").strip()
if not KEY:
    sys.exit("REB_API_KEY 없음")
BASE = "https://www.reb.or.kr/r-one/openapi/"

def call(svc, **p):
    p.update(KEY=KEY, Type="json", pIndex=p.get("pIndex", 1), pSize=p.get("pSize", 1000))
    r = requests.get(BASE + svc, params=p, timeout=60)
    j = r.json()
    body = j.get(svc.replace(".do", ""))
    if not body:
        print("  응답:", json.dumps(j, ensure_ascii=False)[:300]); return 0, []
    head, rows = body[0]["head"], (body[1]["row"] if len(body) > 1 else [])
    return head[0].get("list_total_count"), rows

# 1) 통계표 목록에서 주간·아파트 관련 표 찾기
tot, rows = call("SttsApiTbl.do")
print("통계표 수", tot, "받은 행", len(rows))
if rows: print("컬럼:", list(rows[0].keys()))
pick = [r for r in rows if r.get("DTACYCLE_CD") == "WK"]
print("주간 통계표", len(pick))
for r in pick[:80]:
    print(" ", r.get("STATBL_ID"), "|", r.get("STATBL_NM"), "|", r.get("DTACYCLE_CD"), r.get("DTACYCLE_NM", ""))
# 2) (주) 매매가격지수 상세
for sid in ["T244183132827305"]:
    print("\n==", sid)
    t, items = call("SttsApiTblItm.do", STATBL_ID=sid)
    print(" 세부항목", t, (list(items[0].keys()) if items else ""))
    for it in items[:15]:
        print("   ", it)
    for st in ["2026", "202650", "20261201"]:
        t, data = call("SttsApiTblData.do", STATBL_ID=sid, DTACYCLE_CD="WK", START_WRTTIME=st, pSize=1000)
        print(" 데이터 START", st, "총", t, "받음", len(data))
        if data:
            print("  컬럼", list(data[0].keys()))
            times = sorted({d.get("WRTTIME_IDTFR_ID") for d in data})
            print("  시점", times[:3], "...", times[-3:])
            last = times[-1]
            for d in [d for d in data if d.get("WRTTIME_IDTFR_ID") == last][:300]:
                print("   ", d.get("WRTTIME_IDTFR_ID"), d.get("WRTTIME_DESC"), d.get("CLS_ID"), d.get("CLS_FULLNM") or d.get("CLS_NM"), d.get("ITM_ID"), d.get("ITM_NM"), d.get("DTA_VAL"))
            break
