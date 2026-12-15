"""휴대폰 알림(ntfy). 11/3 사용자: 헤드라인으로 이슈를 계속 훑으려는 알림이라 좀 많아도 괜찮다.

  python scripts/notify.py news            # 수집 직후(news-collect 액션): 새 단독·속보·주목·관련 보도자료
  python scripts/notify.py picks <md 파일>  # (옛 방식) 추천 글이 올라오면: 1차 추천·2차 보충
  python scripts/notify.py summary <md 파일> <옛 md> <옛 updates.csv>  # 11/8~: 11시·17시 소재판 요약(새 소재·덧붙임·마감 임박)

받는 주제 이름은 깃허브 비밀값 NTFY_TOPIC에만 둔다(공개 저장소라 코드에 적으면 누구나 구독한다).
알림 하나에 헤드라인 하나, 누르면 기사가 열린다. 같은 사건은 한 번만 보낸다(news/notified.json).
속보는 한 번에 들어온 것 중 같은 소식끼리 한 통으로 합치고, 본문에 합친 기사 제목을 모두 적는다(11/4).
보낸 뒤 3시간 안에 들어온 같은 소식 기사는 다시 알리지 않는다(11/5, FOLLOW_H).
"""
import csv
import datetime
import json
import os
import re
import sys
import time
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NEWS = os.path.join(ROOT, "news")
STATE = os.path.join(NEWS, "notified.json")
LIFE_MIN = 3   # 생활·사회 알림은 돈 낱말 점수 3 이상만(병원·신청 같은 약한 말 하나로는 안 보냄, 11/5)
BOARD_URL = "https://rkrjrl-ctrl.github.io/claude_drive/news.html"
KST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime.now(KST)
TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")

WINDOW_H = int(os.environ.get("NTFY_WINDOW_H", 8))     # 이 시간 안에 들어온 것만 본다(액션이 2시간마다지만 예약이 몇 시간 늦기도 해서 넉넉히)
HOT_MEDIA = 3     # 이만큼 많은 매체가 다룬 사건이면 「주목」 알림(보드 표시는 8곳, 11/4 사용자 요청으로 5→3)
FOLLOW_H = 3      # 속보를 보낸 뒤 이 시간 안에 들어온 같은 소식 기사는 다시 알리지 않는다(11/5)
MAX_PER_RUN = int(os.environ.get("NTFY_MAX", 30)) # 한 번에 이보다 많으면 나머지는 「외 N건」 한 통으로
TAG = re.compile(r"^\s*[\[【(<]\s*(단독|속보)[^\]】)>]*[\]】)>]?\s*")
# 시장이 크게 흔들린 것(주목 알림에서 매일 나오는 시황을 거를 때 쓴다)
BIG = re.compile(r"사이드카|서킷\s*브레이커|기준\s*금리|금통위|금리\s*(인하|인상|동결)|"
                 r"(코스피|코스닥|나스닥|다우|S&P).{0,25}?([3-9]|\d{2})(\.\d+)?\s*%\s*대?\s*(급락|폭락|급등|폭등)")
MARKET = re.compile(r"증시|코스피|코스닥|나스닥|다우|S&P|국제유가|유가|환율|금값|국채|채권|외환|비트코인|프리뷰|시황|마감|출발")
# 시장 「제도」가 바뀌는 소식(12/7 사용자: 나스닥 23시간 거래가 「나스닥」 때문에 시황으로 빠졌다 → 「제도 변경도 남기기 예외」).
# 제목에 시황 낱말이 있어도 이 말이 있으면 시황으로 보지 않는다(추천 후보·주목 알림·많이 다룸·속보 시황 묶음 모두).
RULE = re.compile(r"거래\s*시간|\d+\s*시간\s*(거래|매매|운영|개장)|하루\s*2[34]\s*시간|23/5|주간\s*거래|야간\s*(거래|시장)|"
                  r"서머\s*타임|썸머\s*타임|일광\s*절약|개장\s*시간|정규장|휴장|결제\s*주기|T\+1|양도세|배당소득세|분리\s*과세|금투세|거래세|"
                  r"증거금|공매도\s*(재개|금지|허용|전면)|가격\s*제한폭|상장\s*요건|제도|시행|도입|개편|의무화|허용|폐지|법\s*개정|개정안")


# 12/15 점검: FOMC 주간에 「뉴욕증시, 금리 인상에도 혼조 마감」 같은 시황이 「금리 인상」 한마디로 BIG에 걸려 일주일 15통쯤 「주목」으로 나갔다.
# 금리 결정 기사 자체는 남기고, 시황 기사(증시·마감·혼조 등)에 금리 말이 섞인 것은 시장이 크게 흔들린 것(사이드카·지수 3% 넘게)만 남긴다.
SHOCK = re.compile(r"사이드카|서킷\s*브레이커|(코스피|코스닥|나스닥|다우|S&P).{0,25}?([3-9]|\d{2})(\.\d+)?\s*%\s*대?\s*(급락|폭락|급등|폭등)")
WRAP = re.compile(r"증시|마감|출발|혼조|장중|개장|장초반|반등|강세|약세|국채|금값|비트코인|달러|환율|기술주|반도체주")


def big_market(t):
    return bool(SHOCK.search(t) or (BIG.search(t) and not WRAP.search(t)))


def is_rule(t):
    return bool(RULE.search(t))
TRACK = {"INS": "보험·의료", "INV": "투자·경제", "LIFE": "생활·사회", "ETC": "일반"}
STOP = {"속보", "단독", "종합", "영상", "포토", "사진", "오늘", "내일", "올해", "이번", "관련", "대한", "위해", "통해"}


def tokens(title):
    return {t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", title) if t not in STOP}


def same(a, b):
    """fetch_news.cluster와 같은 기준: 단어 겹침 0.3 이상이거나 4단어 이상 공유."""
    u, i = a | b, len(a & b)
    return bool(u) and (i / len(u) >= 0.3 or i >= 4)


def ts(s):
    s = s.strip()
    if len(s) == 10:
        s += "T00:00+09:00"
    try:
        d = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=KST)


def send(title, message, click, tags=(), priority=3, actions=None, delay=None):
    """delay: ntfy 예약 발송(유닉스 시각 문자열 등). 12/5 무순위 알림을 새벽이 아니라 아침에 받으려고 더함."""
    if os.environ.get("NTFY_DRY"):   # 시험: 보내지 않고 화면에만
        print(f"[{title}] {message} → {click[:60]}" + (f" (도착 {delay})" if delay else ""))
        for a in actions or []:
            print(f"  버튼 「{a['label']}」 → {a['url'][:60]}")
        return
    body = {"topic": TOPIC, "title": title[:250], "message": message[:1300], "click": click,
            "tags": list(tags), "priority": priority}
    if actions:
        body["actions"] = actions[:3]   # ntfy는 버튼 3개까지
    if delay:
        body["delay"] = str(delay)
    req = urllib.request.Request(SERVER, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    # 12/8: 한 번 실패하면 5초 쉬고 한 번 더 보낸다(12/7 12시 러너 네트워크 오류로 3통이 빠짐)
    for i in range(2):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                r.read()
            return
        except Exception:
            if i:
                raise
            time.sleep(5)


# ---------------- 속보 묶음(11/4 시험) ----------------
# 한 번에 들어온 속보를 알림 한 통에 줄 목록으로 담는다. 같은 사건은 한 줄로 합치고 「외 N건」을 붙인다.
# 잘못 합쳐져도 첫 줄과 건수는 남으니, 같은 사건을 빼는 방식보다 잃는 게 적다.
DIGEST_LINES = 12
RARE_DF = 0.006   # 최근 기사 제목에서 이 비율보다 드물게 나온 단어만 「사건을 가리키는 단어」로 본다


def word_df():
    """이번 달·지난달 기사 제목의 단어별 출현 비율(흔한 단어를 거를 때 쓴다)."""
    df, n = {}, 0
    for m in sorted({NOW.strftime("%Y-%m"), (NOW - datetime.timedelta(days=20)).strftime("%Y-%m")}):
        p = os.path.join(NEWS, m + ".csv")
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                n += 1
                for t in tokens(TAG.sub("", r.get("title", ""))):
                    df[t] = df.get(t, 0) + 1
    return {t: c / max(n, 1) for t, c in df.items()}


def words(title):
    return {t for t in tokens(title) if not any(ch.isdigit() for ch in t)}   # 숫자 조각은 사건과 상관없이 자주 겹친다


# 같은 묶음 안에서 값이 다르면 다른 소식이다(11/4 미국 중간선거: 「민주당 승리 예측」만 겹쳐 텍사스·캔자스·아이오와가 한 통이 됐다)
KINDS = [
    ("지역", "앨라배마 알래스카 애리조나 아칸소 캘리포니아 콜로라도 코네티컷 델라웨어 플로리다 조지아 하와이 아이다호 일리노이 "
             "인디애나 아이오와 캔자스 켄터키 루이지애나 메인주 메릴랜드 매사추세츠 미시간 미네소타 미시시피 미주리 몬태나 네브래스카 "
             "네바다 뉴햄프셔 뉴저지 뉴멕시코 뉴욕주 노스캐롤라이나 노스다코타 오하이오 오클라호마 오리건 펜실베이니아 로드아일랜드 "
             "사우스캐롤라이나 사우스다코타 테네시 텍사스 유타 버몬트 버지니아 워싱턴주 웨스트버지니아 위스콘신 와이오밍".split()),
    ("의회", ["상원", "하원", "주지사"]),
    ("시장", ["코스피", "코스닥", "나스닥", "다우", "환율", "국채", "유가", "금값", "비트코인"]),
]


def marks(ws):
    out = {}
    for kind, keys in KINDS:
        hit = {k for k in keys if any(k in t for t in ws)}
        if "버지니아" in hit and "웨스트버지니아" in hit:
            hit.discard("버지니아")
        if hit:
            out[kind] = hit
    return out


def conflict(a, b):
    ma, mb = marks(a), marks(b)
    return any(k in mb and ma[k] != mb[k] for k in ma)


def same_event(a, b, df):
    """같은 사건인가: 4단어 이상 겹치거나, 3단어 이상이면서 겹침 0.3 이상이거나, 드문 단어가 2개 이상 겹치면.
    (짧은 시황 제목은 「오른·마감」 두 단어만으로 0.3을 넘어 환율과 코스닥이 묶였다)
    단, 두 제목에 같은 종류(주 이름·상원/하원·지수)의 다른 값이 있으면 다른 소식으로 본다."""
    if conflict(a, b):
        return False
    u, i = a | b, len(a & b)
    if i >= 4 or (i >= 3 and i / len(u) >= 0.3):
        return True
    return sum(1 for t in a & b if df.get(t, 0) <= RARE_DF) >= 2


# 시황 속보: 지수·환율의 개장·마감·장중 등락. 한 번에 들어온 것은 내용이 달라도 「시황」 한 통으로 합친다
# (11/4 사용자 「코스피로 묶인 거면 한 번에 봐도 문제 될 건 없어」 「그래도 괜찮을 거 같아」)
MARKET_BREAK = re.compile(r"(코스피|코스닥|환율|나스닥|다우|S&P|뉴욕증시|니케이|닛케이|항셍|상하이)"
                          r".{0,40}?(개장|출발|마감|장중|하락\s*전환|상승\s*전환|붕괴|돌파|회복|하회|상회|혼조|급락|급등|\d+\s*(p|포인트|원|%))")


def is_market(msg):
    return bool(MARKET_BREAK.search(msg)) and "상장" not in msg and not is_rule(msg)   # 개별 종목 상장 소식·제도 변경은 시황이 아님


def nodigit(ws):
    return {t for t in ws if not any(ch.isdigit() for ch in t)}


def similar(w, t, y, ty, df):
    """같은 소식인가(묶을 때·이미 보냈는지 볼 때 같이 쓴다). w·y는 숫자 뺀 단어, t·ty는 숫자 포함 단어."""
    return same_event(w, y, df) or same(t, ty)


def fits(w, t, members, df):
    """묶음(members=[(단어, 단어+숫자), ...])에 붙일 수 있나: 어느 기사와든 비슷하고, 어느 기사와도 주 이름 등이 다르지 않으면.
    (11/5 사용자 「뉴스 합치기가 안 되고 있다」: 첫 기사와만 견주어 「경상흑자 600억달러 첫 돌파」가 「9월 경상수지 614억달러」와 따로 갔다.
    하루치를 꼬리 물기로 다 잇는 방식은 미국 선거 속보 48건이 한 묶음이 되어 쓰지 않는다)"""
    return (any(similar(w, t, y, ty, df) for y, ty in members)
            and not any(conflict(w, y) for y, _ in members))


# 금액이 같으면 같은 소식(12/1 사용자: 11월 수출 속보가 5통으로 따로 왔다).
# 「弗/달러」「1,216억/1216억」「1216.4억/1216억」을 맞춘 뒤, 특징 있는 금액(숫자 3자리 이상, 100억·2000조처럼 딱 떨어지는 값 제외)만 본다
AMOUNT = re.compile(r"\d+조\s*\d+(?:\.\d+)?억|\d+(?:\.\d+)?[조억]")


def norm(title):
    return re.sub(r"(?<=\d),(?=\d)", "", title).replace("弗", "달러")


def amounts(title):
    out = set()
    for a in AMOUNT.findall(norm(title)):
        a = re.sub(r"\s+", "", re.sub(r"\.\d+(?=억)", "", a))
        if len(re.sub(r"\D", "", a)) >= 3 and not re.fullmatch(r"[1-9]0+[조억]", a):
            out.add(a)
    return out


def same_amount(a, b):
    """같은 금액 + 숫자 뺀 낱말 하나 이상이 겹치면 같은 소식."""
    return bool(amounts(a) & amounts(b)) and bool(words(norm(a)) & words(norm(b)))


# 우리나라 수출입 발표(매달 1·11·21일쯤): 수출·반도체 수출·무역수지는 제목이 달라도 「수출입」 한 통(12/1 사용자 「1 2 하자」)
TRADE = re.compile(r"수출.{0,25}(달러|%)|무역\s*(수지|흑자|적자).{0,25}(달러|흑자|적자)")
TRADE_WHEN = re.compile(r"\d{1,2}월|지난달|올해|누적|무역\s*(수지|흑자|적자)")
TRADE_NOT = re.compile(r"중국|中|미국|美|일본|日|대만|베트남|독일|유럽|EU|경상")


def is_trade(msg):
    m = norm(msg)
    return bool(TRADE.search(m) and TRADE_WHEN.search(m)) and not TRADE_NOT.search(m)


# 같은 사람의 발언 속보(12/15 사용자 「중복이 너무 많아」: 李대통령 발언 속보 3건이 「반도체 투자」 한 통 + 「같은 소식 2건」 한 통으로 따로 왔다).
# 제목이 「말한 사람 "…"」 꼴이면 그 사람 이름으로 본다
SPEAKER = re.compile(r"^\s*([^\"“”'‘’\s][^\"“”'‘’]{0,11}?)\s*[\"“'‘]")


def speaker(msg):
    m = SPEAKER.match(TAG.sub("", msg))
    return re.sub(r"\s+", "", m.group(1)) if m else None


def merge_groups(groups):
    """나뉜 묶음을 다시 합친다: 같은 금액이 있거나 둘 다 수출입 발표거나 같은 사람의 발언이면.
    시황 묶음과, 지역·의회·시장이 다른 묶음은 합치지 않는다."""
    groups = [list(g) for g in groups]
    i = 0
    while i < len(groups):
        j = i + 1
        while j < len(groups):
            a, b = groups[i], groups[j]
            if (not a[0][0].get("market") and not b[0][0].get("market")
                    and not any(conflict(w, y) for _, w in a for _, y in b)
                    and any(same_amount(x["msg"], z["msg"]) or (is_trade(x["msg"]) and is_trade(z["msg"]))
                            or (speaker(x["msg"]) and speaker(x["msg"]) == speaker(z["msg"]))
                            for x, _ in a for z, _ in b)):
                a += groups.pop(j)
                j = i + 1   # 커진 묶음으로 처음부터 다시 견준다
            else:
                j += 1
        i += 1
    return groups


def group_events(cands, df=None):
    """같은 소식끼리 묶는다. 반환: [[(후보, 단어집합), ...], ...] (첫 기사가 대표).
    시황 속보는 모두 한 묶음(묶음 첫 항목에 market=True 표시)."""
    df = df if df is not None else word_df()
    groups, market = [], None
    for c in cands:
        w = words(c["msg"])
        if is_market(c["msg"]):
            if market is None:
                market = [(dict(c, market=True), w)]
                groups.append(market)
            else:
                market.append((c, w))
            continue
        t = tokens(c["msg"])
        for g in groups:
            if g is market:
                continue
            if fits(w, t, [(y, tokens(x["msg"])) for x, y in g], df):
                g.append((c, w))
                break
        else:
            groups.append([(c, w)])
    # 시황이 하나뿐이면 같은 소식 묶음에 붙인다(11/5: 「코스피 4% 급락에 매도 사이드카」만 시황으로 빠져 사이드카 묶음과 따로 갔다)
    if market is not None and len(market) == 1:
        c0, w0 = market[0]
        for g in groups:
            if g is not market and fits(w0, tokens(c0["msg"]), [(y, tokens(x["msg"])) for x, y in g], df):
                g.append((dict(c0, market=False), w0))
                groups.remove(market)
                break
    return merge_groups(groups)


def event_message(kind, g):
    """같은 소식 묶음 하나 → 알림 한 통. 합친 기사 제목을 본문에 모두 적는다(11/4 사용자 「한 알림에서 제목은 확인 가능하게」).
    반환: (제목, 본문, 누르면 열 주소, 버튼)"""
    c = g[0][0]
    track = TRACK.get(c.get("track"), "")
    if len(g) == 1:
        return f"[{kind}] {track} · {c['source']}", c["msg"], c["link"], None
    lines, size = [], 0
    for x, _ in g:
        line = f"· {x['msg']} ({x['source']})"
        if size + len(line.encode("utf-8")) > 3600:   # ntfy 본문은 4KB까지
            lines.append(f"… 외 {len(g) - len(lines)}건")
            break
        lines.append(line)
        size += len(line.encode("utf-8")) + 1
    actions = [{"action": "view", "label": x["source"][:20], "url": x["link"]} for x, _ in g[:3]]
    trade = all(is_trade(x["msg"]) for x, _ in g)
    label = f"시황 {len(g)}건" if c.get("market") else (f"수출입 {len(g)}건" if trade else f"같은 소식 {len(g)}건")
    return f"[{kind}] {track} · {label}", "\n".join(lines), c["link"], actions


def digest(cands, label):
    """속보 여러 건 → 한 통(제목, 본문, 버튼). cands는 시간 순."""
    groups = group_events(cands)
    lines, size = [], 0
    for i, g in enumerate(groups):
        line = "· " + g[0][0]["msg"] + (f" (외 {len(g) - 1}건)" if len(g) > 1 else "")
        if i >= DIGEST_LINES or size + len(line.encode("utf-8")) > 3600:   # ntfy 본문은 4KB까지
            lines.append(f"… 외 {len(groups) - i}건은 뉴스 보드에서")
            break
        lines.append(line)
        size += len(line.encode("utf-8")) + 1
    title = f"속보 {len(cands)}건 · {label}" + (f" (같은 소식 묶어 {len(groups)}줄)" if len(groups) < len(cands) else "")
    actions = [{"action": "view", "label": g[0][0]["msg"][:18], "url": g[0][0]["link"]} for g in groups[:3]]
    return title, "\n".join(lines), actions


def run_digest_test(start, end, mode="each"):
    """지난 기사로 시험 알림을 보낸다(보낸 기록 notified.json은 건드리지 않음).
    each: 같은 소식만 합쳐 소식마다 한 통(11/4 사용자 「비슷해 보이는 것들만 묶어서」), one: 전부 한 통."""
    a, b = ts(start), ts(end)
    cands = []
    for r in sorted(recent_rows(a), key=lambda r: r["date"]):
        d = ts(r["date"])
        m = TAG.match(r["title"])
        if not (m and m.group(1) == "속보" and d and d < b) or r.get("via") in ("gov", "intl"):
            continue
        head = re.sub(r"\s+-\s+[^-]{1,20}$", "", r["title"][m.end():].strip() or r["title"])
        cands.append({"msg": head, "link": r["link"], "source": r["source"], "track": r.get("track")})
    if not cands:
        print("그 시간에 속보가 없음"); return
    if mode == "each":
        groups = group_events(cands)
        for g in groups:
            title, msg, click, actions = event_message("속보·시험", g)
            send(title, msg, click, ["zap"], actions=actions)
        print(f"시험 알림 보냄: 속보 {len(cands)}건 → {len(groups)}통")
        return
    title, msg, actions = digest(cands, f"{b.hour}시 시험")
    send(title, msg, BOARD_URL, ["zap"], actions=actions)
    print("시험 묶음 알림 보냄:", title)


# ---------------- 뉴스 ----------------
def recent_rows(since):
    names = {NOW.strftime("%Y-%m"), (NOW - datetime.timedelta(hours=WINDOW_H)).strftime("%Y-%m")}
    out = []
    for n in sorted(names):
        p = os.path.join(NEWS, n + ".csv")
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                d = ts(r.get("date", ""))
                if d and d >= since:
                    out.append(r)
    return out


# 12/2 사용자 「뉴스알람하는기준도 조정해줘」 「안쓰는것중에서도 필히 알아야할게 있으면 적용해」
# 홍보 기사(신한라이프 안내 개선이 하루 4번, 감사패)와 잡코인은 빼고, 돈 낱말이 없어도 여러 주요 매체가 다룬 일은 분야를 가리지 않고 알린다.
PR2 = re.compile(r"감사패|표창|수상\b|우수기관|인정기업|고객\s*컨설턴트|고객\s*(의견|기준|관점)|누적\s*가입|챌린지|캠페인|이벤트|페스타|FESTA|프로모션|업무\s*협약|MOU|후원|기부(?!터)|간담회|발표회|"
                 r"(서비스|상품|특약|요금제|ETF|카드|보험|예금|연금’?)\s*(출시|개시|선보|오픈)|(생명|라이프|화재|손보|증권|은행|뱅크|페이|카드),.{0,40}(개시|출시|선정|선보|오픈)")
PR_KEEP = re.compile(r"제재|위반|과태료|과징금|유출|해킹|금감원|금융위|공정위|소송|분쟁|환급|금리|인하|인상|파산|횡령")   # 이런 말이 있으면 홍보로 보지 않는다
COIN = re.compile(r"XRP|리플\(|리플[,·]|이더리움|솔라나|도지코인|알트코인|밈코인|코인시장")
TRIVIA = re.compile(r"포토|화보|운세|전적\]|순위\]|라인업|\[게시판|\[인사|\[부고|열애|득녀|득남|결혼설|시청률|로또")
BIG_MEDIA = 6      # 생활·돈·안전에 닿는 일은 주요 매체(직접 받는 RSS) 이만큼이 다루면 알린다
MUST_MEDIA = 10    # 그 밖(정치·사건·북한 등)은 이만큼이 다뤄야 「꼭 볼 것」으로 알린다
BIG_PER_RUN = 3    # 한 번에 이만큼까지
NEAR = re.compile(r"세금|세제|공제|종부세|상속|증여|연금|건강보험|건보|보험|예산|지원금|배당|대출|금리|집값|주택|전세|월세|청약|부동산|임금|정년|실업급여|물가|요금|가격|관세|수출|일자리|고용|통신비|의료비|실손|퇴직|소득|"
                  r"산불|지진|태풍|폭설|한파|폭우|홍수|대피|재난|감염병|독감|백신|리콜|식중독|정전|화재|붕괴|보이스피싱|피싱|사기|유출|해킹|파업|수능|입시|출생|건강|신약|치료제")


def is_pr(t):
    return bool(PR2.search(t)) and not PR_KEEP.search(t)


# 12/2 사용자 「대통령 시장 방문은 쓰레기야」: 정치인 동정(방문·시찰·인사·발언 공방)은 뺀다. 무엇이 정해졌거나 재난이면 남긴다
ACTOR = re.compile("대통령|총리|장관|차관|지사|시장은|시장이|의원|대표|최고위원|청와대|靑|李|오세훈|김민석|김은혜|추미애|민주당|국민의힘|국힘|개혁신당|與|野|여당|야당")
FLUFF = re.compile("방문|시찰|순방|찾아|깜짝|현장.{0,6}점검|등산화|라벨|임명|지명|내정|재가|사과|비판|직격|저격|반박|공방|단식|지지율|확신|아이디어|발언|일침|분노|호소|촉구|위로|축하|행보|민심|만찬|오찬|회동|악수")
DECIDED = re.compile("확정|통과|의결|가결|부결|시행|도입|금지|폐지|개편안|인상|인하|동결|발표|선포|산불|지진|재난|사망|계엄|파병|체결|타결|선고")


def is_fluff(t):
    if re.search("깡패|막말|망언|거지 되|불륜|칸쿤|캉쿤", t): return True
    return bool(ACTOR.search(t) and FLUFF.search(t)) and not DECIDED.search(t)


def big_events(since, end=None):
    """직접 받는 매체(RSS) 기사만 묶어, 많은 매체가 다룬 사건을 뽑는다. 반환: [(매체 수, 대표 기사)]"""
    rs = [r for r in recent_rows(since) if (r.get("via") or "").startswith("rss") and not TRIVIA.search(r["title"])
          and not is_pr(r["title"]) and not is_fluff(r["title"]) and not COIN.search(r["title"]) and (is_rule(r["title"]) or not MARKET_BREAK.search(r["title"]))
          and (end is None or ts(r["date"]) <= end)]
    df, idx = {}, {}
    for i, r in enumerate(rs):
        r["_w"] = {t[:3] for t in words(TAG.sub("", r["title"]))}
        for t in r["_w"]:
            idx.setdefault(t, []).append(i)
    out, used = [], set()
    for i, r in enumerate(rs):
        n = {}
        for t in r["_w"]:
            if len(idx[t]) <= 80:
                for j in idx[t]:
                    n[j] = n.get(j, 0) + 1
        js = {j for j, k in n.items() if k >= 3} | {i}
        out.append((len({rs[j]["source"].split()[0] for j in js}), -i, i, js))
    res = []
    for m, _, i, js in sorted(out, reverse=True):
        if m < BIG_MEDIA:
            break
        if i in used or len(js & used) > len(js) * 0.3:
            used |= js
            continue
        used |= js
        if m >= (BIG_MEDIA if NEAR.search(rs[i]["title"]) else MUST_MEDIA):
            res.append((m, rs[i]))
    res.sort(key=lambda x: (not NEAR.search(x[1]["title"]), -x[0]))   # 한 번에 3건이라 생활·돈·안전을 먼저
    return res


def candidates():
    since = NOW - datetime.timedelta(hours=WINDOW_H)
    out = []
    try:
        with open(os.path.join(NEWS, "board.json"), encoding="utf-8") as f:
            board = json.load(f)
    except (OSError, ValueError):
        board = {"tracks": {}, "gov": []}
    rel = board.get("govRel", 3)
    # 1) 기관 보도자료(생활 관련만)
    for r in board.get("gov", []):
        d = ts(r.get("date", ""))
        if d and d >= since and (r.get("rel") is None or r["rel"] >= rel):
            out.append({"kind": "gov", "title": f"보도자료 · {r['source'].replace(' 보도자료', '')}",
                        "msg": r["title"], "link": r["link"], "tags": ["page_facing_up"], "key": r["title"]})
    # 2) 단독·속보(묶기 전 기사 그대로)
    for r in sorted(recent_rows(since), key=lambda r: r["date"]):
        if r.get("via") in ("gov", "intl"):
            continue
        m = TAG.match(r["title"])
        if not m:
            continue
        kind = m.group(1)
        if r.get("track") in ("LIFE", "ETC") and int(r.get("score") or 0) < LIFE_MIN:
            continue   # 생활·사회·일반 단독·속보는 돈과 이어지는 낱말이 있을 때만(정치 발언·사건 사고는 보드에서만, 11/5 사용자 「중간안」)
        head = r["title"][m.end():].strip() or r["title"]
        head = re.sub(r"\s+-\s+[^-]{1,20}$", "", head)   # 끝의 「 - 매체명」
        if COIN.search(head) or is_pr(head) or is_fluff(head) or TRIVIA.search(head):
            continue   # 잡코인·홍보·연예(12/2)
        # 투자·경제 속보도 모두 보낸다(11/4 사용자 요청, 전에는 시장이 크게 흔들린 것만)
        out.append({"kind": kind, "title": f"[{kind}] {TRACK.get(r.get('track'), '')} · {r['source']}",
                    "msg": head, "link": r["link"], "tags": ["pushpin" if kind == "단독" else "zap"],
                    "key": head, "source": r["source"], "track": r.get("track")})
    # 3) 주목: 여러 매체가 다룬 사건(홍보성 제외)
    for t in ("INS", "INV", "LIFE"):
        for g in board.get("tracks", {}).get(t, []):
            if t == "LIFE" and (g.get("score") or 0) < LIFE_MIN:
                continue   # 생활·사회 주목은 돈과 이어지는 낱말이 있는 것만(정치·사건 큰 소식은 보드에서, 11/5)
            d, d0 = ts(g.get("last", "")), ts(g.get("first", ""))
            if not (d and d >= since and d0 and d0 >= NOW - datetime.timedelta(hours=48)):
                continue   # 며칠 지난 사건은 기사가 하나 더 붙어도 다시 알리지 않는다
            if t == "INV" and MARKET.search(g["title"]) and not big_market(g["title"]) and not is_rule(g["title"]):
                continue   # 매일 나오는 시황(뉴욕증시 마감 등)은 시장이 크게 흔들린 것만, 제도 변경은 남김(12/7)
            if is_pr(g["title"]) or is_fluff(g["title"]) or COIN.search(g["title"]):
                continue   # 홍보·잡코인(12/2)
            if g.get("media", 0) >= HOT_MEDIA and not g.get("pr"):
                out.append({"kind": "주목", "title": f"주목 · {TRACK[t]} · {g['media']}개 매체",
                            "msg": TAG.sub("", g["title"]).strip(), "link": g["link"], "tags": ["fire"],
                            "key": g["title"]})
    # 4) 많이 다룬 일: 돈 낱말이 없어도 여러 주요 매체가 다룬 사건(12/2). 위 주목과 같은 일은 seen()이 거른다
    for m, r in big_events(since)[:12]:
        head = re.sub(r"\s+-\s+[^-]{1,20}$", "", TAG.sub("", r["title"]).strip())
        out.append({"kind": "크게", "title": f"{'꼭 볼 것' if m >= MUST_MEDIA else '많이 다룸'} · 주요 매체 {m}곳",
                    "msg": head, "link": r["link"], "tags": ["rotating_light" if m >= MUST_MEDIA else "fire"], "key": head})
    return out


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_state(items):
    keep = NOW - datetime.timedelta(days=8)
    items = [x for x in items if (ts(x["t"]) or NOW) >= keep]
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"updated": NOW.isoformat(timespec="minutes"), "items": items}, f, ensure_ascii=False, indent=0)


def seen(c, items, df=None):
    """이미 보낸 것인가. 링크가 같거나, 비슷한 제목을 최근에 보냈으면 같은 사건으로 본다.
    12/15 사용자 「중복이 너무 많아」 「전체적으로 점검해봐」: 지난 일주일 517통 중 약 90통이 하루 안에 같은 일을 다시 알렸다
    (보험약관 190쪽 5통, 기초연금 차등 3통, 퇴직연금 담합 3통, 간병비 4통). 그래서
    ① 종류가 달라도 하루 안 같은 일은 다시 보내지 않는다(전에는 속보·단독·보도자료로 보낸 일이 「주목」이 되면 한 번 더 보냄)
    ② 제목 낱말 겹침만 보던 것을 속보 묶기와 같은 기준(드문 낱말 겹침, same_event)으로도 본다. 시황은 날마다 새 소식이라 예전 기준만."""
    tok = tokens(c["key"])
    w = nodigit(tok)
    mkt = is_market(c.get("msg") or c["key"])
    for x in items:
        if x["link"] == c["link"]:
            return True
        age = (NOW - (ts(x["t"]) or NOW)).total_seconds() / 3600
        # 주목은 주목끼리 48시간, 나머지는 종류 상관없이 하루
        limit = 48 if c["kind"] == "주목" and x["kind"] == "주목" else 24   # 12/15 사용자: 3일→48시간(보드 묶음이 사는 기간)
        # 앞서 보낸 「주목」(전망·예고 기사 묶음)은 뒤에 나온 속보·단독을 막지 않는다(12/10 연준 「기준금리 인상」 속보가 전날 「인상 가능성」 주목에 막힐 뻔했다)
        if c["kind"] in ("속보", "단독") and x["kind"] == "주목":
            continue
        # 속보는 「발의 → 표결 → 가결」처럼 진행이 이어지므로 새 기준을 쓰지 않는다(후속 기사는 run_news의 FOLLOW_H 묶음이 거른다)
        if (df is not None and not mkt and c["kind"] != "속보" and 0 <= age < limit
                and same_event(w, nodigit(set(x["tok"])), df) and not new_step(c["key"], x["tok"])
                # 「국민연금·보험료」 「고객·유출」처럼 흔한 말만 겹친 다른 일은 막지 않게, 꽤 드문 말(1만 건에 15건 이하)이 하나는 겹쳐야 한다
                and any(df.get(t, 0) <= 0.0015 for t in w & nodigit(set(x["tok"])))):
            return True
        if c["kind"] == "크게":   # 같은 사건의 다음 기사(세종 중학교, 법관대표회의)는 하루 안에 다시 알리지 않는다
            if age <= 24 and (same(tok, set(x["tok"])) or (x["kind"] == "크게" and len(stem3(tok) & stem3(x["tok"])) >= 2)):
                return True
            continue
        if age <= limit and same(tok, set(x["tok"])):
            return True
    return False


# 새 진행(가결·선고·발표 등)이 제목에 처음 나오면 같은 일이라도 다시 알린다
STEP = re.compile(r"가결|부결|통과|의결|선고|확정|타결|합의|결정|발표|시행|인상|인하|동결|체포|구속|기소|사퇴|사망|철회|무산")


def new_step(key, old_tok):
    return bool(set(STEP.findall(key)) - set(STEP.findall(" ".join(old_tok))))


def stem3(ts_):
    return {t[:2] for t in ts_ if not any(ch.isdigit() for ch in t)} - {"정부", "대통", "이대", "경찰", "오늘", "서울", "한국", "추진", "논란", "최대", "역대", "내년", "국민"}


def run_news():
    state = load_state()
    first = state is None
    items = [] if first else state.get("items", [])
    prev = list(items)   # 지난 실행까지 보낸 것
    df = word_df()
    # 처음 보낸 지 FOLLOW_H시간 안 된 속보 묶음(g = 묶음 대표 링크). 시황은 시간마다 내용이 달라 넣지 않는다.
    # 오래 열어 두면 「특검법 소위 의결 → 법사위 통과 → 본회의 상정」 같은 새 진행이 막혀서 짧게 둔다
    past, start = {}, {}
    for x in prev:
        if x["kind"] == "속보" and not x.get("m") and ts(x["t"]):
            gid, tk = x.get("g") or x["link"], set(x["tok"])
            past.setdefault(gid, []).append((nodigit(tk), tk))
            start[gid] = min(start.get(gid, ts(x["t"])), ts(x["t"]))
    past = {g: ms for g, ms in past.items() if (NOW - start[g]).total_seconds() <= FOLLOW_H * 3600}
    todo, rec, big_n = [], {}, 0
    for c in candidates():
        item = {"kind": c["kind"], "link": c["link"], "t": NOW.isoformat(timespec="minutes"), "tok": sorted(tokens(c["key"]))}
        if c["kind"] == "속보":
            # 속보는 지난 실행에 보낸 것과만 견준다. 이번에 같이 들어온 같은 소식은 버리지 않고 아래에서 한 통으로 합친다
            # (11/5: 8시 경상수지 기사 9개 중 4개가 여기서 버려지고 나머지가 3통으로 따로 갔다)
            if any(x["link"] == c["link"] for x in prev):
                continue
            market = is_market(c["msg"])
            if not market:
                w, t = words(c["msg"]), tokens(c["msg"])
                hit = next((gid for gid, ms in past.items() if fits(w, t, ms, df)), None)
                if hit:   # 지난 실행에 보낸 소식의 후속 기사: 알리지 않고 그 묶음에 적어 둔다
                    item["g"] = hit
                    past[hit].append((w, t))
                    items.append(item)
                    continue
            if seen(c, prev, df):   # 하루 안에 같은 일을 보냈으면(종류 상관없이)
                continue
            if market:
                item["m"] = 1
            rec[c["link"]] = item
        elif seen(c, items, df):
            continue
        if c["kind"] == "크게":
            if big_n >= BIG_PER_RUN:
                continue   # 남은 것은 적어 두지 않아 다음 실행에서 다시 본다
            big_n += 1
        items.append(item)
        todo.append(c)
    if first:   # 처음 한 번은 지금 있는 것을 「보낸 것」으로만 적어 둔다(지난 기사가 한꺼번에 쏟아지지 않게)
        save_state(items)
        print(f"처음 실행: 알림 없이 {len(todo)}건을 보낸 것으로 기록")
        return
    if not TOPIC:
        print(f"NTFY_TOPIC이 없어 알림을 건너뜀(보낼 것 {len(todo)}건)")
        save_state(items)
        return
    order = {"크게": 0, "gov": 1, "단독": 2, "속보": 3, "주목": 4}
    todo.sort(key=lambda c: order[c["kind"]])   # 정렬은 안정적이라 같은 종류 안에서는 시간 순이 유지된다
    # 속보는 같은 소식끼리 한 통으로 합치고 본문에 기사 제목을 모두 적는다(11/4 사용자 「당분간은 이렇게 가자」)
    msgs = []   # (제목, 본문, 주소, 태그, 버튼)
    breaking = [c for c in todo if c["kind"] == "속보"]
    for c in todo:
        if c["kind"] == "속보":
            if breaking:
                for g in group_events(breaking, df):
                    for x, _ in g:   # 묶음 대표 링크를 적어 두면 다음 실행에서 후속 기사를 알아본다
                        if x["link"] in rec:
                            rec[x["link"]]["g"] = g[0][0]["link"]
                    t, m, link, acts = event_message("속보", g)
                    msgs.append((t, m, link, g[0][0]["tags"], acts, [x["link"] for x, _ in g]))
                breaking = []
        else:
            msgs.append((c["title"], c["msg"], c["link"], c["tags"], None, [c["link"]]))
    sent, failed, streak = 0, set(), 0
    for t, m, link, tags, acts, links in msgs[:MAX_PER_RUN]:
        if streak >= 3:   # 연달아 3통 실패면 서버·네트워크 문제로 보고 나머지는 다음 실행에 맡긴다(기다림이 길어지지 않게)
            failed.update(links)
            continue
        try:
            send(t, m, link, tags, actions=acts)
            sent += 1
            streak = 0
        except Exception as e:  # 한 건이 실패해도 나머지는 보낸다
            print("보내기 실패:", t, e)
            failed.update(links)
            streak += 1
    if failed:   # 12/8: 못 보낸 것은 「보낸 것」으로 적지 않아 다음 실행에서 다시 보낸다
        items = [x for x in items if x["link"] not in failed]
        print(f"못 보낸 기사 {len(failed)}건은 다음 실행에서 다시 보냄")
    rest = len(msgs) - MAX_PER_RUN
    if rest > 0:
        try:
            send(f"외 {rest}건", "나머지는 뉴스 보드에서 보세요.", BOARD_URL, ["newspaper"])
        except Exception as e:
            print("보내기 실패:", e)
    save_state(items)
    print(f"알림 {sent}건 보냄" + (f", {rest}건은 한 통으로 묶음" if rest > 0 else ""))


# ---------------- 추천 ----------------
def run_picks(path, old_path=None):
    if not TOPIC:
        print("NTFY_TOPIC이 없어 건너뜀")
        return
    with open(path, encoding="utf-8") as f:
        md = f.read()
    secs = re.split(r"(?m)^## ", md)
    if len(secs) < 2:
        return
    old = ""
    if old_path and os.path.exists(old_path):
        with open(old_path, encoding="utf-8") as f:
            old = f.read()
    if secs[-1].splitlines()[0].strip() in re.findall(r"(?m)^## (.*)$", old):
        print("새 추천 묶음이 없어(글 손질) 알림 생략")
        return
    last = secs[-1]
    head = last.splitlines()[0].strip()              # 예: 「1차 추천 (07:12)」
    if "그 밖에" in head:                             # 혹시 맨 끝이 덧붙인 목록이면 그 앞 묶음
        last = secs[-2]
        head = last.splitlines()[0].strip()
    picks = [re.sub(r"\s+—\s+.*$", "", h).strip() for h in re.findall(r"(?m)^### ([①-⑩].*)$", last)]
    if picks:
        msg = "\n".join(picks)
        title = f"영상 소재 {head.split('(')[0].strip()} {len(picks)}개"
    else:
        none = re.search(r"(?m)^- (보충 없음|오늘은 없음).*$", last)
        msg = none.group(0)[2:] if none else "고른 소재가 없어요."
        title = f"영상 소재 {head.split('(')[0].strip()}"
    send(title, msg, BOARD_URL + "#picks", ["clapper"], priority=4)
    print("추천 알림 보냄:", title)


# ---------------- 소재판 요약(11/8) ----------------
# 사용자: 11시·17시 알림은 「소재판 요약 + 이번에 새로 들어오거나 덧붙은 것」. 보드(news_board.html)와 같은 규칙으로 센다.
URGENT_DAYS = 3


def _csv(path):
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _days(a, b):
    return (datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days


def open_picks(rows, today):
    out = []
    for r in rows:
        if r.get("decision") in ("제작", "안 함"):
            continue
        dl = r.get("deadline", "")
        if dl and dl < today:
            continue
        if not dl and r.get("timing") == "급함" and _days(today, r["date"]) > URGENT_DAYS:
            continue
        out.append(r)
    return out


def new_section_picks(path, old_path):
    """이번 푸시로 새로 붙은 묶음(1차·2차)의 소재 제목과 「보충 없음」 이유."""
    if not path or not os.path.exists(path):
        return None, [], ""
    md = open(path, encoding="utf-8").read()
    old = open(old_path, encoding="utf-8").read() if old_path and os.path.exists(old_path) else ""
    secs = re.split(r"(?m)^## ", md)
    if len(secs) < 2 or secs[-1].splitlines()[0].strip() in re.findall(r"(?m)^## (.*)$", old):
        return None, [], ""
    last = secs[-1]
    head = last.splitlines()[0].strip()
    picks = [re.sub(r"\s+—\s+.*$", "", h).strip() for h in re.findall(r"(?m)^### ([①-⑩].*)$", last)]
    none = re.search(r"(?m)^- (보충 없음|오늘은 없음)(.*)$", last)
    return head, picks, (none.group(0)[2:] if none else "")


def run_summary(md_path="", old_md="", old_updates=""):
    if not TOPIC and not os.environ.get("NTFY_DRY"):
        print("NTFY_TOPIC이 없어 건너뜀")
        return
    today = datetime.datetime.now(KST).strftime("%Y-%m-%d")
    base = os.path.join(ROOT, "briefs", "news")
    rows = _csv(os.path.join(base, "picks.csv"))
    title_of = {r["date"] + r.get("no", ""): r["title"] for r in rows}
    seen = {(a["at"], a["date"], a["no"], a["text"]) for a in _csv(old_updates)}
    adds = [a for a in _csv(os.path.join(base, "updates.csv")) if (a["at"], a["date"], a["no"], a["text"]) not in seen]
    head, picks, none = new_section_picks(md_path, old_md)
    if head is None and not adds:
        print("새 묶음·덧붙임이 없어(글 손질) 알림 생략")
        return
    op = open_picks(rows, today)
    soon = [r for r in op if (_days(r["deadline"], today) <= 7 if r.get("deadline") else r.get("timing") == "급함")]
    soon.sort(key=lambda r: r.get("deadline") or "0")
    lines = [f"새 · {p}" for p in picks]
    lines += [f"추가 · {title_of.get(a['date'] + a['no'], a['date'][5:] + ' ' + a['no'])}: {a['text'][:70]}" for a in adds]
    if not picks and not adds:
        lines.append(none or "이번엔 새 소재·덧붙임이 없어요.")
    if soon:
        lines.append("")
        for r in soon[:4]:
            d = r.get("deadline")
            due = ("오늘까지" if _days(d, today) == 0 else f"D-{_days(d, today)}") if d else "빨리"
            lines.append(f"마감 {due} · {r['title']}")
    when = (head.split("(")[0].strip() + " · ") if head else ""
    title = f"소재판 {when}고를 것 {len(op)} · 새 {len(picks)} · 추가 {len(adds)}"
    send(title, "\n".join(lines), BOARD_URL + "#picks", ["clapper"], priority=4)
    print("소재판 요약 알림 보냄:", title)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "summary":
        a = sys.argv[2:] + ["", "", ""]
        run_summary(a[0], a[1], a[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "picks":
        run_picks(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    elif len(sys.argv) >= 4 and sys.argv[1] == "digest-test":
        run_digest_test(sys.argv[2], sys.argv[3])
    elif len(sys.argv) >= 2 and sys.argv[1] == "test":
        send("알림 연결됨", "뉴스 알림이 이 휴대폰으로 와요. 누르면 뉴스 보드가 열려요.", BOARD_URL, ["white_check_mark"])
        print("시험 알림 보냄")
    elif len(sys.argv) >= 2 and sys.argv[1] == "recent":
        # 서버에 최근 올라간 알림의 시각·제목·버튼 수만 본다(주제 이름은 찍지 않음)
        with urllib.request.urlopen(f"{SERVER}/{TOPIC}/json?poll=1&since={sys.argv[2] if len(sys.argv) > 2 else '2h'}", timeout=20) as r:
            for line in r.read().decode("utf-8").splitlines():
                m = json.loads(line)
                if m.get("event") == "message":
                    t = datetime.datetime.fromtimestamp(m["time"], KST).strftime("%H:%M")
                    print(t, m.get("title", ""), f"| 버튼 {len(m.get('actions', []))}개 | 본문 {len(m.get('message', ''))}자")
    else:
        run_news()
