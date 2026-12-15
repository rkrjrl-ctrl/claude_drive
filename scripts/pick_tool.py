"""영상 소재 추천(daily-news-pick 예약 작업)을 가볍게 하는 도구. 11/3: 한 번에 46번 오가던 일을 10번 안팎으로.

  python scripts/pick_tool.py prep            # 몇 차인지 판단 → 수집 실행·기다림 → pull → 후보 30건 안팎 + 이미 고른 것
  python scripts/pick_tool.py fetch G1 I3     # 후보 번호(또는 주소)의 본문 + 첨부 PDF 글자(번호마다 앞부분만)
  python scripts/pick_tool.py save <파일.md> [--titles "제목1|제목2"]   # 오늘 글에 덧붙이고 picks.csv·커밋·푸시
                                                                    # 파일 끝 「## 추가」 묶음은 updates.csv로(기존 소재에 덧붙임)

판단(무엇을 고를지, 숫자가 맞는지)은 Claude가 하고, 정해진 일(수집 기다리기·거르기·글자 뽑기·저장)은 여기서 한다.
"""
import csv
import datetime
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notify import (MARKET, TAG, TRIVIA, COIN, big_market, is_fluff, is_rule, same, same_event, tokens,  # noqa: E402  같은 거름 기준을 쓴다
                    nodigit, word_df)
# 12/15 사용자 「우리 컨텐츠 뽑는 뉴스 기준도 체크해봐」 점검에서 고친 것:
# ① 같은 일이 목록에 여러 번(청년 첫 연금보험료 사전신청 10만 명이 보도자료·보험 칸에 4번) → 앞에 올린 것과 같은 일이면 뺀다(보도자료가 먼저라 1차 출처가 남음)
# ② 범죄 기사(보험금 노린 살해 등)·정치인 발언·잡코인 → 뺀다
# ③ 매체 1~2곳의 「방법·총정리·확인하세요」 정보성 글(검색 노출용) → 뺀다
# ④ 시황에 「금리 인상」 말만 섞인 것이 [시황]으로 올라옴 → 알림과 같은 big_market 기준
# 12/15 사용자 「추천알고리즘을 우리컨텐츠 방향성에 맞게」 「다 넣어서 수정해줘」: 12/7·12/9 축 「검색되는 노후 돈」.
# 후보마다 어느 축인지 앞에 붙여, 예약 작업이 축에 맞는 것을 먼저 고르게 한다. 축 밖(생활비 등)은 [카드·블로그]로 표시만.
AXIS = [("받는연금", re.compile(r"연금보험료|생애\s*첫\s*연금|국민연금|유족연금|기초연금|노령연금|장애연금|조기수령|조기노령|연기연금|수령액|임의계속|임의가입|추납|반환일시금|주택연금|공무원연금|사학연금|군인연금")),
        ("병원비·보험", re.compile(r"실손|보험금|(?<!연금)보험료|병원비|의료비|진료비|수술|시술|입원|간병|요양|본인부담|산정특례|재난적의료비|건강보험|건보|암|치매|약관|비급여")),
        ("굴리는연금", re.compile(r"연금저축|IRP|퇴직연금|연금계좌|개인연금|연금보험(?!료)|TDF|디폴트옵션|연금소득세|ISA"))]
SERIES = re.compile(r"수술|시술|척추|디스크|협착|유합|신경성형|인공관절|내시경|백내장|도수치료")
SERIES_SRC = re.compile(r"통계|공단|심평원|진료비|건수|환자\s*수|증가|급증|판결|분쟁|소송|보험금|부지급|급여화|급여\s*적용|비급여|본인부담")


def axis(t):
    hit = [n for n, r in AXIS if r.search(t)]
    return "[" + "·".join(hit) + "] " if hit else "[카드·블로그] "


CRIME = re.compile(r"살해|살인|숨져|숨진|시신|성폭행|성범죄|성추행|스토킹|흉기|폭행|방화")
SEO = re.compile(r"방법|총정리|가이드|필요서류|확인하세요|알아보기|하는 법|꿀팁|> 뉴스\s*$|A to Z|한눈에 보기")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEWS = os.path.join(ROOT, "news")
BRIEFS = os.path.join(ROOT, "briefs", "news")
PICKS = os.path.join(BRIEFS, "picks.csv")
UPDATES = os.path.join(BRIEFS, "updates.csv")   # 기존 소재에 덧붙인 새 소식(11/8): at,date,no,text
# 이미 만든 영상(없으면 건너뜀). 클라우드 예약에서는 받아 둔 claude-skills 위치를 CONTENT_STATUS로 준다(11/4).
STATUS = os.environ.get("CONTENT_STATUS") or os.path.expanduser("~/.claude/skills/_memory/content-status.md")
CACHE = os.path.join(tempfile.gettempdir(), "pick_candidates.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime.now(KST)
TODAY = NOW.strftime("%Y-%m-%d")
MD = os.path.join(BRIEFS, TODAY + ".md")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
MARKET_MEDIA, MARKET_MAX = 10, 2   # 일상 시황도 이만큼 많은 매체가 다룬 것은 한 번에 이만큼까지 후보로(12/7)
TRACK = {"INS": "보험·의료", "INV": "투자·경제", "LIFE": "생활·사회"}


def ts(s):
    s = (s or "").strip()
    if len(s) == 10:
        s += "T00:00+09:00"
    try:
        d = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=KST)


def sh(*args, check=False):
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if check and r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip())
    return r


# ---------------- prep ----------------
def round_now():
    md = open(MD, encoding="utf-8").read() if os.path.exists(MD) else ""
    if "## 2차 보충" in md:
        return None, None
    m = re.search(r"(?m)^## 1차 추천 \((\d\d:\d\d)\)", md)
    if not m:
        return "1차", NOW - datetime.timedelta(hours=36)
    if NOW.hour < 12:
        return None, None   # 오전에 1차가 이미 있으면 할 일 없음
    h, mi = map(int, m.group(1).split(":"))
    return "2차", NOW.replace(hour=h, minute=mi, second=0, microsecond=0)


def sync():
    """main 최신으로 맞춘다. 클라우드는 브랜치 없이(분리된 HEAD) 받아서 pull이 안 되므로 fetch + rebase로 한다(11/8)."""
    sh("git", "fetch", "-q", "origin", "main")
    return sh("git", "rebase", "-q", "--autostash", "origin/main")


def push():
    """어느 상태에서든 main으로 보낸다. 거절되면 한 번 맞춘 뒤 다시."""
    p = sh("git", "push", "-q", "origin", "HEAD:main")
    if p.returncode:
        sync()
        p = sh("git", "push", "-q", "origin", "HEAD:main")
    return p


def collect():
    """수집을 바로 돌리고 끝날 때까지 기다린다(최대 6분). 실패해도 있는 자료로 진행."""
    t0 = datetime.datetime.now(datetime.timezone.utc)
    if sh("gh", "workflow", "run", "news-collect.yml").returncode:
        return "수집 실행 실패(gh) — 있는 자료로 진행"
    rid = None
    for _ in range(12):
        time.sleep(5)
        out = sh("gh", "run", "list", "--workflow", "news-collect.yml", "--limit", "3",
                 "--json", "databaseId,createdAt").stdout
        for r in json.loads(out or "[]"):
            if datetime.datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00")) >= t0 - datetime.timedelta(seconds=5):
                rid = r["databaseId"]
                break
        if rid:
            break
    if not rid:
        return "수집 실행을 못 찾음 — 있는 자료로 진행"
    for _ in range(72):
        out = sh("gh", "run", "view", str(rid), "--json", "status,conclusion").stdout
        st = json.loads(out or "{}")
        if st.get("status") == "completed":
            return f"수집 {st.get('conclusion')}"
        time.sleep(5)
    return "수집이 6분 안에 안 끝남 — 있는 자료로 진행"


def recent_rows(since):
    rows = []
    for d in {since.strftime("%Y-%m"), NOW.strftime("%Y-%m")}:
        p = os.path.join(NEWS, d + ".csv")
        if os.path.exists(p):
            with open(p, encoding="utf-8-sig", newline="") as f:
                rows += [r for r in csv.DictReader(f) if (ts(r["date"]) or NOW) >= since - datetime.timedelta(hours=12)]
    return rows


def alt_links(title, rows, n=2):
    """같은 사건을 다룬 기사 중 구글 뉴스가 아닌 직접 링크(본문을 바로 열 수 있게)."""
    tok, out = tokens(title), []
    for r in rows:
        if "news.google.com" in r["link"] or r["via"] in ("gov", "intl"):
            continue
        if same(tok, tokens(r["title"])) and r["link"] not in out:
            out.append(r["link"])
            if len(out) >= n:
                break
    return out


def picked_titles(days=14):
    if not os.path.exists(PICKS):
        return []
    lim = (NOW - datetime.timedelta(days=days)).strftime("%Y-%m-%d")
    with open(PICKS, encoding="utf-8-sig", newline="") as f:
        return [(r["date"], r["title"], r.get("decision", ""), r.get("no", "")) for r in csv.DictReader(f) if r["date"] >= lim]


def made_videos():
    if not os.path.exists(STATUS):
        return []
    names = re.findall(r"(?m)^\s*-\s+\*\*([^*]{2,80})\*\*", open(STATUS, encoding="utf-8").read())
    return [re.sub(r"\s+", " ", n) for n in names]


def prep():
    rnd, since = round_now()
    if not rnd:
        print("끝: 오늘 할 추천이 없음(이미 2차까지 있거나, 오전인데 1차가 이미 있음)")
        return 3
    note = collect()
    sync()
    board = json.load(open(os.path.join(NEWS, "board.json"), encoding="utf-8"))
    rows = recent_rows(since)
    done = picked_titles()
    done_tok = [tokens(t) for _, t, _, _ in done]
    cands, follow, listed = [], [], []
    df = word_df()

    def dup(item):
        w = nodigit(tokens(TAG.sub("", item)))
        for y in listed:
            if same_event(w, y, df) and any(df.get(t, 0) <= 0.0015 for t in w & y):
                return True
        listed.append(w)
        return False

    def add(kind, item, line, link, media=99):
        if CRIME.search(item) or is_fluff(item) or TRIVIA.search(item) or COIN.search(item):
            return False
        if media <= 2 and SEO.search(item):
            return False
        if dup(item):
            return False
        tk, flat = tokens(item), re.sub(r"\s+", "", item)
        hit = None
        for p, d in zip(done, done_tok):
            if same(tk, d):
                hit = (p, True)
                break
            if hit is None and sum(1 for w in d if w in flat) >= 3:
                hit = (p, False)
        if hit and hit[0][2] == "후보":
            # 11/8: 아직 안 만든 소재의 후속 소식은 버리지 않고 따로 보여 준다(바뀐 사실이 있으면 「## 추가」로 덧붙인다)
            p = hit[0]
            cid = f"F{len(follow) + 1}"
            follow.append(f"[{cid}] {line}\n     → {p[0][5:]} {p[3]} {p[1]}")
            cands.append({"id": cid, "title": item, "link": link, "alts": alt_links(item, rows) if "news.google.com" in link else []})
            return True
        if hit and hit[1]:
            return False
        if hit:   # 만든·뺀 소재와 표현만 다른 같은 소식(빼지 않고 표시)
            line = "≈이미 추천 · " + line
        cid = f"{kind}{sum(1 for c in cands if c['id'][0] == kind) + 1}"
        alts = alt_links(item, rows) if "news.google.com" in link else []
        cands.append({"id": cid, "title": item, "link": link, "alts": alts})
        print(f"[{cid}] {axis(item)}{line}")
        return True

    print(f"# {TODAY} {rnd} 후보 (기준 {since.strftime('%m-%d %H:%M')} 이후, {note})")
    print("\n## 기관 보도자료(1차 출처, 생활 관련만)")
    for r in board.get("gov", []):
        d = ts(r["date"])
        if d and d >= since and (r.get("rel") is None or r["rel"] >= board.get("govRel", 3)):
            add("G", r["title"], f"{d.strftime('%m-%d %H:%M')} {r['source'].replace(' 보도자료', '')} | {r['title']}", r["link"])
    for t, n in (("INS", 15), ("INV", 10), ("LIFE", 12)):
        print(f"\n## {TRACK[t]} 기사(여러 매체가 다룬 순, 홍보성 뺌, 시황은 [제도]·큰 시황만)")
        k, mk = 0, 0
        # 12/15: 칸 안에서는 노후 돈 축에 닿는 기사를 먼저(보드 순서는 그다음)
        for g in sorted(board["tracks"].get(t, []), key=lambda g: axis(g["title"]) == "[카드·블로그] "):
            d, d0 = ts(g["last"]), ts(g["first"])
            if not d or d < since or g.get("pr") or not d0 or d0 < NOW - datetime.timedelta(hours=48):
                continue   # 며칠 지난 사건은 기사가 하나 더 붙어도 다시 올리지 않는다
            tag = f"[{g['tag']}] " if g.get("tag") else ""
            if t == "INV" and MARKET.search(g["title"]):
                # 12/7 사용자 「시황을 다 뺄 필요는 없어」 「제도 변경도 남기기 예외」:
                # 제도 변경(거래 시간·세금·서머타임 등)과 크게 흔들린 날은 그대로, 그 밖의 시황은 많이 다룬 것 2건까지
                if is_rule(g["title"]):
                    tag = "[제도] " + tag
                elif big_market(g["title"]):
                    tag = "[시황] " + tag
                elif g.get("media", 0) >= MARKET_MEDIA and mk < MARKET_MAX:
                    tag, mk = "[시황] " + tag, mk + 1
                else:
                    continue
            ok = add({"INS": "I", "INV": "V", "LIFE": "L"}[t], g["title"],
                f"{g['media']}곳 {d.strftime('%m-%d')} {g['source']} | {tag}{TAG.sub('', g['title']).strip()}", g["link"], g.get("media", 0))
            if ok:
                k += 1
            if k >= n:
                break
    # 12/9 고정 시리즈 「공단 통계 + 공개 사례」 수술비(신경성형술 → 양방향 내시경 → 유합술 → 협착증) 재료: 수술·시술 + 통계·판결·분쟁·급여
    print("\n## 수술비 시리즈 재료(수술·시술 기사 중 통계·판결·분쟁·급여가 있는 것, S번호로 fetch)")
    ns = 0
    for r in sorted(rows, key=lambda r: r["date"], reverse=True):
        t = TAG.sub("", r["title"]).strip()
        if ns >= 6 or not (SERIES.search(t) and SERIES_SRC.search(t)) or CRIME.search(t) or ts(r["date"]) < since - datetime.timedelta(hours=24):
            continue
        if dup(t):
            continue
        ns += 1
        cands.append({"id": f"S{ns}", "title": t, "link": r["link"], "alts": alt_links(t, rows) if "news.google.com" in r["link"] else []})
        print(f"[S{ns}] {r['date'][5:10]} {r['source']} | {t}")
    if not ns:
        print("- 없음")
    print("\n## 이미 있는 소재의 새 소식(아직 안 만든 소재와 겹치는 기사, F번호로 fetch)")
    print("\n".join(follow) if follow else "- 없음")
    print("\n## 이미 추천한 것(최근 14일, 겹치면 빼기)")
    for d, t, dec, no in done:
        print(f"- {d[5:]} {no} {t} ({dec})")
    mv = made_videos()
    if mv:
        print("\n## 이미 만든 영상·접은 기획")
        print("- " + " / ".join(mv))
    json.dump({"round": rnd, "cands": cands}, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"\n(후보 {len(cands)}건. 본문은 `python scripts/pick_tool.py fetch <번호…>`)")
    # 11/8 주간 소재판: 보드가 기한순으로 정렬한다. 예약 작업 지시문에 없는 줄이라 여기서 알린다.
    print("(덧붙이기: 「새 소식」 중 기존 소재의 사실이 바뀌었으면(시행일 확정·금액 변경·1차 출처 공개·신청 창구 등) fetch로 확인한 뒤, "
          "저장 파일 맨 끝에 `## 추가` 묶음을 두고 `- <소재 날짜 YYYY-MM-DD> <번호> | <바뀐 사실 한두 문장, 출처>` 줄을 쓴다. "
          "같은 얘기를 되풀이한 기사는 덧붙이지 않는다. 새 소재가 없어도 덧붙일 것만 있으면 「보충 없음」 묶음 + 「## 추가」로 저장한다.)")
    print("(형식 추가: 신청 마감·시행일처럼 그날이 지나면 소재 가치가 떨어지는 날이 있으면, 각 소재의 「한 줄 요약」 바로 아래에 "
          "`- **기한:** YYYY-MM-DD` 한 줄을 넣는다. 원문에서 확인한 날짜만 쓰고, 없으면 그 줄을 뺀다.)")
    return 0


# ---------------- fetch ----------------
def get(url, data=None, headers=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), r.geturl(), r.headers.get_content_charset() or "utf-8"


def google_decode(url):
    """구글 뉴스 RSS 주소 → 원래 기사 주소(구글이 자바스크립트로 넘기는 것을 같은 방식으로 풀어 낸다)."""
    m = re.search(r"/articles/([^?/]+)", url)
    if not m:
        return None
    aid = m.group(1)
    page = get(f"https://news.google.com/rss/articles/{aid}")[0].decode("utf-8", "ignore")
    sg = re.search(r'data-n-a-sg="([^"]+)"', page)
    tm = re.search(r'data-n-a-ts="([^"]+)"', page)
    if not (sg and tm):
        return None
    inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
             f'"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{aid}",{tm.group(1)},"{sg.group(1)}"]')
    body = "f.req=" + urllib.parse.quote(json.dumps([[["Fbv4je", inner]]]))
    raw = get("https://news.google.com/_/DotsSplashUi/data/batchexecute", body.encode(),
              {"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})[0].decode("utf-8", "ignore")
    try:
        part = json.loads(raw.split("\n\n")[1])[:-2]
        return json.loads(part[0][2])[1]
    except Exception:
        return None


def text_of(page):
    page = re.sub(r"(?is)<(script|style|noscript|header|footer|nav|form)[^>]*>.*?</\1>", " ", page)
    page = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>", "\n", page)
    t = html.unescape(re.sub(r"<[^>]+>", " ", page))
    lines = [re.sub(r"[ \t\u00a0]+", " ", l).strip() for l in t.splitlines()]
    return "\n".join(l for l in lines if len(l) >= 15)   # 메뉴·버튼 같은 짧은 줄은 뺀다


def pdf_links(page, base):
    out = []
    # 금감원: 문서보기 링크의 fileName이 .pdf면 같은 번호의 내려받기 주소
    for m in re.finditer(r'docView/view\.do\?[^"]*?atchFileId=(\w+)&(?:amp;)?fileSn=(\d+)&(?:amp;)?fileName=[^"]*?\.pdf', page):
        out.append(urllib.parse.urljoin(base, f"/fss/cmmn/file/fileDown.do?atchFileId={m.group(1)}&fileSn={m.group(2)}&bbsId="))
    # 금융위·복지부·한국은행 등: 태그(주소·제목)나 글자에 .pdf가 보이는 내려받기 링크
    for m in re.finditer(r'<a\b([^>]*)>([^<]{0,120})', page):
        tag, txt = m.group(1), m.group(2)
        h = re.search(r'href="([^"]+)"', tag)
        if not h:
            continue
        href = html.unescape(h.group(1))
        if "viewer" in href or "customLayout" in href or href.startswith("#") or "javascript" in href or "docView" in href:
            continue
        if ".pdf" in (tag + txt).lower():
            u = urllib.parse.urljoin(base, href)
            if u not in out:
                out.append(u)
    return out[:2]


def pdf_text(url):
    try:
        import pypdfium2 as pdfium   # 이 PC·액션에 있는 PDF 글자 뽑기
    except ModuleNotFoundError:      # 클라우드 예약에는 없어서 한 번 설치한다(11/8)
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pypdfium2"], capture_output=True)
        import pypdfium2 as pdfium
    data = get(url, timeout=40)[0]
    if not data.startswith(b"%PDF"):
        return ""
    doc = pdfium.PdfDocument(io.BytesIO(data))
    return "\n".join(doc[i].get_textpage().get_text_range() for i in range(min(len(doc), 12)))


def fetch(ids, limit=3500, pdf_limit=4500):
    cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {"cands": []}
    by = {c["id"]: c for c in cache["cands"]}
    for x in ids:
        c = by.get(x, {"id": x, "title": x, "link": x, "alts": []})
        print(f"\n===== [{c['id']}] {c['title'][:80]}")
        urls = list(c.get("alts") or [])
        if "news.google.com" in c["link"]:   # 구글 주소는 풀어서 원래 기사로
            try:
                real = google_decode(c["link"])
            except Exception:
                real = None
            if real:
                urls.insert(0, real)
        else:
            urls.insert(0, c["link"])
        if not urls:
            print("(본문 주소를 못 찾음 — 다른 후보를 보거나 WebFetch로 검색)")
            continue
        for u in urls[:2]:
            try:
                raw, final, cs = get(u)
                page = raw.decode(cs, "ignore")
            except Exception as e:
                print(f"- 열기 실패 {u[:90]} ({e.__class__.__name__})")
                continue
            body = text_of(page)
            print(f"- 주소: {final}")
            print(body[:limit] + ("…(뒤 생략)" if len(body) > limit else ""))
            for p in pdf_links(page, final):
                try:
                    t = re.sub(r"[ \t]+", " ", pdf_text(p))
                except Exception as e:
                    print(f"- 첨부 PDF 실패 ({e.__class__.__name__})")
                    continue
                if t.strip():
                    print(f"\n- 첨부 PDF 글자 ({p[:80]}):")
                    print(t[:pdf_limit] + ("…(뒤 생략)" if len(t) > pdf_limit else ""))
                    break
            break


# ---------------- save ----------------
def save(path, titles=None):
    sec = open(path, encoding="utf-8").read().strip() + "\n"
    m = re.match(r"## (1차 추천|2차 보충) \(\d\d:\d\d\)", sec)
    if not m:
        print("오류: 파일 첫 줄이 「## 1차 추천 (HH:MM)」 또는 「## 2차 보충 (HH:MM)」이 아님")
        return 2
    rnd = m.group(1)[:2]
    adds = []
    ma = re.search(r"(?m)^## 추가\s*$", sec)
    if ma:
        for ln in sec[ma.end():].splitlines():
            a = re.match(r"-\s*(\d{4}-\d{2}-\d{2})\s+([①-⑩])\s*\|\s*(.+)$", ln.strip())
            if a:
                adds.append([NOW.strftime("%Y-%m-%dT%H:%M"), a.group(1), a.group(2), a.group(3).strip()])
            elif ln.strip():
                print(f"경고: 「## 추가」 줄 형식이 달라 건너뜀: {ln.strip()[:60]}")
        sec = sec[:ma.start()].rstrip() + "\n"
    sync()
    md = open(MD, encoding="utf-8").read().rstrip() + "\n\n" if os.path.exists(MD) else f"# {TODAY} 영상 소재\n\n"
    if f"## {m.group(1)}" in md:
        print(f"오류: 오늘 글에 이미 「{m.group(1)}」이 있음")
        return 2
    open(MD, "w", encoding="utf-8", newline="\n").write(md + sec)
    # 소재마다 번호·제목·시의성·기한(「- **기한:** YYYY-MM-DD」 줄)을 읽는다. 주간 소재판(뉴스 보드 추천 탭)이 기한순으로 쓴다(11/8).
    items = []
    for blk in re.split(r"(?m)^(?=### )", sec):
        h = re.match(r"### ([①-⑩])\s*(.*)", blk)
        if not h:
            continue
        tm = re.search(r"—\s*「([^」]+)」", h.group(2))
        tm = tm.group(1) if tm else ""
        tm = "급함" if tm.startswith("급함") else "시행일" if tm.startswith("시행일") else "상시"
        dl = re.search(r"\*\*기한:\*\*\s*(\d{4}-\d{2}-\d{2})", blk)
        items.append([h.group(1), re.sub(r"\s+—\s+.*$", "", h.group(2)).strip(), tm, dl.group(1) if dl else ""])
    names = [t.strip() for t in titles.split("|")] if titles else [it[1] for it in items]
    if names:
        with open(PICKS, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            for k, n in enumerate(names):
                no, _, tm, dl = items[k] if k < len(items) else ["", "", "", ""]
                w.writerow([TODAY, n, "후보", rnd, no, tm, dl])
    if adds:
        new = not os.path.exists(UPDATES)
        with open(UPDATES, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            if new:
                w.writerow(["at", "date", "no", "text"])
            w.writerows(adds)
    msg = f"briefs: {TODAY} {m.group(1)}" + ("" if names else "(보충 없음)") + (f" + 추가 {len(adds)}" if adds else "")
    sh("git", "add", MD, PICKS, *([UPDATES] if adds else []), check=True)
    sh("git", "commit", "-q", "-m", msg + "\n\nCo-Authored-By: Claude <noreply@anthropic.com>", check=True)
    p = push()
    print(f"저장: {os.path.relpath(MD, ROOT)} + picks.csv {len(names)}줄, 추가 {len(adds)}줄, 커밋「{msg}」, 푸시 {'성공' if not p.returncode else '실패: ' + p.stderr.strip()}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    if a[:1] == ["prep"]:
        sys.exit(prep())
    elif a[:1] == ["fetch"] and len(a) > 1:
        fetch(a[1:])
    elif a[:1] == ["save"] and len(a) > 1:
        t = a[a.index("--titles") + 1] if "--titles" in a else None
        sys.exit(save(a[1], t))
    else:
        print(__doc__)
