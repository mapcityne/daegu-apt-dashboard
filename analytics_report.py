"""방문·클릭 일일 리포트 (GA4 Data API + Search Console API) → analytics/ 폴더.

매일 예약 개선 작업이 이 리포트를 읽고 '사람들이 많이 보고 누르는 것'을 근거로 오늘의 개선을 고른다.
읽기 전용 서비스 계정 하나로 GA4 속성(뷰어)과 서치 콘솔 속성(사용자)을 모두 읽는다.

환경변수
  GA_SA_KEY        서비스 계정 JSON 키 전체(저장소 Secret)
  GA_PROPERTY_ID   GA4 속성 ID(숫자, 측정 ID G-... 와 다름, 저장소 Variable)
  GSC_SITE         (선택) 서치 콘솔 속성. 없으면 sc-domain:k-apts.co.kr, https://k-apts.co.kr/ 순으로 시도

설정이 없거나 API가 거절하면 그 사실을 리포트에 적고 정상 종료한다(다음 날 다시 시도).
광고 클릭 수는 여기서 다루지 않는다(애드센스·쿠팡 보고서에서만 본다).
"""
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "analytics")
KST = dt.timezone(dt.timedelta(hours=9))
TODAY = dt.datetime.now(KST).date()


def page_type(path: str) -> str:
    p = re.sub(r"[?#].*", "", path or "/")
    if p.startswith("/c/"):
        return "단지"
    m = re.match(r"^/r/(\d+)\.html$", p)
    if m:
        return "시도" if len(m.group(1)) == 2 else "시군구"
    if p in ("/", "/index.html"):
        return "첫 화면"
    if "report" in p:
        return "월간 리포트"
    return "전국·기타(" + p.strip("/").removesuffix(".html") + ")"


def session():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    info = json.loads(os.environ["GA_SA_KEY"])
    cred = service_account.Credentials.from_service_account_info(info, scopes=[
        "https://www.googleapis.com/auth/analytics.readonly",
        "https://www.googleapis.com/auth/webmasters.readonly"])
    return AuthorizedSession(cred)


def ga(s, prop, dims, mets, days=7, limit=50, flt=None, order=None):
    body = {"dateRanges": [{"startDate": f"{days}daysAgo", "endDate": "yesterday"}],
            "dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in mets],
            "limit": limit, "orderBys": [{"metric": {"metricName": order or mets[0]}, "desc": True}]}
    if flt:
        body["dimensionFilter"] = flt
    r = s.post(f"https://analyticsdata.googleapis.com/v1beta/properties/{prop}:runReport", json=body, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"GA {r.status_code}: {r.text[:300]}")
    rows = r.json().get("rows", [])
    return [[c["value"] for c in x["dimensionValues"]] + [float(c["value"]) for c in x["metricValues"]] for x in rows]


def gsc(s, site, dims, days=7, limit=50):
    end = TODAY - dt.timedelta(days=3)  # 서치 콘솔은 2~3일 늦게 집계됨
    body = {"startDate": str(end - dt.timedelta(days=days - 1)), "endDate": str(end), "dimensions": dims, "rowLimit": limit}
    from urllib.parse import quote
    r = s.post(f"https://www.googleapis.com/webmasters/v3/sites/{quote(site, safe='')}/searchAnalytics/query",
               json=body, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"GSC {r.status_code}: {r.text[:300]}")
    return [x["keys"] + [x["clicks"], x["impressions"], x["ctr"], x["position"]] for x in r.json().get("rows", [])]


def md_table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    def f(v):
        if not isinstance(v, float):
            return str(v).replace("|", "/")
        if v.is_integer():
            return f"{v:,.0f}"
        return f"{v:.1%}" if v < 1 else f"{v:,.1f}"  # CTR은 %, 순위·평균은 소수 한 자리
    for r in rows:
        out.append("| " + " | ".join(f(v) for v in r) + " |")
    return "\n".join(out)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    data, notes, md = {"date": str(TODAY)}, [], [f"# 방문·클릭 리포트 {TODAY} (최근 7일, 어제까지)\n"]
    if not os.environ.get("GA_SA_KEY") or not os.environ.get("GA_PROPERTY_ID"):
        notes.append("설정 없음: 저장소 Secret GA_SA_KEY와 Variable GA_PROPERTY_ID가 있어야 GA4·서치 콘솔을 읽을 수 있음.")
    else:
        s, prop = session(), os.environ["GA_PROPERTY_ID"].strip()
        try:
            pages = ga(s, prop, ["pagePath"], ["screenPageViews", "activeUsers", "userEngagementDuration"], limit=100)
            data["pages"] = pages
            md += ["## 많이 본 페이지", md_table(["페이지", "조회", "사용자", "참여 시간(초)"], pages[:30])]
            agg = {}
            for p, v, u, t in pages:
                a = agg.setdefault(page_type(p), [0, 0, 0])
                a[0] += v; a[1] += u; a[2] += t
            data["page_types"] = agg
            md += ["## 페이지 종류별(상위 100쪽 기준)", md_table(["종류", "조회", "사용자", "조회당 참여(초)"],
                   sorted(([k, a[0], a[1], float(round(a[2] / a[0])) if a[0] else 0.0] for k, a in agg.items()), key=lambda x: -x[1]))]
            ch = ga(s, prop, ["sessionDefaultChannelGroup"], ["sessions", "engagedSessions"], limit=20)
            data["channels"] = ch
            md += ["## 유입 경로", md_table(["경로", "세션", "참여 세션"], ch)]
        except Exception as ex:  # noqa: BLE001
            notes.append(f"GA 페이지 리포트 실패: {ex}")
        flt = {"filter": {"fieldName": "eventName", "stringFilter": {"value": "internal_click"}}}
        try:
            sec = ga(s, prop, ["customEvent:link_section"], ["eventCount"], flt=flt, limit=50)
            data["click_sections"] = sec
            md += ["## 많이 누른 섹션(internal_click)", md_table(["섹션(h2 id 등)", "클릭"], sec)]
        except Exception as ex:  # noqa: BLE001
            notes.append(f"섹션별 클릭 실패(GA 맞춤 측정기준 link_section 등록 필요할 수 있음): {ex}")
        try:
            lk = ga(s, prop, ["pagePath", "linkUrl", "linkText"], ["eventCount"], flt=flt, limit=50)
            data["click_links"] = lk
            md += ["## 많이 누른 링크", md_table(["누른 페이지", "이동한 곳", "링크 글자", "클릭"], lk[:30])]
        except Exception as ex:  # noqa: BLE001
            notes.append(f"링크별 클릭 실패: {ex}")
        sites = [os.environ["GSC_SITE"].strip()] if os.environ.get("GSC_SITE") else ["sc-domain:k-apts.co.kr", "https://k-apts.co.kr/"]
        for site in sites:
            try:
                q = gsc(s, site, ["query"])
                pg = gsc(s, site, ["page"])
                data["gsc_site"], data["gsc_queries"], data["gsc_pages"] = site, q, pg
                md += [f"## 검색 유입(서치 콘솔 {site}, 3일 전까지 7일)",
                       "### 검색어", md_table(["검색어", "클릭", "노출", "CTR", "평균 순위"], q[:30]),
                       "### 페이지", md_table(["페이지", "클릭", "노출", "CTR", "평균 순위"], pg[:30])]
                break
            except Exception as ex:  # noqa: BLE001
                notes.append(f"서치 콘솔 {site} 실패: {ex}")
    data["notes"] = notes
    if notes:
        md += ["## 참고(설정·오류)"] + [f"- {n}" for n in notes]
    (OUT / f"{TODAY}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "latest.md").write_text("\n\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(notes) or "ok")


if __name__ == "__main__":
    main()
