"""무순위·줍줍 휴대폰 알림(ntfy). 12/4 사용자 「알람 넣어줘」.
계기: 청량리 롯데캐슬 하이루체 무순위(12/2 접수, 서울 1세대)를 11/27에 수집했지만 알림이 없어 놓쳤다.

  python scripts/notify_housing.py          # 청약 수집 직후(Collect housing notices 액션)

- 새로 잡힌 무순위·잔여세대·불법행위 재공급 공고: 전국 모두 한 건에 한 통(한 달 40건 안팎). 서울은 우선순위 높게.
- 서울 공고는 접수 전날·당일 아침에 한 번 더(「내일 접수」·「오늘 접수」).
- 수집이 새벽 5시에 돌아도 알림은 아침 8시에 도착한다(ntfy 예약 발송, WAKE_H).
- 보낸 것은 data/housing/remndr_notified.json 에 적어 두 번 보내지 않는다(금요일처럼 수집이 하루 두 번 돌아도).
- NTFY_DRY=1 이면 보내지 않고 화면에만 찍는다.
"""
import csv
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notify import send, TOPIC, KST  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
H = os.path.join(ROOT, "data", "housing")
SRC = os.path.join(H, "applyhome_remndr.csv")
STATE = os.path.join(H, "remndr_notified.json")
TODAY = (datetime.date.fromisoformat(os.environ["NOTIFY_TODAY"]) if os.environ.get("NOTIFY_TODAY")  # 시험용
         else datetime.datetime.now(KST).date())
NEW_DAYS = 3        # 처음 잡힌 지 이 날수 안의 공고만 「새 공고」로 보낸다(첫 실행 때 옛 공고가 쏟아지지 않게)
REMIND_AREA = {"서울"}
WAKE_H = 8          # 12/5 사용자: 수집은 새벽 5시라 알림이 새벽에 울렸다 → 이 시각 전이면 ntfy 예약 발송으로 이 시각에 도착


def wake_delay():
    now = datetime.datetime.now(KST)
    if now.hour >= WAKE_H:
        return None
    return str(int(now.replace(hour=WAKE_H, minute=0, second=0, microsecond=0).timestamp()))


def d(v):
    try:
        return datetime.date.fromisoformat((v or "")[:10])
    except ValueError:
        return None


def md(x):
    return f"{x.month}/{x.day}({'월화수목금토일'[x.weekday()]})" if x else "—"


def kind(r):
    k = r.get("HOUSE_SECD_NM") or "무순위"
    return "줍줍·" + k if k == "불법행위 재공급" else k


def body(r):
    b, e = d(r.get("SUBSCRPT_RCEPT_BGNDE")), d(r.get("SUBSCRPT_RCEPT_ENDDE"))
    rcpt = md(b) if not e or e == b else f"{md(b)}~{md(e)}"
    lines = [f"접수 {rcpt} · 발표 {md(d(r.get('PRZWNER_PRESNATN_DE')))} · 계약 {md(d(r.get('CNTRCT_CNCLS_BGNDE')))}",
             f"{r.get('TOT_SUPLY_HSHLDCO') or '?'}세대 · {kind(r)}",
             (r.get("HSSPLY_ADRES") or "").strip()]
    return "\n".join(x for x in lines if x)


def main():
    if not TOPIC and not os.environ.get("NTFY_DRY"):
        print("NTFY_TOPIC이 없어 무순위 알림을 건너뜀")
        return
    if not os.path.exists(SRC):
        print("무순위 파일이 없음")
        return
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    rows = list(csv.DictReader(open(SRC, encoding="utf-8-sig")))
    sent = 0
    delay = wake_delay()
    for r in sorted(rows, key=lambda r: r.get("SUBSCRPT_RCEPT_BGNDE", "")):
        hid = r.get("HOUSE_MANAGE_NO", "")
        b, e = d(r.get("SUBSCRPT_RCEPT_BGNDE")), d(r.get("SUBSCRPT_RCEPT_ENDDE"))
        if not hid or not b or (e or b) < TODAY:
            continue                      # 접수가 이미 끝난 공고
        st = state.setdefault(hid, {})
        area = r.get("SUBSCRPT_AREA_CODE_NM", "")
        seoul = area in REMIND_AREA
        name = r.get("HOUSE_NM", "").strip()
        url = r.get("PBLANC_URL") or "https://www.applyhome.co.kr"
        jobs = []
        first = d(r.get("first_seen"))
        if "new" not in st and first and 0 <= (TODAY - first).days <= NEW_DAYS:
            jobs.append(("new", f"새 {kind(r)} · {area} {name}", ["house", "new"], 4 if seoul else 3))
        if seoul and b - TODAY == datetime.timedelta(days=1) and "d1" not in st:
            jobs.append(("d1", f"내일 접수 · {area} {name}", ["alarm_clock"], 4))
        if seoul and b <= TODAY <= (e or b) and "d0" not in st:
            jobs.append(("d0", f"오늘 접수 · {area} {name}", ["rotating_light"], 5))
        for key, title, tags, pri in jobs:
            send(title, body(r), url, tags, priority=pri,
                 actions=[{"action": "view", "label": "공고 보기", "url": url}], delay=delay)
            st[key] = TODAY.isoformat()
            sent += 1
            print("무순위 알림:", title)
    # 접수가 끝난 지 30일 넘은 기록은 지운다
    keep = {r.get("HOUSE_MANAGE_NO") for r in rows
            if (d(r.get("SUBSCRPT_RCEPT_ENDDE")) or d(r.get("SUBSCRPT_RCEPT_BGNDE")) or TODAY) >= TODAY - datetime.timedelta(days=30)}
    state = {k: v for k, v in state.items() if k in keep and v}
    if not os.environ.get("NTFY_DRY"):
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)
    print(f"무순위 알림 {sent}통")


if __name__ == "__main__":
    main()
