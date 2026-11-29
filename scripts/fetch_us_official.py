"""미국 지표를 만든 기관에서 바로 받아 data/us_official/<id>.csv 에 둔다(11/30 사용자: FRED 대신 원기관).
- 연준 이사회: 목표금리 범위(가운데 값), 광의 달러지수(H.10), M2(H.6), 국채 2·10년 긴 기록(H.15)
- 재무부: 국채 2·10년 일별(par yield curve)  - 노동통계국(BLS 공개 API): 물가(전년 같은 달 대비)·실업률  - 에너지정보청: WTI 현물
기관 하나가 안 되면 그 지표만 앞 값 그대로 둔다. 겹치는 날 값이 앞 기록과 5% 넘게 다르면(50번에 한 번 넘게) 덮지 않고 알린다.
열쇠 없음. 쓰는 법: python scripts/fetch_us_official.py"""
import csv, datetime, html, json, re, sys, time, urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "us_official"
UA = {"User-Agent": "Mozilla/5.0 (compatible; site-data/1.0)"}
TODAY = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date()
problems = []


def get(u, data=None, hdr=None, n=3):
    for i in range(n):
        try:
            return urllib.request.urlopen(urllib.request.Request(u, data, {**UA, **(hdr or {})}), timeout=60).read().decode("utf-8", "ignore")
        except Exception:
            if i == n - 1: raise
            time.sleep(5)


def text(h): return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style).*?</\1>", "", h, flags=re.S))).replace("\xa0", " "))


def load(fid):
    p = OUT / f"{fid}.csv"
    if not p.exists(): return {}
    with open(p, encoding="utf-8") as f: return {r["date"]: float(r[fid]) for r in csv.DictReader(f)}


def save(fid, new, tol=0.05):
    new = dict(new)
    if not new: problems.append(f"{fid}: 받은 값 없음"); return
    old = load(fid); both = set(old) & set(new)
    far = [d for d in both if abs(old[d] - new[d]) > max(abs(old[d]) * tol, 0.11)]
    if len(far) > max(1, len(both) // 50): problems.append(f"{fid}: 앞 기록과 많이 다름 {len(far)}/{len(both)} 예 {far[0]}"); return
    rows = {**old, **new}
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / f"{fid}.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n"); w.writerow(["date", fid]); w.writerows(sorted(rows.items()))
    print(f"{fid}: {len(rows)}개, 새 {len(set(new) - set(old))}, 고쳐진 {sum(old[d] != new[d] for d in both)}, 마지막 {max(rows)} {rows[max(rows)]}")


def ddp(rel, series, cols):
    """연준 자료 내려받기(CSV). cols: {열 이름: id} → {id: [(날짜, 값)]}. 2027년에 없어질 예정이라 긴 기록을 처음 만들 때만 쓴다"""
    t = get(f"https://www.federalreserve.gov/datadownload/Output.aspx?rel={rel}&series={series}&lastobs=&from=&to=&filetype=csv&label=include&layout=seriescolumn")
    R = list(csv.reader(t.splitlines())); h = next(i for i, r in enumerate(R) if r and r[0] == "Time Period"); ix = {c: R[h].index(c) for c in cols}
    out = {v: [] for v in cols.values()}
    for r in R[h + 1:]:
        for c, fid in cols.items():
            if len(r) > ix[c] and re.fullmatch(r"-?[\d.]+", r[ix[c]]): out[fid].append((r[0] if len(r[0]) == 10 else r[0] + "-01", float(r[ix[c]])))
    return out


def treasury():
    if len(load("us_10y_fred")) < 5000:
        for fid, S in ddp("H15", "bf17364827e38702b42a58cf8eaa3f78", {"RIFLGFCY02_N.B": "us_2y", "RIFLGFCY10_N.B": "us_10y_fred"}).items(): save(fid, S)
    for y in sorted({TODAY.year, (TODAY - datetime.timedelta(days=20)).year}):
        x = get(f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={y}")
        o = {"us_2y": [], "us_10y_fred": []}
        for e in re.findall(r"<m:properties>(.*?)</m:properties>", x, re.S):
            d = re.search(r"<d:NEW_DATE[^>]*>(\d{4}-\d\d-\d\d)", e)
            for n, fid in (("2", "us_2y"), ("10", "us_10y_fred")):
                v = re.search(rf"<d:BC_{n}YEAR[^>]*>([\d.]+)<", e)
                if d and v: o[fid].append((d[1], float(v[1])))
        for fid, S in o.items(): save(fid, S)


def bls():
    full = len(load("us_unemployment")) < 300; raw = {"CUSR0000SA0": {}, "LNS14000000": {}}
    for a in (range(1947, TODAY.year + 1, 10) if full else [TODAY.year - 3]):
        j = json.loads(get("https://api.bls.gov/publicAPI/v1/timeseries/data/", json.dumps({"seriesid": list(raw), "startyear": str(a), "endyear": str(min(a + 9, TODAY.year))}).encode(), {"Content-Type": "application/json"}))
        if j.get("status") != "REQUEST_SUCCEEDED": raise RuntimeError(str(j.get("message"))[:160])
        for s in j["Results"]["series"]:
            for r in s["data"]:
                if re.fullmatch(r"M(0[1-9]|1[0-2])", r["period"]) and re.fullmatch(r"[\d.]+", r["value"]): raw[s["seriesID"]][f"{r['year']}-{r['period'][1:]}-01"] = float(r["value"])
        time.sleep(1)
    c = raw["CUSR0000SA0"]; ago = lambda d: f"{int(d[:4]) - 1}{d[4:]}"
    save("us_cpi", [(d, round((v / c[ago(d)] - 1) * 100, 2)) for d, v in c.items() if ago(d) in c]); save("us_unemployment", raw["LNS14000000"])


def target():
    out = {}
    for u in ["https://www.federalreserve.gov/monetarypolicy/openmarket.htm"] + (["https://www.federalreserve.gov/monetarypolicy/openmarket_archive.htm"] if len(load("us_rate")) < 80 else []):
        h = get(u)
        for y, tab in re.findall(r"<h4>\s*(?:<a[^>]*></a>)?\s*((?:19|20)\d\d)\s*</h4>.*?(<table.*?</table>)", h, re.S):
            for tr in re.findall(r"<tr.*?</tr>", tab, re.S):
                c = [text(x).strip() for x in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
                m = re.match(r"([A-Z][a-z]+)\.? (\d{1,2})", c[0]) if c else None
                r = re.search(r"([\d.]+)\s*[-–]\s*([\d.]+)", c[-1]) if c else None; one = re.fullmatch(r"(\d+(?:\.\d+)?)", c[-1]) if c else None
                if m and (r or one):
                    v = (float(r[1]) + float(r[2])) / 2 if r else float(one[1])
                    out[datetime.datetime.strptime(f"{y} {m[1][:3]} {m[2]}", "%Y %b %d").date().isoformat()] = round(v, 4)
    save("us_rate", out)


def broad():
    t = text(get("https://www.federalreserve.gov/releases/h10/summary/jrxwtfb_nb.htm"))
    save("usd_broad", [(datetime.datetime.strptime(d.title(), "%d-%b-%y").date().isoformat(), float(v)) for d, v in re.findall(r"(\d{1,2}-[A-Z]{3}-\d{2})\s+([\d.]+)", t)])


def wti():
    h = get("https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s=RWTC&f=D"); out = []
    for wk, tds in re.findall(r"<td class='B6'>(.*?)</td>(.*?)</tr>", h, re.S):
        m = re.search(r"(\d{4}) ([A-Z][a-z]{2})- ?(\d{1,2}) to", text(wk))
        if not m: continue
        d0 = datetime.datetime.strptime(f"{m[1]} {m[2]} {m[3]}", "%Y %b %d").date()
        for i, v in enumerate(re.findall(r"<td class='B3'>(.*?)</td>", tds, re.S)):
            v = text(v).strip()
            if re.fullmatch(r"-?[\d.]+", v): out.append(((d0 + datetime.timedelta(i)).isoformat(), float(v)))
    save("wti_eia", out)


def m2():
    if len(load("us_m2")) < 300: save("us_m2", ddp("H6", "798e2796917702a5f8423426ba7e6b42", {"M2.M": "us_m2"})["us_m2"])
    for tab in re.findall(r"<table.*?</table>", get("https://www.federalreserve.gov/releases/h6/current/default.htm"), re.S):
        if "Seasonally adjusted" not in text(tab): continue
        out = []
        for tr in re.findall(r"<tr.*?</tr>", tab, re.S):
            c = [text(x).strip() for x in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
            m = re.match(r"([A-Z][a-z]{2})[a-z]*\.? (\d{4})", c[0]) if c else None
            if m and len(c) > 2 and re.fullmatch(r"[\d.,]+", c[2]): out.append((datetime.datetime.strptime(f"{m[1]} {m[2]}", "%b %Y").date().isoformat(), float(c[2].replace(",", ""))))
        if out: save("us_m2", out); return
    problems.append("us_m2: 표를 못 찾음")


def main():
    for f in (treasury, bls, target, broad, wti, m2):
        try: f()
        except Exception as e: problems.append(f"{f.__name__}: {type(e).__name__} {str(e)[:120]}")
    OUT.mkdir(parents=True, exist_ok=True); (OUT / "_checked.json").write_text(json.dumps({"date": TODAY.isoformat(), "problems": problems}, ensure_ascii=False), encoding="utf-8")
    if problems: print("문제:\n- " + "\n- ".join(problems)); sys.exit(1)
    print("모두 정상")


if __name__ == "__main__": main()
