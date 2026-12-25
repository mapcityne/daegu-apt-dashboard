"""광고 코드 (구글 애드센스, 카카오 애드핏, 쿠팡 파트너스).

값은 모두 환경변수(정적 사이트: GitHub 저장소 Variables, 앱: Streamlit Secrets)로 받는다.
값이 없으면 해당 광고는 아예 그리지 않는다.

  ADSENSE_CLIENT     ca-pub-1234567890123456         (애드센스 게시자 ID, 자동 광고)
  ADFIT_UNIT_PC      DAN-xxxxxxxx  (728x90)           (애드핏 PC 광고단위)
  ADFIT_UNIT_MO      DAN-xxxxxxxx  (320x100)          (애드핏 모바일 광고단위)
  COUPANG_ID         123456                           (쿠팡 파트너스 다이나믹 배너 id)
  COUPANG_TRACKING   AF1234567                        (쿠팡 파트너스 trackingCode)
  COUPANG_TEMPLATE   carousel                         (선택, 기본 carousel)
  GA_ID              G-XXXXXXXXXX                     (구글 애널리틱스 4 측정 ID, 방문 통계)
  TRACKER_URL        https://kapts-log.xxx.workers.dev (자체 접속 기록 서버 주소, tracker/ 참고)
"""
import json
import os
import re

COUPANG_NOTICE = "이 사이트는 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."


def conf(name: str, getter=None) -> str:
    v = getter(name) if getter else None
    return (v or os.environ.get(name, "") or "").strip()


def ga_head(mid: str) -> str:
    """구글 애널리틱스 4 (방문자 수·많이 본 페이지·유입 경로 집계용)."""
    if not re.fullmatch(r"G-[A-Z0-9]{4,20}", mid):
        return ""
    return (f'<script async src="https://www.googletagmanager.com/gtag/js?id={mid}"></script>\n'
            "<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
            f"gtag('js',new Date());gtag('config','{mid}');</script>\n" + CLICK_JS)


# 사이트 안 링크 클릭 집계(GA4 이벤트 internal_click): 어느 섹션(그 앞 h2의 id)의 어떤 링크를 많이 누르는지.
# 사이트 안 링크(<a href>)만 센다 — 광고(애드센스·애드핏·쿠팡)는 iframe이나 다른 도메인이라 세지 않으며,
# 광고 클릭은 각 광고 플랫폼 보고서로만 본다. link_url·link_text는 GA4 기본 측정기준, link_section은 맞춤 측정기준.
CLICK_JS = (
    "<script>document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[href]');"
    "if(!a||a.host!==location.host||a.closest('.ad,.ad-slot,ins,.coupang'))return;"
    "var s='',m=a.closest('header,aside,footer,.crumb,.subnav,.hero');"
    "if(m){s=m.matches('.crumb')?'crumb':m.matches('.subnav')?'subnav':m.matches('.hero')?'hero':m.tagName.toLowerCase();}"
    "else{var n=a;while(n.parentElement&&!n.parentElement.matches('main'))n=n.parentElement;"
    "for(var p=n;p;p=p.previousElementSibling){var h=p.matches('h2')?p:p.querySelector&&p.querySelector('h2');"
    "if(h){s=h.id||h.textContent.trim().slice(0,30);break;}}}"
    "var u=a.pathname+(a.hash||'');"
    "gtag('event','internal_click',{link_section:s||'top',link_url:u,link_text:a.textContent.trim().slice(0,40)});"
    "},{capture:true});</script>")


def tracker_head(url: str) -> str:
    """자체 접속 기록(tracker/worker.js): 페이지 열람과 사이트 안 링크 클릭을 운영자 서버로 보낸다.
    IP·시각·대략적 위치·통신사·기기(User-Agent)는 서버가 받는 순간 기록하고, 여기서는 페이지·누른 메뉴와
    화면 크기·언어·시간대만 보낸다. 쿠키·기기 식별자는 쓰지 않는다."""
    url = (url or "").rstrip("/")
    if not re.fullmatch(r"https://[a-z0-9.-]+(/[a-z0-9/_-]*)?", url):
        return ""
    return ("<script>(function(){var E='" + url + "/e';"
            "function send(o){o.p=location.pathname;try{var b=JSON.stringify(o);"
            "if(!(navigator.sendBeacon&&navigator.sendBeacon(E,b)))fetch(E,{method:'POST',body:b,keepalive:true});}catch(e){}}"
            "var v={t:'view',r:document.referrer.slice(0,200)};"
            "try{v.sc=screen.width+'x'+screen.height;v.vp=innerWidth+'x'+innerHeight;v.dpr=devicePixelRatio;"
            "v.tz=Intl.DateTimeFormat().resolvedOptions().timeZone;v.l=navigator.language;v.tp=navigator.maxTouchPoints;}catch(e){}"
            "send(v);"
            "document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('a[href]');"
            "if(!a||a.host!==location.host||a.closest('.ad,.ad-slot,ins,.coupang'))return;"
            "var m=a.closest('header,nav,aside,footer,.crumb,.subnav,.hero'),s='';"
            "if(m){s=m.matches('.crumb')?'crumb':m.matches('.subnav')?'subnav':m.matches('.hero')?'hero':m.tagName.toLowerCase();}"
            "else{var n=a;while(n.parentElement&&!n.parentElement.matches('main'))n=n.parentElement;"
            "for(var q=n;q;q=q.previousElementSibling){var h=q.matches('h2')?q:q.querySelector&&q.querySelector('h2');"
            "if(h){s=h.textContent.trim().slice(0,30);break;}}}"
            "send({t:'click',s:s||'top',x:a.textContent.trim().slice(0,40),u:a.pathname+(a.hash||'')});"
            "},{capture:true});})();</script>\n")


def adsense_head(client: str) -> str:
    if not re.fullmatch(r"ca-pub-\d{10,20}", client):
        return ""
    return (f'<meta name="google-adsense-account" content="{client}">\n'
            f'<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={client}" '
            'crossorigin="anonymous"></script>')


def ads_txt(client: str) -> str:
    if not re.fullmatch(r"ca-pub-\d{10,20}", client):
        return ""
    return f"google.com, {client.replace('ca-', '')}, DIRECT, f08c47fec0942fa0\n"


def adfit(unit_pc: str, unit_mo: str) -> str:
    """PC 728x90 / 모바일 320x100. 화면 폭에 따라 하나만 보인다."""
    parts = []
    for unit, w, h, cls in [(unit_pc, 728, 90, "ad-pc"), (unit_mo, 320, 100, "ad-mo")]:
        if re.fullmatch(r"DAN-[A-Za-z0-9]+", unit or ""):
            parts.append(f'<div class="{cls}"><ins class="kakao_ad_area" style="display:none;" data-ad-unit="{unit}" '
                         f'data-ad-width="{w}" data-ad-height="{h}"></ins></div>')
    if not parts:
        return ""
    return ('<div class="ad">' + "".join(parts) +
            '<script async src="https://t1.daumcdn.net/kas/static/ba.min.js"></script></div>')


def coupang_script(cid: str, tracking: str, template: str = "carousel", width=680, height=140) -> str:
    if not (cid.isdigit() and re.fullmatch(r"AF\d+", tracking or "")):
        return ""
    opt = json.dumps({"id": int(cid), "template": template or "carousel", "trackingCode": tracking,
                      "width": str(width), "height": str(height), "tsource": ""})
    return f'<script src="https://ads-partners.coupang.com/g.js"></script><script>new PartnersCoupang.G({opt});</script>'


def coupang_block(cid: str, tracking: str, template: str = "carousel") -> str:
    """정적 사이트용: 배너 + 대가성 문구."""
    s = coupang_script(cid, tracking, template)
    if not s:
        return ""
    return f'<div class="ad ad-cp"><p class="ad-notice">{COUPANG_NOTICE}</p>{s}</div>'
