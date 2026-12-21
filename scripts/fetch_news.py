#!/usr/bin/env python3
"""경제·보험·의료정책·생활·사회 뉴스 헤드라인 수집 (토큰 없음). 제목·언론사·시각·링크만 저장하고 본문은 저장하지 않는다.
결과: news/YYYY-MM.csv(월별 누적) · news/DIGEST.md(최근 7일 요약 목록) · news/board.json(뉴스 보드용 최근 7일 후보·보도자료, 11/3)
선택 입력: 환경변수 NAVER_CLIENT_ID / NAVER_CLIENT_SECRET (네이버 개발자센터 검색 API 키. 없으면 건너뜀)
기사는 '소재 후보'일 뿐 근거 자료가 아니다. 영상에 쓰기 전 1차 출처(보도자료·법령)로 확인한다.
"""
import csv, datetime, email.utils, glob, hashlib, html, json, math, os, re, ssl, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from notify import RULE  # 시장 제도 변경 낱말(12/7, 추천·알림과 같은 기준)

if os.environ.get("WATCH_INSECURE"):  # 로컬 프록시 인증서 문제 우회(테스트용)
    ssl._create_default_https_context = ssl._create_unverified_context

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "news")
DIGEST = os.path.join(ROOT, "DIGEST.md")
LEGACY = os.path.join(ROOT, "news.csv")
HEALTH = os.path.join(ROOT, "source_health.json")  # 소스별 연속 실패 기록(12/21)
FAIL_SHOW = 4   # 이만큼 연속 실패해야 요약·보드에 띄운다. 깃허브 서버 주소에 따라 1~3번 막혔다 풀리는 일이 잦다(12/13~21 기록)
RETIRED_HINTS = {"rss:토큰포스트": "INV"}  # 뺀 소스의 옛 기사도 전과 같은 분야로 분류한다
KST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime.now(KST)
UA = {"User-Agent": "Mozilla/5.0"}  # 일부 매체는 낯선 UA를 막는다
BLOCK_SOURCES = {"Vietnam.vn"}  # 키워드 검색에 섞여 들어오는 무관한 해외 사이트

# 종류: all=전부 보관 / scored=키워드 점수 > 0만 보관 / gov=기관 보도자료(전부) / intl=해외 영문 헤드라인(전부, 별도 구역)
# 세 번째 칸 뒤의 트랙은 점수로 분류가 안 될 때의 기본값: INS=보험·의료, INV=투자·경제
FEEDS = [
    # ── 보험·의료·연금 ──
    ("보험신보", "https://www.insnews.co.kr/rss/allArticle.xml", "all", "INS"),
    ("보험매일", "http://www.fins.co.kr/rss/allArticle.xml", "all", "INS"),
    ("보험저널", "https://www.insjournal.co.kr/rss/allArticle.xml", "all", "INS"),
    ("한국보험신문", "https://www.insweek.co.kr/rss/allArticle.xml", "all", "INS"),
    ("청년의사", "https://www.docdocdoc.co.kr/rss/allArticle.xml", "scored", "INS"),
    ("메디파나", "https://www.medipana.com/rss/allArticle.xml", "scored", "INS"),
    ("의협신문", "https://www.doctorsnews.co.kr/rss/allArticle.xml", "scored", "INS"),
    ("히트뉴스", "https://www.hitnews.co.kr/rss/allArticle.xml", "scored", "INS"),
    ("코리아바이오메드", "https://www.koreabiomed.com/rss/allArticle.xml", "scored", "INS"),
    ("구글뉴스 건강", "https://news.google.com/rss/headlines/section/topic/HEALTH?hl=ko&gl=KR&ceid=KR:ko", "scored", "INS"),
    ("보건복지부", "https://www.mohw.go.kr/rss/board.es?mid=a10503010100&bid=0027", "gov", "INS"),
    # ── 투자·증권·거시경제 ──
    ("인포맥스", "https://news.einfomax.co.kr/rss/allArticle.xml", "scored", "INV"),
    ("인포스탁데일리", "http://www.infostockdaily.co.kr/rss/allArticle.xml", "scored", "INV"),
    ("이데일리 증권", "http://rss.edaily.co.kr/stock_news.xml", "scored", "INV"),
    ("이데일리 글로벌", "http://rss.edaily.co.kr/world_news.xml", "scored", "INV"),
    ("파이낸셜뉴스 증권", "https://www.fnnews.com/rss/r20/fn_realnews_stock.xml", "scored", "INV"),
    ("파이낸셜뉴스 국제", "https://www.fnnews.com/rss/r20/fn_realnews_international.xml", "scored", "INV"),
    ("연합뉴스 마켓", "https://www.yna.co.kr/rss/market.xml", "scored", "INV"),
    ("연합뉴스 국제", "https://www.yna.co.kr/rss/international.xml", "scored", "INV"),
    ("뉴시스 국제", "https://www.newsis.com/RSS/international.xml", "scored", "INV"),
    ("아시아경제 증권", "https://www.asiae.co.kr/rss/stock.htm", "scored", "INV"),
    ("한국경제 국제", "https://www.hankyung.com/feed/international", "scored", "INV"),
    ("조선비즈", "https://biz.chosun.com/arc/outboundfeeds/rss/?outputType=xml", "scored", "INV"),
    ("SBS 국제", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=07&plink=RSSREADER", "scored", "INV"),
    ("구글뉴스 세계", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko", "scored", "INV"),
    # 토큰포스트 RSS는 뺐다(12/21): 깃허브 서버에서만 막혀 12월 내내 0건. 이 매체 기사는 구글뉴스 검색으로 하루 수십 건 들어온다
    ("한국은행 보도자료", "https://www.bok.or.kr/portal/bbs/B0000501/news.rss?menuNo=200691", "gov", "INV"),
    ("한국은행 통화정책", "https://www.bok.or.kr/portal/bbs/P0000559/news.rss?menuNo=200690", "gov", "INV"),
    ("한국은행 통계", "https://www.bok.or.kr/portal/bbs/B0000169/news.rss?menuNo=200692", "gov", "INV"),
    ("FRB 보도자료", "https://www.federalreserve.gov/feeds/press_all.xml", "intl", "INV"),
    ("ECB 보도자료", "https://www.ecb.europa.eu/rss/press.html", "intl", "INV"),
    ("CNBC", "https://www.cnbc.com/id/10001147/device/rss/rss.html", "intl", "INV"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "intl", "INV"),
    # ── 양쪽에 걸친 종합 경제지 (점수로 트랙 분류) ──
    ("연합뉴스 경제", "https://www.yna.co.kr/rss/economy.xml", "scored", ""),
    ("연합뉴스TV 경제", "https://www.yonhapnewstv.co.kr/category/news/economy/feed/", "scored", ""),
    ("한겨레 경제", "https://www.hani.co.kr/rss/economy/", "scored", ""),
    ("경향 경제", "https://www.khan.co.kr/rss/rssdata/economy_news.xml", "scored", ""),
    ("조선 경제", "https://www.chosun.com/arc/outboundfeeds/rss/category/economy/?outputType=xml", "scored", ""),
    ("동아 경제", "https://rss.donga.com/economy.xml", "scored", ""),
    ("서울경제 금융", "https://www.sedaily.com/rss/finance", "scored", ""),
    ("서울경제 경제", "https://www.sedaily.com/rss/economy", "scored", ""),
    ("서울경제 부동산", "https://www.sedaily.com/rss/realestate", "scored", "INV"),
    ("머니투데이", "https://rss.mt.co.kr/mt_news.xml", "scored", ""),
    ("이데일리", "http://rss.edaily.co.kr/edaily_news.xml", "scored", ""),
    ("아시아경제", "https://www.asiae.co.kr/rss/all.htm", "scored", ""),
    ("아시아경제 부동산", "https://www.asiae.co.kr/rss/realestate.htm", "scored", "INV"),
    ("뉴시스 경제", "https://www.newsis.com/RSS/economy.xml", "scored", ""),
    ("뉴시스 금융", "https://www.newsis.com/RSS/bank.xml", "scored", ""),
    ("한국경제 금융", "https://www.hankyung.com/feed/finance", "scored", ""),
    ("한국경제 경제", "https://www.hankyung.com/feed/economy", "scored", ""),
    ("한국경제 부동산", "https://www.hankyung.com/feed/realestate", "scored", "INV"),
    ("파이낸셜뉴스 전체", "https://www.fnnews.com/rss/r20/fn_realnews_all.xml", "scored", ""),
    ("파이낸셜뉴스 금융", "https://www.fnnews.com/rss/r20/fn_realnews_finance.xml", "scored", ""),
    ("파이낸셜뉴스 부동산", "https://www.fnnews.com/rss/r20/fn_realnews_realestate.xml", "scored", "INV"),
    ("SBS 경제", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=02&plink=RSSREADER", "scored", ""),
    ("JTBC 경제", "https://news-ex.jtbc.co.kr/v1/get/rss/section/economy", "scored", ""),
    ("노컷뉴스 경제", "https://rss.nocutnews.co.kr/category/economy.xml", "scored", ""),
    ("오마이뉴스 경제", "https://rss.ohmynews.com/rss/economy.xml", "scored", ""),
    ("서울파이낸스", "https://www.seoulfn.com/rss/allArticle.xml", "scored", ""),
    ("이코노믹리뷰", "https://www.econovill.com/rss/allArticle.xml", "scored", ""),
    ("구글뉴스 비즈니스", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko", "scored", ""),
    # ── 생활·사회·정치 종합 (11/5 사용자 「우린 모든 뉴스가 필요하고 이를 통해 돈을 생각해야 해」) ──
    # life = 점수가 0이어도 전부 보관(보험·투자 낱말이 있으면 그 분야로, 아니면 생활·사회). 아침 카드 헤드라인·영상 소재가 여기서도 나온다.
    ("연합뉴스 최신", "https://www.yna.co.kr/rss/news.xml", "life", "LIFE"),
    ("연합뉴스 사회", "https://www.yna.co.kr/rss/society.xml", "life", "LIFE"),
    ("연합뉴스 정치", "https://www.yna.co.kr/rss/politics.xml", "life", "LIFE"),
    ("연합뉴스 문화", "https://www.yna.co.kr/rss/culture.xml", "life", "LIFE"),
    ("연합뉴스 건강", "https://www.yna.co.kr/rss/health.xml", "life", "LIFE"),
    ("연합뉴스 전국", "https://www.yna.co.kr/rss/local.xml", "life", "LIFE"),
    ("뉴시스 사회", "https://www.newsis.com/RSS/society.xml", "life", "LIFE"),
    ("뉴시스 정치", "https://www.newsis.com/RSS/politics.xml", "life", "LIFE"),
    ("SBS 정치", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01&plink=RSSREADER", "life", "LIFE"),
    ("SBS 사회", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=03&plink=RSSREADER", "life", "LIFE"),
    ("SBS 생활문화", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=08&plink=RSSREADER", "life", "LIFE"),
    ("한겨레 사회", "https://www.hani.co.kr/rss/society/", "life", "LIFE"),
    ("한겨레 정치", "https://www.hani.co.kr/rss/politics/", "life", "LIFE"),
    ("경향 사회", "https://www.khan.co.kr/rss/rssdata/society_news.xml", "life", "LIFE"),
    ("동아 사회", "https://rss.donga.com/national.xml", "life", "LIFE"),
    ("JTBC 사회", "https://news-ex.jtbc.co.kr/v1/get/rss/section/society", "life", "LIFE"),
    ("구글뉴스 주요", "https://news.google.com/rss?hl=ko&gl=KR&ceid=KR:ko", "life", "LIFE"),
    ("구글뉴스 대한민국", "https://news.google.com/rss/headlines/section/topic/NATION?hl=ko&gl=KR&ceid=KR:ko", "life", "LIFE"),
]
# 구글 뉴스 키워드 — 두 트랙을 같은 규모로 둔다 (각 45개)
QUERIES_INS = [
    "실손보험", "4세대 실손", "실손 청구 간소화", "도수치료 비급여", "암보험", "치매보험", "간병보험", "종신보험", "어린이보험",
    "자동차보험", "화재보험", "변액보험", "연금보험", "보험료 인상", "보험금 지급", "보험금 분쟁", "보험 약관", "보험사기",
    "보험설계사", "GA 보험대리점", "금융감독원 보험", "보험사 실적", "킥스 지급여력", "IFRS17", "보험 해지 환급금",
    "건강보험 급여", "건강보험료 인상", "건강보험 재정", "본인부담상한제", "산정특례", "재난적의료비", "항암제 급여",
    "신약 급여 등재", "암 환자 지원", "암 치료비", "국가암검진", "호스피스 연명의료", "필수의료", "장기요양보험",
    "국민연금 개혁", "국민연금 수급", "퇴직연금 의무화", "퇴직연금 수익률", "기초연금", "주택연금",
]
QUERIES_INV = [
    "코스피 전망", "코스닥", "외국인 순매도", "사이드카 서킷브레이커", "증시 폭락", "반도체 주가", "삼성전자 SK하이닉스",
    "엔비디아", "나스닥 마감", "뉴욕증시 마감", "S&P500", "미국 국채금리", "연준 금리 인하", "연준 의장 발언", "FOMC",
    "한국은행 금융통화위원회", "기준금리", "원달러 환율", "달러 강세", "엔화 위안화", "금값 사상 최고", "은값 구리값",
    "국제 유가", "ETF 순자산", "배당주", "리츠", "공모주 IPO", "목표주가 증권사", "공매도", "개인투자자 순매수",
    "비트코인", "스테이블코인", "회사채 금리", "미국 고용지표", "미국 CPI", "중국 경제 둔화", "일본 금리 인상",
    "무역 관세", "수출 증가율", "경상수지", "성장률 전망", "스태그플레이션", "가계부채 DSR", "아파트 거래", "종합부동산세 양도세",
]
# 생활 돈 검색어(11/5): 요금·세금·지원금·일자리·사기처럼 지갑에 바로 닿는 말
QUERIES_LIFE = [
    "전기요금", "가스요금 난방비", "통신비 요금제", "대중교통 요금 K-패스", "택배 배송", "연말정산", "근로장려금", "세금 환급",
    "정부 지원금 신청", "청년 월세 지원", "부모급여 아동수당", "육아휴직 급여", "최저임금", "실업급여", "보이스피싱 피해",
    "전세사기", "등록금 학자금", "의대 정원", "공휴일 연휴", "물가 장바구니",
]
QUERIES = [(q, "INS") for q in QUERIES_INS] + [(q, "INV") for q in QUERIES_INV] + [(q, "LIFE") for q in QUERIES_LIFE]
# 제목 키워드 가중치 — 트랙별로 따로 센다. 점수는 선별용 거친 지표일 뿐 판단이 아니다.
# 두 트랙의 최고 가중치·키워드 규모를 비슷하게 맞춰 한쪽으로 쏠리지 않게 한다.
INS_W = {
    "실손": 3, "암보험": 3, "암 ": 1, "항암": 2, "암환자": 2, "보험료": 2, "약관": 2, "분쟁": 2, "보험금": 3, "보험사기": 2,
    "산정특례": 3, "건강보험": 2, "건보": 2, "급여": 1, "비급여": 2, "금융감독원": 1, "금감원": 1, "보험업법": 2, "변액": 3,
    "연금": 2, "퇴직연금": 3, "국민연금": 3, "기초연금": 3, "주택연금": 3, "IRP": 3, "치매": 1, "간병": 2, "종신": 2, "자동차보험": 2,
    "보험": 1, "판결": 1, "대법원": 2, "손해보험": 1, "생명보험": 1, "손보": 1, "생보": 1, "보험사": 1, "킥스": 2, "K-ICS": 2,
    "IFRS17": 2, "재난적의료비": 3, "본인부담": 2, "호스피스": 2, "연명의료": 2, "신약": 1, "의료법": 1, "필수의료": 1, "요양": 1,
    # 12/15 사용자 「다 넣어서 수정해줘」: 12/7·12/9 채널 축 「검색되는 노후 돈」(받는 연금·병원비·굴리는 연금)과 수술비 시리즈에 맞춘다.
    # 위 낱말은 10/13 그대로라 연금저축·유족연금·수술비가 없어 축의 기사가 시황에 밀렸다.
    "유족연금": 3, "노령연금": 3, "장애연금": 2, "조기수령": 3, "조기노령": 3, "연기연금": 3, "수령액": 2, "임의계속": 3, "임의가입": 2,
    "추납": 3, "반환일시금": 3, "연금저축": 3, "연금계좌": 3, "개인연금": 3, "연금보험": 2, "TDF": 2, "디폴트옵션": 3,
    "수술비": 4, "수술": 2, "시술": 2, "병원비": 3, "의료비": 2, "진료비": 2, "입원": 1, "척추": 2, "디스크": 2, "협착": 2,
    "인공관절": 2, "내시경": 1, "백내장": 2, "도수치료": 2, "건보공단": 2, "국민건강보험공단": 2, "심평원": 2, "건강보험심사평가원": 2,
}
INV_W = {
    "코스피": 2, "코스닥": 1, "증시": 1, "주가": 1, "나스닥": 2, "S&P": 2, "다우": 2, "뉴욕증시": 2, "월가": 1, "반도체": 1,
    "삼성전자": 1, "하이닉스": 1, "엔비디아": 1, "외국인": 1, "순매도": 1, "순매수": 1, "사이드카": 3, "서킷브레이커": 3,
    "폭락": 1, "급락": 1, "급등": 1, "ETF": 3, "배당": 2, "리츠": 2, "공모주": 2, "IPO": 2, "목표주가": 1, "공매도": 2,
    "금값": 2, "은값": 1, "구리": 1, "유가": 2, "환율": 2, "원달러": 2, "달러": 2, "엔화": 2, "위안화": 2, "국채": 2, "채권": 2,
    "회사채": 1, "기준금리": 3, "금리": 2, "금통위": 3, "금융통화위원회": 3, "연준": 3, "FOMC": 3, "파월": 2, "물가": 2, "CPI": 2,
    "성장률": 2, "GDP": 2, "고용지표": 2, "경기침체": 2, "경기 침체": 2, "스태그플레이션": 2, "수출": 1, "무역수지": 2, "경상수지": 2,
    "관세": 2, "가계부채": 2, "DSR": 1, "대출금리": 1, "부동산": 1, "아파트": 1, "전세": 1, "종부세": 1, "양도세": 1,
    "비트코인": 1, "가상자산": 1, "스테이블코인": 1, "이더리움": 1,
    # 12/15: 굴리는 연금(연금계좌로 사는 ETF·수수료·세금)은 투자 칸에서도 위로, 시황·종목 낱말은 위에서 낮춤
    "연금저축": 4, "IRP": 4, "퇴직연금": 4, "연금계좌": 4, "ISA": 2, "수수료": 1, "보수": 1, "연금소득세": 3,
    # 시장 제도 변경(12/7 나스닥 23시간 거래가 「나스닥」 3점뿐이라 시황 기사에 밀려 보드에서 빠졌다)
    "거래시간": 4, "거래 시간": 4, "23시간": 4, "24시간 거래": 4, "주간거래": 3, "주간 거래": 3, "야간거래": 3, "서머타임": 4,
    "썸머타임": 4, "휴장": 2, "결제주기": 3, "배당소득세": 3, "분리과세": 3, "금투세": 3, "증거금": 2,
}
# 생활·사회: 모든 기사를 보관하고, 이 점수는 「돈으로 이어지는 정도」로 순위만 매긴다(거르지 않음, 11/5)
LIFE_W = {
    "요금": 3, "전기료": 3, "가스비": 3, "난방비": 3, "통신비": 3, "교통비": 3, "K-패스": 3, "택배": 2, "배송": 1,
    "세금": 2, "환급": 3, "연말정산": 3, "근로장려금": 3, "지원금": 3, "보조금": 3, "바우처": 3, "수당": 2,
    "월세": 3, "전세사기": 3, "집값": 3, "청약": 2, "임대": 2, "최저임금": 3, "임금": 2, "월급": 2, "일자리": 2, "실업": 2,
    "고용": 1, "정년": 2, "퇴직": 1, "물가": 2, "가격": 2, "인상": 2, "인하": 2, "할인": 2, "무료": 2,
    "보이스피싱": 3, "스미싱": 3, "사기": 2, "피해": 1, "배상": 2, "보상": 2, "과징금": 2, "과태료": 2, "상속": 2, "증여": 2,
    "등록금": 3, "학비": 2, "학원비": 3, "출산": 2, "육아": 2, "양육": 2, "돌봄": 2, "의대": 2, "병원": 1, "응급": 1,
    "공휴일": 2, "연휴": 1, "휴일": 1, "만 원": 1, "억 원": 1, "신청": 1, "부터": 1,
}
TRACK_NAME = {"INS": "보험·의료", "INV": "투자·경제", "LIFE": "생활·사회"}
CHECK_CAP = 6_000_000
COLS = ["date", "source", "title", "link", "score", "tags", "via", "track"]


FETCH_ERR = {}  # 주소별 마지막 실패 이유(로그용)


def get(url, headers=None, tries=2):
    for _ in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read(CHECK_CAP)
        except Exception as e:
            FETCH_ERR[url] = f"{type(e).__name__}: {e}"[:120]
            time.sleep(2)
    return None


def parse_date(s):
    if not s:
        return NOW
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return NOW
    if d.tzinfo is None:
        d = d.replace(tzinfo=KST)
    return d.astimezone(KST)


def clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()


def raw_items(raw):
    """표준 XML 파서로 읽고, 태그 오류가 있는 피드는 정규식으로 항목만 뽑는다."""
    try:
        root = ET.fromstring(raw)
        for it in list(root.iter("item")) + list(root.iter("{http://www.w3.org/2005/Atom}entry")):
            g = lambda *tags: next((it.findtext(t) for t in tags if it.findtext(t)), "") or ""
            link = g("link") or (it.find("{http://www.w3.org/2005/Atom}link").get("href", "") if it.find("{http://www.w3.org/2005/Atom}link") is not None else "")
            yield (g("title", "{http://www.w3.org/2005/Atom}title"), link,
                   g("pubDate", "{http://purl.org/dc/elements/1.1/}date", "{http://www.w3.org/2005/Atom}updated"), g("source"))
        return
    except Exception:
        pass
    text = raw.decode("utf-8", "ignore")
    for blk in re.findall(r"<item[ >].*?</item>", text, re.S):
        f = lambda t: (re.search(rf"<{t}[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{t}>", blk, re.S) or [None, ""])[1]
        yield f("title"), f("link"), f("pubDate") or f("dc:date"), f("source")


def parse_rss(raw, via_kind, default_source):
    out = []
    for title, link, date, src in raw_items(raw):
        title, link = clean(title), clean(link)
        src = clean(src) or default_source
        if via_kind == "google" and " - " in title:  # 구글 뉴스는 '제목 - 언론사'
            title, _, tail = title.rpartition(" - ")
            src = tail if src == default_source else src
        if title and link:
            out.append({"title": title, "link": link, "date": parse_date(date), "source": src})
    return out


# 금감원은 RSS가 없어 게시판 첫 쪽 목록(제목·날짜·링크)만 읽는다. 기사보다 먼저, 1차 출처로 잡기 위해(2026-11-02:
# 청년 자동차보험 할인 발표를 기사 묶음으로만 잡고 원문은 못 잡았다). 금융위 보도자료도 금감원 게시판에 같이 올라온다.
FSS_PAGES = [
    ("금융감독원 보도자료", "https://www.fss.or.kr/fss/bbs/B0000188/list.do?menuNo=200218", "gov", "INS"),
    # 금융위 RSS는 10/13부터 「점검 중」(503)이라 게시판 목록을 읽는다(11/3). 실손·보험 제도 발표가 여기서 나온다
    ("금융위원회", "https://www.fsc.go.kr/no010101", "gov", "INS"),
    # 생보협회 RSS 주소는 없는 주소였다(오류 화면). 보도자료 게시판 목록, 글 주소가 없어 목록 주소로 연결(11/3)
    ("생명보험협회", "https://www.klia.or.kr/board/2/list.do", "gov", "INS"),
    # 정책브리핑: 모든 부처 보도자료가 모인다. RSS 주소가 없어(404) 목록 1~3쪽을 읽는다(11/5)
    ("정책브리핑", "https://www.korea.kr/briefing/pressReleaseList.do?pageIndex=1", "gov", "LIFE"),
    ("정책브리핑", "https://www.korea.kr/briefing/pressReleaseList.do?pageIndex=2", "gov", "LIFE"),
    ("정책브리핑", "https://www.korea.kr/briefing/pressReleaseList.do?pageIndex=3", "gov", "LIFE"),
]   # 소비자유의사항(B0000174)은 2020년 글이 마지막이라 뺐다(11/2 확인)


def parse_fss(raw, source):
    text = raw.decode("utf-8", "ignore")
    if source == "금융위원회":
        return parse_fsc(text, source)
    if source == "생명보험협회":
        return parse_klia(text, source)
    if source == "정책브리핑":
        return parse_korea(text)
    out = []
    for m in re.finditer(r'href="(/fss/bbs/B\d+/view\.do\?nttId=\d+[^"]*)"[^>]*>(.*?)</a>(.*?)(\d{4}-\d{2}-\d{2})', text, re.S):
        title = clean(m.group(2))
        if title:
            out.append({"title": title, "link": "https://www.fss.or.kr" + html.unescape(m.group(1)),
                        "date": parse_date(m.group(4) + "T09:00:00+09:00"), "source": source})
    return out


def parse_fsc(text, source):
    out = []
    for m in re.finditer(r'<div class="subject">\s*<a href="(/no010101/\d+)[^"]*"[^>]*>(.*?)</a>.*?<div class="day">(\d{4}-\d{2}-\d{2})</div>', text, re.S):
        title = clean(m.group(2))
        if title:
            out.append({"title": title, "link": "https://www.fsc.go.kr" + m.group(1),
                        "date": parse_date(m.group(3) + "T09:00:00+09:00"), "source": source})
    return out


def parse_korea(text):
    """정책브리핑 보도자료 목록: 제목·날짜·부처. 출처 이름은 부처로 적는다(어느 기관 자료인지가 중요)."""
    out = []
    for m in re.finditer(r'<a href="(/briefing/pressReleaseView\.do\?newsId=\d+)[^"]*">.*?<strong>(.*?)</strong>.*?'
                         r'<span class="source">\s*<span>(\d{4})\.(\d{2})\.(\d{2})</span>\s*<span>(.*?)</span>', text, re.S):
        title = clean(m.group(2))
        if title:
            out.append({"title": title, "link": "https://www.korea.kr" + m.group(1),
                        "date": parse_date(f"{m.group(3)}-{m.group(4)}-{m.group(5)}T09:00:00+09:00"),
                        "source": clean(m.group(6)) or "정책브리핑"})
    return out


def parse_klia(text, source):
    out = []
    for m in re.finditer(r'<td class="title">\s*<a [^>]*title="([^"]+)"[^>]*>.*?</a>.*?<td>(\d{4}-\d{2}-\d{2})</td>', text, re.S):
        title = clean(html.unescape(m.group(1)))
        if title:
            out.append({"title": title, "link": "https://www.klia.or.kr/board/2/list.do",
                        "date": parse_date(m.group(2) + "T09:00:00+09:00"), "source": source})
    return out


def naver(query):
    cid, sec = os.environ.get("NAVER_CLIENT_ID"), os.environ.get("NAVER_CLIENT_SECRET")
    if not (cid and sec):
        return []
    q = urllib.parse.urlencode({"query": query, "display": 50, "sort": "date"})
    raw = get("https://openapi.naver.com/v1/search/news.json?" + q,
              {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec})
    if not raw:
        return []
    return [{"title": clean(x["title"]), "link": x.get("originallink") or x["link"], "date": parse_date(x.get("pubDate")),
             "source": urllib.parse.urlparse(x.get("originallink") or x["link"]).netloc.removeprefix("www.")}
            for x in json.loads(raw).get("items", [])]


# 회사 홍보성 제목(행사·협약·캠페인). 보도자료를 여러 매체가 그대로 받아 써서 매체 수가 부풀려진다(11/3 보드 1위가 「한화금융 퇴직연금 공동 대응」).
# 「출시」는 상품 소식이라 사용자 판단으로 그대로 둔다(11/3).
PR_WORDS = ["개최", "선포식", "공동 대응", "업무협약", "MOU", "스쿨", "캠페인", "시상", "수상", "기부", "봉사", "후원",
            "브랜드평판", "협약", "세미나", "설명회", "간담회", "비전 선포", "사회공헌", "임직원"]
# 기관 보도자료의 생활 관련도(11/3): 보도자료 탭에서 「관련」 표시. 행사·인사·협력 소식은 깎는다
GOV_PLUS = ["인상", "인하", "지원", "확대", "신청", "한도", "환급", "감면", "할인", "적용", "청구", "보장", "의료비", "본인부담",
            "돌봄", "장기요양", "수당", "연금", "보험", "대출", "금리", "예금", "적금", "공제", "청년", "어르신", "노인", "부모",
            "출산", "아동", "소비자", "유의", "주의", "피해", "사기", "개선", "시행", "부터", "만 원", "억 원", "%"]
GOV_MINUS = ["장관", "차관", "위원장", "원장", "간담회", "개최", "방문", "협력", "콘퍼런스", "토론회", "공모", "캠페인", "MOU",
             "업무협약", "특별전", "공익광고", "수기집", "발간", "교육한다", "기념", "성과 확산", "시상", "동향", "실적", "결과 및"]
GOV_REL = 3


def is_pr(title):
    return any(w in title for w in PR_WORDS)


def gov_rel(title):
    return classify(title)[0] + sum(w in title for w in GOV_PLUS) - 2 * sum(w in title for w in GOV_MINUS)


def classify(title, hint=""):
    """(점수, 키워드, 트랙). 보험·투자 중 점수가 높은 쪽. 둘 다 0이면 생활 점수가 있을 때 생활·사회, 없으면 피드의 기본 트랙(hint).
    생활 점수가 보험·투자보다 크면 생활·사회로 보낸다(경제지 피드는 생활 점수 3 이상일 때만)."""
    hi = [k.strip() for k in INS_W if k in title]
    hv = [k.strip() for k in INV_W if k in title]
    hl = [k.strip() for k in LIFE_W if k in title]
    si = sum(INS_W[k] for k in INS_W if k in title)
    sv = sum(INV_W[k] for k in INV_W if k in title)
    sl = sum(LIFE_W[k] for k in LIFE_W if k in title)
    if sl > max(si, sv) and (hint == "LIFE" or sl >= 3):
        return sl, hl, "LIFE"
    if si > sv or (si == sv and si and hint != "INV"):
        return si, hi, "INS"
    if sv > si or (si == sv and sv):
        return sv, hv, "INV"
    if sl >= 3 or (sl and hint == "LIFE"):
        return sl, hl, "LIFE"
    return 0, [], hint


def key(title):
    return hashlib.sha1(re.sub(r"[\W_]+", "", title).encode()).hexdigest()[:16]


def month_files(back=2):
    """이번 달과 이전 back개월 파일(중복 판별·다이제스트용)."""
    names, y, m = [], NOW.year, NOW.month
    for _ in range(back + 1):
        names.append(f"{y}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return names


def read_csv(path):
    if not os.path.exists(path):
        return []
    return list(csv.DictReader(open(path, encoding="utf-8-sig", newline="")))


# 세부 주제 — 한 사건에 쏠리지 않게 주제별로 상위 3개 사건씩 보여 주기 위한 분류 (먼저 맞는 주제에 들어간다)
SUBTOPICS = {
    "INS": [
        ("실손·비급여", ["실손", "비급여", "도수치료", "관리급여"]),
        ("암·질병 보장 상품", ["암보험", "암 진단", "암보장", "치매", "간병", "종신", "진단비", "선지급", "납입면제", "어린이보험"]),
        ("건강보험·의료제도", ["건강보험", "건보", "산정특례", "본인부담", "재난적의료비", "급여", "위고비", "필수의료", "요양", "호스피스", "연명의료", "신약"]),
        ("국민연금·퇴직연금", ["국민연금", "퇴직연금", "기초연금", "주택연금", "IRP", "연금저축", "연금"]),
        ("보험금 분쟁·판결", ["분쟁", "보험금", "약관", "판결", "대법원", "보험사기", "민원", "금감원", "금융감독원"]),
        ("보험업계·상품 출시", ["보험사", "손보", "생보", "생명", "손해보험", "킥스", "K-ICS", "IFRS17", "GA", "설계사", "인수", "출시", "보험"]),
    ],
    "LIFE": [
        ("요금·물가", ["요금", "전기료", "가스비", "난방비", "통신비", "교통비", "K-패스", "물가", "가격", "택배", "배송"]),
        ("세금·지원금", ["세금", "환급", "연말정산", "근로장려금", "지원금", "보조금", "바우처", "수당"]),
        ("일자리·임금", ["최저임금", "임금", "월급", "일자리", "실업", "고용", "정년", "퇴직", "채용"]),
        ("집·주거", ["월세", "전세", "집값", "청약", "임대", "주택"]),
        ("사기·피해·배상", ["보이스피싱", "스미싱", "사기", "피해", "배상", "보상", "과징금", "과태료"]),
        ("교육·육아·의료", ["등록금", "학비", "학원", "출산", "육아", "양육", "돌봄", "의대", "병원", "응급", "의사"]),
        ("정치·국회", ["대통령", "국회", "여당", "야당", "의원", "특검", "총리", "장관", "선거"]),
        ("사건·사고", ["화재", "숨져", "사망", "사고", "경찰", "검찰", "재판", "선고", "구속", "체포"]),
    ],
    "INV": [
        ("가상자산", ["비트코인", "이더리움", "가상자산", "스테이블코인", "코인", "BTC"]),
        ("미국·해외 증시", ["뉴욕증시", "나스닥", "S&P", "다우", "엔비디아", "월가", "마이크론", "美증시", "미국증시", "유럽증시", "일본증시", "중국증시", "상하이"]),
        ("국내 증시", ["코스피", "코스닥", "사이드카", "서킷브레이커", "순매도", "순매수", "공매도", "증시", "삼성전자", "하이닉스", "특징주"]),
        ("금리·중앙은행", ["기준금리", "금통위", "금융통화위원회", "연준", "FOMC", "파월", "ECB", "일본은행", "금리"]),
        ("환율·달러", ["환율", "원달러", "달러", "엔화", "위안화"]),
        ("원자재·금·유가", ["금값", "은값", "유가", "구리", "원유", "WTI"]),
        ("채권·ETF·배당", ["국채", "채권", "회사채", "ETF", "배당", "리츠", "공모주", "IPO"]),
        ("부동산·가계부채", ["부동산", "아파트", "전세", "가계부채", "DSR", "대출", "종부세", "양도세", "주택"]),
        ("거시지표·무역", ["물가", "CPI", "성장률", "GDP", "고용", "수출", "무역", "경상수지", "관세", "경기침체", "스태그플레이션"]),
    ],
}


def subtopic(track, title):
    for name, kws in SUBTOPICS.get(track, []):
        if any(k in title for k in kws):
            return name
    return "기타"


STOP = {"속보", "단독", "종합", "영상", "포토", "사진", "오늘", "내일", "올해", "이번", "관련", "대한", "위해", "통해"}


def tokens(title):
    return {t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", title) if t not in STOP}


def cluster(items, limit):
    """제목이 비슷한 기사를 한 사건으로 묶는다(단어 겹침 비율 0.3 이상 또는 4단어 이상 공유). 대표 1건 + 건수."""
    groups = []
    for r in items:
        t = tokens(r["title"])
        for g in groups:
            u = g["tok"] | t
            inter = len(g["tok"] & t)
            if u and (inter / len(u) >= 0.3 or inter >= 4):
                g["n"] += 1
                g["src"].add(r["source"])
                g["last"] = max(g["last"], r["date"])
                break
        else:
            groups.append({"rep": r, "tok": t, "n": 1, "src": {r["source"]}, "last": r["date"]})
    for g in groups:
        g["rank"] = int(g["rep"]["score"]) + 2 * math.log2(g["n"]) + min(len(g["src"]), 8) * 0.3
    return sorted(groups, key=lambda g: g["rank"], reverse=True)[:limit]


def fmt(g):
    r = g["rep"]
    more = f" — **외 {g['n'] - 1}건**({len(g['src'])}개 매체)" if g["n"] > 1 else ""
    return f"- ({r['score']}) {r['date'][5:10]} {r['source']} — [{r['title']}]({r['link']}){more}"


# ── 요약(DIGEST.md) 전용 사건 묶기 (11/10 사용자 「뉴스 요약 뭔가 아쉬워」 → 「수정해봐」) ──
# 보드·알림이 쓰는 cluster()는 그대로 두고 요약에만 쓴다(주목 알림 기준이 바뀌지 않게).
# 고친 점: 같은 소식이 표현만 달라 여러 줄을 차지함 / 외국 기사가 생활 칸에 섞임 / 작은 매체·구글 경유 주소가 대표가 됨 /
# 순위가 낱말 점수 순이라 여러 매체가 다룬 큰 소식이 밀림 / 홍보성 기사·행사 보도자료가 그대로 나옴
MAJOR = ("연합뉴스", "뉴시스", "뉴스1", "조선", "중앙일보", "동아", "한겨레", "경향", "한국경제", "매일경제", "서울경제", "머니투데이",
         "이데일리", "파이낸셜", "아시아경제", "헤럴드", "SBS", "KBS", "MBC", "JTBC", "YTN", "국민일보", "세계일보", "한국일보",
         "서울신문", "노컷", "오마이", "보험매일", "보험신보", "한국보험신문", "보험저널", "청년의사", "메디파나", "의협신문", "인포맥스")
FOREIGN = re.compile(r"프랑스|佛|미국|美|영국|英|일본|日|중국|中|독일|獨|유럽|EU|러시아|露|베트남|인도|호주|캐나다|멕시코|대만|"
                     r"파리|뉴욕|워싱턴|도쿄|베이징|트럼프|마크롱|멜랑숑")
HOME = re.compile(r"국내|한국|韓|정부|국회|서울|부산|경기|국민|우리|내년|시행|신청")
EVENT_SIM = 0.33
PARTICLE = re.compile(r"(으로|에서|에게|까지|부터|은|는|이|가|을|를|의|에|도|로|과|와|만)$")


def dtokens(title):
    t = re.sub(r"\s+-\s+[^-]{1,30}$", "", TAG.sub("", title))
    out = set()
    for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", t):
        if w in STOP:
            continue
        w2 = PARTICLE.sub("", w) if len(w) > 2 else w
        out.add(w2 if len(w2) >= 2 else w)
    return out


def events(items):
    """드문 낱말에 무게를 둔 겹침으로 같은 소식을 묶는다. 겹친 낱말 2개 이상 + 겹친 무게가 짧은 쪽 제목의 45% 이상."""
    toks = [dtokens(r["title"]) for r in items]
    df = Counter(w for t in toks for w in t)
    idf = {w: math.log(1 + len(items) / c) for w, c in df.items()}
    wsum = lambda t: sum(idf[w] for w in t) or 1e-9
    groups, index = [], {}
    for r, t in zip(items, toks):
        cand = set()
        for w in t:
            if df[w] <= 300:   # 흔한 낱말(보험·대통령 등)로는 후보를 찾지 않는다
                cand.update(index.get(w, ()))
        best, bs = None, 0.0
        for gi in cand:
            g = groups[gi]
            for m in g["toks"]:   # 묶음의 앞쪽 기사 몇 개와만 견준다(묶음 전체 낱말과 견주면 다른 소식까지 줄줄이 붙는다)
                sh = t & m
                if len(sh) < 2:
                    continue
                s = sum(idf[w] for w in sh) / min(wsum(t), wsum(m))
                if s > bs:
                    best, bs = gi, s
        if best is not None and bs >= EVENT_SIM:
            g = groups[best]
            g["items"].append(r)
            if len(g["toks"]) < 6:
                g["toks"].append(t)
                for w in t:
                    index.setdefault(w, set()).add(best)
        else:
            best = len(groups)
            groups.append({"items": [r], "toks": [t]})
            for w in t:
                index.setdefault(w, set()).add(best)
    out = []
    for g in groups:
        its = g["items"]
        rep = max(its, key=lambda r: (not re.match(r"\s*\[(포토|게시판|특징주|사진|영상|인사|부고)", r["title"]),   # 머리말 붙은 기사는 대표에서 뒤로
                                      any(m in r["source"] for m in MAJOR), "news.google.com" not in r["link"],
                                      int(r["score"] or 0), r["date"]))
        src = {r["source"] for r in its}
        out.append({"rep": rep, "n": len(its), "src": src, "media": len(src), "score": max(int(r["score"] or 0) for r in its),
                    "first": min(r["date"] for r in its), "last": max(r["date"] for r in its), "track": rep["track"],
                    "titles": " ".join(r["title"] for r in its), "items": its})
    return sorted(out, key=lambda e: (e["media"], e["n"], e["score"], e["last"]), reverse=True)


def shown_filter(pool):
    """요약에 줄을 고를 때 앞에 보인 줄과 같은 소식이면 건너뛴다. 「경국대/국립경국대」 「의대/지역의대」처럼
    붙여 쓴 말도 같은 말로 친다(한 낱말이 다른 낱말 안에 들어 있으면 같음). 줄 수가 적어 하나하나 견줘도 빠르다."""
    df = Counter(w for r in pool for w in dtokens(r["title"]))
    n = max(len(pool), 1)
    idf = lambda w: math.log(1 + n / df.get(w, 1))
    rare = max(30, n * 0.02)   # 전체 기사의 2% 이하에 나오는 말을 드문 말로 친다
    shown = []

    def ok(e):
        a = dtokens(e["rep"]["title"])   # 대표 제목끼리 견준다(묶음 전체 낱말을 쓰면 기준이 묽어진다)
        for b in shown:   # 겹친 말에 드문 말(고유 이름 등)이 하나는 있어야 같은 소식(피해자·지원금·신청만 겹치면 다른 소식)
            common = set()   # 겹친 부분: 두 말 중 짧은 쪽(「신청/신청하세요」면 「신청」)
            for x in a:
                for y in b:
                    if x == y or x in y or y in x:
                        common.add(x if len(x) <= len(y) else y)
            if (len(common) >= 2 and any(df.get(c, 0) <= rare for c in common)
                    and sum(idf(c) for c in common) >= 0.3 * min(sum(idf(x) for x in a), sum(idf(y) for y in b))):
                return False
        shown.append(a)
        return True
    return ok


def is_foreign(e):
    t = e["rep"]["title"]
    return bool(FOREIGN.search(t)) and not HOME.search(t)


def efmt(e, show_track=False):
    r = e["rep"]
    lab = f"[{TRACK_NAME.get(e['track'], '일반')}] " if show_track else ""
    more = f" — **{e['media']}개 매체**" + (f"·{e['n']}건" if e["n"] > e["media"] else "") if e["media"] > 1 else " — 1개 매체"
    title = re.sub(r"^\s*[\[【(<]\s*(단독|속보)\s*[\]】)>]?\s*", "", r["title"]).strip()
    return f"- {lab}{r['date'][5:10]} {r['source']} — [{title}]({r['link']}){more}"


BOARD = os.path.join(ROOT, "board.json")
HOT = 8   # 이만큼 많은 매체가 다룬 사건이면 보드에 「주목」 표시(두 분야 점수 크기가 달라 매체 수로 잰다). 판단은 아니다
TAG = re.compile(r"^\s*[\[【(<]\s*(단독|속보)")   # 제목 앞 [단독]·[속보] 표시(11/3 사용자: 보드·알림에서 따로 구분)


def tag(title):
    m = TAG.match(title)
    return m.group(1) if m else ""


def write_board(ordered, failed):
    """뉴스 보드(사이트 news.html)가 읽는 작은 파일. 월별 CSV는 월말에 15MB라 휴대폰에서 바로 못 읽는다."""
    since = (NOW - datetime.timedelta(days=7)).isoformat(timespec="minutes")   # 11/3 사용자: 3일 → 7일
    recent = [r for r in ordered if r["date"] >= since]
    out = {"updated": NOW.isoformat(timespec="minutes"), "failed": failed, "hot": HOT, "tracks": {}, "gov": []}
    for t in ("INS", "INV", "LIFE"):
        pool = sorted((r for r in recent if r["track"] == t and r["via"] not in ("gov", "intl")),
                      key=lambda r: (int(r["score"]), r["date"]), reverse=True)
        news = pool[:800] + [r for r in pool[800:] if tag(r["title"]) == "단독"   # 단독은 한 매체뿐이라 점수가 낮아도 남긴다
                             or (t == "INV" and RULE.search(r["title"]))]       # 시장 제도 변경도(12/7)
        gs = cluster(news, 100000)
        for g in gs:   # 홍보성 사건은 매체 수가 부풀려져 순위를 크게 내린다(목록에는 남기고 「홍보성」 표시)
            g["pr"] = is_pr(g["rep"]["title"])
            if g["pr"]:
                g["rank"] -= 8
            elif t == "INV" and RULE.search(g["rep"]["title"]):
                g["rank"] += 3   # 시장 제도 변경은 매체가 적어도 매일 시황보다 위로(12/7)
        gs = sorted(gs, key=lambda g: g["rank"], reverse=True)
        gs = (gs[:100] + [g for g in gs[100:] if tag(g["rep"]["title"]) == "단독"][:60]
              + [g for g in gs[100:] if t == "INV" and RULE.search(g["rep"]["title"]) and tag(g["rep"]["title"]) != "단독"][:20])
        out["tracks"][t] = [{
            "title": g["rep"]["title"], "link": g["rep"]["link"], "source": g["rep"]["source"],
            "first": g["rep"]["date"], "last": g["last"], "score": int(g["rep"]["score"]),
            "n": g["n"], "media": len(g["src"]), "rank": round(g["rank"], 1), "topic": subtopic(t, g["rep"]["title"]),
            "pr": g["pr"], "tag": tag(g["rep"]["title"]),
        } for g in gs]
    out["govRel"] = GOV_REL
    out["gov"] = [{"date": r["date"], "source": r["source"], "title": r["title"], "link": r["link"], "track": r["track"],
                   "rel": gov_rel(r["title"])}
                  for r in ordered if r["via"] == "gov" and r["date"] >= since][:120]
    with open(BOARD, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))


def update_health(failed, reasons):
    """연속 실패 횟수를 이어 적고, FAIL_SHOW번 이상 이어진 소스 이름만 돌려준다."""
    try:
        with open(HEALTH, encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = {}
    now, new = NOW.isoformat(timespec="minutes"), {}
    for n in sorted(set(failed)):
        p = old.get(n, {})
        new[n] = {"count": p.get("count", 0) + 1, "since": p.get("since", now), "reason": reasons.get(n, "")}
    with open(HEALTH, "w", encoding="utf-8") as f:   # 다시 성공한 소스는 빠진다
        json.dump(new, f, ensure_ascii=False, indent=1)
    return [n for n, v in new.items() if v["count"] >= FAIL_SHOW]


def main():
    os.makedirs(ROOT, exist_ok=True)
    hint_by_via = {f"rss:{n}": h for n, _u, _k, h in FEEDS}
    hint_by_via.update({f"google:구글뉴스:{q}": h for q, h in QUERIES})
    hint_by_via.update(RETIRED_HINTS)
    rows = {}
    pool = read_csv(LEGACY)  # 옛 단일 파일이 있으면 월별 파일로 옮긴다
    for mf in month_files():
        pool += read_csv(os.path.join(ROOT, mf + ".csv"))
    for r in pool:
        if r["via"] not in ("gov", "intl"):  # 기존 기사도 새 점수표로 다시 계산한다
            sc, tags, tr = classify(r["title"], hint_by_via.get(r["via"], ""))
            r["score"], r["tags"], r["track"] = sc, "|".join(tags), ("ETC" if sc == 0 and tag(r["title"]) == "속보" else tr)
        else:
            r["track"] = r.get("track") or "INS"
        rows[key(r["title"])] = r
    seen_before = set(rows)

    jobs = [(n, u, k, "rss", h) for n, u, k, h in FEEDS]
    jobs += [(n, u, k, "fss", h) for n, u, k, h in FSS_PAGES]
    jobs += [(f"구글뉴스:{q}", "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": f"{q} when:2d", "hl": "ko", "gl": "KR", "ceid": "KR:ko"}), "scored", "google", h) for q, h in QUERIES]

    def run(j):
        raw = get(j[1])
        if j[3] == "fss":
            return j, (parse_fss(raw, j[0]) if raw else None)
        return j, (parse_rss(raw, j[3], j[0]) if raw else None)

    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(run, jobs))
    if os.environ.get("NAVER_CLIENT_ID"):
        res += [((f"네이버:{q}", "", "scored", "naver", h), naver(q)) for q, h in QUERIES]

    failed, reasons = [], {}
    for (n, _u, kind, via, hint), items in res:
        if items is None or (not items and via in ("rss", "fss")):
            failed.append(n)
            reasons[n] = FETCH_ERR.get(_u, "받았지만 글이 0건") if items is None else "받았지만 글이 0건"
            continue
        for x in items:
            sc, tags, tr = classify(x["title"], hint)
            etc = kind == "scored" and sc == 0 and tag(x["title"]) == "속보"   # 11/4 사용자: 속보는 분야 상관없이 알림으로(보드·요약에는 안 넣음)
            if x["source"] in BLOCK_SOURCES or (kind == "scored" and sc == 0 and not etc):
                continue
            k = key(x["title"])
            if k not in rows:
                v = kind if kind in ("gov", "intl") else f"{via}:{n}"
                rows[k] = {"date": x["date"].isoformat(timespec="minutes"), "source": x["source"], "title": x["title"],
                           "link": x["link"], "score": sc, "tags": "|".join(tags), "via": v, "track": "ETC" if etc else (tr or hint or "INV")}

    stuck = update_health(failed, reasons)
    for n, why in reasons.items():
        print(f"실패 {n}: {why}")

    by_month = {}
    for r in rows.values():
        by_month.setdefault(r["date"][:7], []).append(r)
    for mon, rs in by_month.items():
        if mon not in month_files(8):  # 너무 오래된 기사는 새로 만들지 않는다
            continue
        with open(os.path.join(ROOT, mon + ".csv"), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, COLS, extrasaction="ignore")
            w.writeheader()
            w.writerows(sorted(rs, key=lambda r: (r["date"], r["link"]), reverse=True))
    if os.path.exists(LEGACY):
        os.remove(LEGACY)

    ordered = sorted(rows.values(), key=lambda r: r["date"], reverse=True)
    week = (NOW - datetime.timedelta(days=7)).isoformat(timespec="minutes")
    recent = [r for r in ordered if r["date"] >= week]
    news = [r for r in recent if r["via"] not in ("gov", "intl")]
    new_n = len(set(rows) - seen_before)
    cnt = {t: sum(1 for r in news if r["track"] == t) for t in ("INS", "INV", "LIFE")}
    by_score = lambda t: sorted((r for r in news if r["track"] == t), key=lambda r: (int(r["score"]), r["date"]), reverse=True)
    govs = lambda t: [r for r in recent if r["via"] == "gov" and r["track"] == t][:20]
    ins_trade = [r for r in recent if r["via"].endswith(("보험신보", "보험매일", "보험저널", "한국보험신문"))][:15]
    intl = [r for r in recent if r["via"] == "intl"][:12]
    srcs = Counter(r["source"] for r in news)
    L = ["# 경제·보험·생활 뉴스 요약 (자동 생성 — 직접 수정 금지)\n",
         f"- 갱신: {NOW:%Y-%m-%d %H:%M} KST  /  최근 7일 {len(news)}건 (보험·의료 {cnt['INS']} · 투자·경제 {cnt['INV']} · 생활·사회 {cnt['LIFE']})  /  이번 신규 {new_n}건",
         f"- 소스 {len(FEEDS)}곳 + 구글뉴스 키워드 {len(QUERIES)}개(보험·의료 {len(QUERIES_INS)} · 투자·경제 {len(QUERIES_INV)} · 생활 {len(QUERIES_LIFE)})  /  네이버 {'사용' if os.environ.get('NAVER_CLIENT_ID') else '미사용'}",
         "- 제목·링크만 저장한다. **소재 후보**이며 근거 자료가 아니다. 영상에 쓰기 전 1차 출처로 확인한다.",
         "- 같은 소식은 표현이 달라도 한 줄로 묶고, **다룬 매체 수 순**으로 보인다. 대표 기사는 주요 매체의 직접 주소를 먼저 고른다. 홍보성 기사·행사 보도자료는 뺀다.",
         f"- 수집 실패 소스: {', '.join(stuck) if stuck else '없음'} ({FAIL_SHOW}번 이상 연속 실패만. 이번에 한때 막힌 곳 {len(set(failed) - set(stuck))}곳)\n"]
    day = (NOW - datetime.timedelta(hours=24)).isoformat(timespec="minutes")
    today = [r for r in news if r["date"] >= day]
    top = [e for e in events(today) if not is_pr(e["rep"]["title"])]
    L.append("## 오늘의 큰 뉴스 (최근 24시간, 분야 상관없이 여러 매체가 다룬 순)\n")
    per, pick, ok = Counter(), [], shown_filter(today)
    for e in top:   # 증시가 크게 움직인 날 한 분야가 다 차지하지 않게 분야마다 5개까지
        if per[e["track"]] < 5 and ok(e):
            per[e["track"]] += 1
            pick.append(e)
        if len(pick) >= 12:
            break
    L += [efmt(e, True) for e in pick] or ["- 없음"]
    L.append("")
    for t in ("INS", "INV", "LIFE"):
        L.append(f"## [{TRACK_NAME[t]}] 최근 7일 — 주제별 상위 사건 (다룬 매체 수 순)\n")
        pool = [r for r in news if r["track"] == t and (t != "LIFE" or int(r["score"] or 0) > 0)]   # 생활은 돈과 이어지는 기사만
        buckets = {}
        for e in events(pool):
            if is_pr(e["rep"]["title"]) or (t != "INV" and is_foreign(e)):
                continue
            buckets.setdefault(subtopic(t, e["titles"] if subtopic(t, e["rep"]["title"]) == "기타" else e["rep"]["title"]), []).append(e)
        order = [n for n, _ in SUBTOPICS[t] if not (t == "LIFE" and n in ("정치·국회", "사건·사고"))] + (["기타"] if t == "INV" else [])   # 정치·사건은 위 「오늘의 큰 뉴스」에서 본다   # 보험·생활의 「기타」는 연예·해외 등 잡음이라 뺀다
        ok = shown_filter(pool)
        for name in order:
            es = buckets.get(name, [])
            if es:
                lines = []
                for e in es:
                    if len(lines) >= 4:
                        break
                    if ok(e):
                        lines.append(efmt(e))
                L.append(f"**{name}** (사건 {len(es)}개)")
                L += lines
                L.append("")
        if not buckets:
            L.append("- 없음")
        L.append(f"\n### [{TRACK_NAME[t]}] 기관 보도자료 (생활 관련만)\n")
        gl = [r for r in recent if r["via"] == "gov" and r["track"] == t and gov_rel(r["title"]) >= GOV_REL and not is_pr(r["title"])][:20]
        L += [f"- {r['date'][5:10]} [{r['source']}] [{r['title']}]({r['link']})" for r in gl] or ["- 없음"]
        L.append("")
    L.append("## 보험 전문지 최신\n")
    L += [f"- {r['date'][5:10]} {r['source']} — [{r['title']}]({r['link']})" for r in ins_trade] or ["- 없음"]
    L.append("\n## 해외 원문 헤드라인 (영문, 참고용)\n")
    L += [f"- {r['date'][5:10]} {r['source']} — [{r['title']}]({r['link']})" for r in intl] or ["- 없음"]
    L.append("\n## 언론사별 건수 상위 15\n")
    L.append(", ".join(f"{s} {c}" for s, c in srcs.most_common(15)))
    open(DIGEST, "w", encoding="utf-8").write("\n".join(L) + "\n")
    write_board(ordered, stuck)
    print(f"신규 {new_n} / 최근7일 보험의료 {cnt['INS']} 투자경제 {cnt['INV']} 생활사회 {cnt['LIFE']} / 실패 {sorted(set(failed))} / 연속 실패 {stuck}")


if __name__ == "__main__":
    main()
