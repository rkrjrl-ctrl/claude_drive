"""자료 최신화 점검표(12/22 사용자 「자료들 최신화 같은 루틴도 잘 세팅」). 매주 월요일 tick이 깨운다.

보는 것: ① 수집 작업의 마지막 성공 ② 본 사이트에 실제로 나간 날짜 ③ 새 약관 살피기(PC, 매주) ④ 바뀌는 날 달력
알림: 새로 늦어진 것이 있을 때만, 그리고 월요일에 한 번 남은 것을 모아서. 다 좋으면 알리지 않는다.
달력에서 끝낸 일은 data/freshness/calendar.json 에 "done": "YYYY-MM-DD" 를 적는다.
"""
import datetime, json, os, re, subprocess, sys, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); D = os.path.join(ROOT, "data", "freshness")
KST = datetime.timezone(datetime.timedelta(hours=9)); NOW = datetime.datetime.now(KST); TODAY = NOW.date()
SITE = "https://honestfinancier.kr"
PAGE = "https://github.com/rkrjrl-ctrl/claude_drive/blob/main/data/freshness/README.md"
# (작업 파일, 이름, 이 시간 안에 성공이 있어야 함)
FLOWS = [("update-indicators.yml", "경제 지표", 36), ("collect-rates.yml", "예적금·대출 금리", 36), ("collect-housing.yml", "청약·LH·지원 제도", 36),
         ("collect-trades.yml", "아파트 실거래가", 60), ("collect-festivals.yml", "전국 축제", 60), ("medical-watch.yml", "의료 자료 감시", 60), ("news-collect.yml", "뉴스", 6)]
# (주소, 이름, 며칠까지 괜찮음). 본 사이트에 실제로 나간 가장 늦은 날짜를 읽는다.
PAGES = [("/sitemap-부동산.xml", "본 사이트 부동산", 4), ("/sitemap-경매.xml", "본 사이트 경매", 4), ("/경제지표/", "본 사이트 경제지표", 4), ("/자동차보험/", "본 사이트 자동차보험", 45)]


def flow(wf, name, limit):
    out = subprocess.run(["gh", "run", "list", "--workflow", wf, "--status", "success", "--limit", "1", "--json", "createdAt"], check=True, capture_output=True, text=True).stdout
    r = json.loads(out)
    if not r:
        return name, "기록 없음", False
    t = datetime.datetime.fromisoformat(r[0]["createdAt"].replace("Z", "+00:00")).astimezone(KST)
    return name, t.strftime("%Y-%m-%d %H:%M"), (NOW - t).total_seconds() < limit * 3600


def page(path, name, days):
    q = urllib.request.Request(SITE + urllib.parse.quote(path), headers={"User-Agent": "freshness-check"})
    s = urllib.request.urlopen(q, timeout=30).read().decode("utf-8", "replace")
    s = re.sub(r'<p class="pdt".*?</p>|<script.*?</script>|<head.*?</head>', "", s, flags=re.S) if not path.endswith(".xml") else s
    ds = []
    for y, m, d in re.findall(r"(20\d\d)[-.년] ?(\d{1,2})[-.월] ?(\d{1,2})", s):
        try:
            x = datetime.date(int(y), int(m), int(d))
        except ValueError:
            continue
        if x <= TODAY:
            ds.append(x)
    if not ds:
        return name, "날짜를 못 읽음", False
    return name, max(ds).isoformat(), (TODAY - max(ds)).days <= days


def load(f, default):
    p = os.path.join(D, f)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default


def main():
    rows = []
    for fn, items in ((flow, FLOWS), (page, PAGES)):
        for it in items:
            try:
                rows.append(fn(*it))
            except Exception as e:
                rows.append((it[1], f"확인 실패({type(e).__name__})", False))
    y = load("yakgwan.json", None)
    if y:
        rows.append(("새 약관 살피기(매주, PC)", f"{y['date']} · 새 약관 {y['new']}건", (TODAY - datetime.date.fromisoformat(y["date"])).days <= 9))
        if y.get("bad"):
            rows.append(("새 약관 못 읽은 회사", ", ".join(y["bad"]), False))
    else:
        rows.append(("새 약관 살피기(매주, PC)", "아직 없음", False))
    cal = [c for c in load("calendar.json", []) if not c.get("done")]
    due = [c for c in cal if c["check"] <= TODAY.isoformat()]
    late = [f"{n}: {v}" for n, v, ok in rows if not ok] + [f"확인할 것: {c['what']}" for c in due]
    keys = sorted([n for n, v, ok in rows if not ok] + [c["id"] for c in due])
    st = load("state.json", {"keys": [], "monday": ""})
    fresh = [k for k in keys if k not in st["keys"]]; monday = TODAY.weekday() == 0 and st["monday"] != TODAY.isoformat()
    md = ["# 자료 최신화 점검표 (자동)", "", f"확인한 때: {NOW:%Y-%m-%d %H:%M}", "", "| 자료 | 마지막 갱신 | 상태 |", "|---|---|---|"]
    md += [f"| {n} | {v} | {'정상' if ok else '**확인 필요**'} |" for n, v, ok in rows]
    md += ["", "## 바뀌는 날 달력", "", "확인할 날은 발표일이 아니라 찾아볼 날입니다.", "", "| 확인할 날 | 무엇 | 어디 |", "|---|---|---|"]
    md += [f"| {c['check']}{' **지남**' if c in due else ''} | {c['what']} | {c['where']} |" for c in sorted(cal, key=lambda c: c["check"])]
    open(os.path.join(D, "README.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")
    print("\n".join(md))
    if late and (fresh or monday):
        notify.send(f"자료 점검: 확인할 것 {len(late)}가지", "\n".join(late), PAGE, tags=("clipboard",))
        if monday:
            st["monday"] = TODAY.isoformat()
    st["keys"] = keys
    json.dump(st, open(os.path.join(D, "state.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
