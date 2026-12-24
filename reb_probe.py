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
pick = [r for r in rows if "주" in str(r.get("STATBL_NM", "")) and ("아파트" in str(r.get("STATBL_NM", "")) or "주간" in str(r.get("STATBL_NM", "")))]
for r in pick[:40]:
    print(" ", r.get("STATBL_ID"), "|", r.get("STATBL_NM"), "|", r.get("DTACYCLE_CD"), r.get("DTACYCLE_NM", ""))
# 2) 주간 아파트 매매가격지수 표의 항목·지역 코드와 최근 값 예시
wk = [r for r in pick if "매매" in str(r.get("STATBL_NM")) and "지수" in str(r.get("STATBL_NM")) and "WK" in str(r.get("DTACYCLE_CD", ""))]
for r in wk[:3]:
    sid = r["STATBL_ID"]
    print("\n==", sid, r.get("STATBL_NM"))
    t, items = call("SttsApiTblItm.do", STATBL_ID=sid)
    print(" 세부항목", t)
    for it in items[:60]:
        print("   ", {k: it.get(k) for k in ("ITM_TAG", "ITM_ID", "ITM_NM", "PAR_ITM_ID", "UI_NM") if k in it} or it)
    t, data = call("SttsApiTblData.do", STATBL_ID=sid, DTACYCLE_CD="WK", START_WRTTIME="202650", pSize=50)
    print(" 데이터", t)
    for d in data[:12]:
        print("   ", {k: d.get(k) for k in ("WRTTIME_IDTFR_ID", "WRTTIME_DESC", "CLS_ID", "CLS_NM", "CLS_FULLNM", "ITM_ID", "ITM_NM", "DTA_VAL", "UI_NM")})
