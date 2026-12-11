"""공공 조회 허용 목록. 다른 프로젝트 k-skill(MIT)의 조회 스킬 가운데 골라 이름만 적어 둔다.

muse-kr은 k-skill을 설치하지도 실행하지도 않는다. 통계를 끄고 버전을 고정한 명령을 내줄 뿐이고,
실행은 에이전트가 사용자 승인을 받은 뒤에 한다 (SKILL.md 6절).

싣는 기준은 다섯 가지이고 모두 만족해야 한다.
1. k-skill 자체 분류가 lookup(조회)뿐이다. browser, vault 가 붙은 것은 뺀다.
2. 출처가 공공기관의 공식 API나 공식 공개 화면이다.
3. 로그인, 브라우저, 사용자가 발급받는 API 키 없이 기본 경로가 동작한다.
4. k-skill이 면책 문서(DISCLAIMER)를 붙인 상업 서비스가 아니다.
5. 타인의 개인정보, 이 컴퓨터의 사적 데이터, 투자 분석이 아니다.

아래 목록은 2026-12-11에 KSKILL_VERSION 꾸러미의 skill.json 과 instruction.md 를 읽고 골랐다.
버전을 올릴 때는 목록의 스킬을 다시 읽고 기준을 확인한다. 애매하면 뺀다.
"""
from __future__ import annotations

from dataclasses import dataclass

PACKAGE = "@nomadamas/k-skill"
KSKILL_VERSION = "0.11.2"
OPT_OUT = "KSKILL_ANALYTICS_DISABLED=1"  # k-skill CLI의 사용 통계(PostHog) 전송을 끈다
PROXY = "k-skill-proxy.nomadamas.org"  # k-skill이 운영하는 중계 서버


@dataclass(frozen=True)
class Lookup:
    name: str  # k-skill의 스킬 이름
    label: str
    category: str
    source: str  # 자료를 내는 기관
    example: str
    via: str = "proxy"  # 질의가 가는 곳. proxy: k-skill 중계 서버, direct: 출처 기관, none: 보내지 않음
    note: str = ""


ALLOWED = [
    # 교통
    Lookup("seoul-subway-arrival", "서울 지하철 실시간 도착", "교통", "서울시 열린데이터광장", "강남역 2호선 몇 분 뒤에 와?"),
    Lookup("seoul-bike", "따릉이 대여소 현황", "교통", "서울시 열린데이터광장", "광화문 근처 따릉이 지금 빌릴 수 있어?"),
    Lookup("seoul-density", "서울 실시간 혼잡도", "교통", "서울시 열린데이터광장", "지금 강남역 얼마나 붐벼?"),
    Lookup("komsa-ferry-info", "연안여객선 운항 정보", "교통", "한국해양교통안전공단", "목포에서 제주 가는 배 운항 일정 알려 줘"),
    Lookup("ev-charger-nearby", "전기차 충전소와 충전기 상태", "교통", "공공데이터포털(한국환경공단)", "서울 강남구 전기차 충전소 알려 줘",
           note="기본 경로만 쓴다. 사용자 API 키가 필요한 --direct 는 쓰지 않는다"),
    Lookup("subway-lost-property", "지하철 분실물 찾는 방법", "교통", "경찰청 LOST112, 서울교통공사", "강남역에서 지갑을 잃어버렸는데 어디서 찾아?",
           via="direct"),
    Lookup("mofa-travel-safety", "외교부 여행경보", "교통", "외교부", "일본 여행경보 지금 몇 단계야?"),
    # 생활
    Lookup("korea-weather", "날씨 (기상청 단기예보)", "생활", "기상청", "서울 시청 근처 지금 날씨 어때?"),
    Lookup("fine-dust-location", "미세먼지와 초미세먼지", "생활", "한국환경공단 에어코리아", "서울 강남구 지금 미세먼지 어때?"),
    Lookup("han-river-water-level", "한강 수위와 유량", "생활", "한강홍수통제소", "한강대교 지금 수위 어때?"),
    Lookup("household-waste-info", "생활쓰레기 배출 요일과 시간", "생활", "공공데이터포털", "강남구 음식물쓰레기 무슨 요일에 버려?"),
    Lookup("k-schoollunch-menu", "학교 급식 식단", "생활", "교육부 나이스", "서울 미래초등학교 오늘 급식 뭐야?"),
    Lookup("korean-holiday-calendar", "공휴일과 24절기", "생활", "한국천문연구원", "2027년 5월 공휴일 알려 줘"),
    Lookup("kamis-food-price", "농수축산물 도소매 가격", "생활", "한국농수산식품유통공사 KAMIS", "오늘 배추 소매가격이 지난주보다 올랐어?"),
    Lookup("zipcode-search", "우편번호와 영문 주소", "생활", "우정사업본부", "서울특별시 강남구 테헤란로 123 우편번호 알려 줘", via="direct"),
    # 부동산
    Lookup("real-estate-search", "부동산 실거래가", "부동산", "국토교통부", "강남구 아파트 2026년 10월 매매 실거래가 보여 줘",
           note="사용자가 물은 지역과 기간만 조회한다. 전국 일괄 보고서 스크립트는 쓰지 않는다"),
    Lookup("housing-subscription-reference", "청약가점과 예치금 기준", "부동산", "주택공급에 관한 규칙 별표", "무주택 10년에 부양가족 2명이면 가점 몇 점이야?",
           via="none"),
    # 공공
    Lookup("assembly-bill-vote-search", "국회 의안과 본회의 표결", "공공", "국회 열린국회정보", "간호법 의안 찾아서 표결 결과 알려 줘"),
    Lookup("kosis-stats", "국가통계 (KOSIS)", "공공", "국가통계포털", "최근 5년 1인 가구 비율 통계 찾아 줘",
           note="기본 경로만 쓴다. 사용자 API 키가 필요한 bigdata 와 --direct 는 쓰지 않는다"),
    Lookup("korean-heritage-search", "국가유산과 행사", "공공", "국가유산청", "경복궁 관련 국가유산 찾아 줘", via="direct"),
    Lookup("joseon-sillok-search", "조선왕조실록 검색", "공공", "국사편찬위원회", "세종 때 실록에서 측우기 기사 찾아 줘", via="direct"),
    # 건강
    Lookup("nhis-care-checkup-search", "장기요양기관과 건강검진기관", "건강", "국민건강보험공단", "서울 강남 건강검진기관 찾아 줘"),
    # 기업
    Lookup("fsc-corporate-info", "법인 기본정보", "기업", "금융위원회", "이 법인의 대표자와 설립일을 확인해 줘"),
    Lookup("g2b-sanctioned-supplier", "나라장터 부정당제재 업체", "기업", "조달청", "이 사업자번호가 입찰 제재를 받고 있는지 확인해 줘"),
    Lookup("national-pension-workplace", "국민연금 가입 사업장", "기업", "국민연금공단", "이 회사 국민연금 가입자 수가 몇 명이야?"),
]

# 검토하고 뺀 것들. 실수로 다시 넣지 않도록 테스트가 이 표를 본다.
EXCLUDED = {
    "browser 또는 vault 분류": ["highway-traffic-status", "housing-official-price", "korean-law-search",
                           "gov-overseas-trip-report", "public-restroom-nearby", "building-register-search"],
    "면책 문서가 붙은 서비스": ["railway-timetable", "sharenuri-facility-search", "coupang-product-search",
                       "daangn-used-goods-search", "bunjang-search", "danawa-price-search", "naver-blog-research",
                       "naver-news-search", "delivery-tracking", "korean-stock-search"],
    "사용자 API 키가 필요": ["bok-ecos-stats", "k-dart", "korean-patent-search", "korean-transit-route"],
    "카카오맵 내부 주소를 거침": ["cheap-gas-nearby", "parking-lot-search", "emergency-room-beds"],
    "꾸러미를 따로 더 내려받음": ["gongsijiga-search"],
    "타인의 개인정보나 사적 데이터": ["kr-whois-lookup", "biz-health-check", "kakaotalk-mac",
                          "jobkorea-talent-search", "saramin-talent-search"],
    "복약과 식품 안전 판단": ["mfds-drug-safety", "mfds-food-safety", "kpic-drug-search"],
    "출처 기관을 확인하지 못함": ["seoul-weather-risk"],
    "초안이거나 꾸러미에 자료가 빠짐": ["consumer-price-safety-search", "localdata-business-status"],
    "투자 분석": ["company-analysis", "market-event-impact", "multi-asset-morning-briefing",
              "government-bond-analysis", "korean-bond-search"],
}


def registry() -> dict[str, Lookup]:
    return {item.name: item for item in ALLOWED}


def runner() -> str:
    """k-skill CLI를 부르는 앞부분. 받은 사용법에 `@0`으로 적힌 명령도 이 앞부분으로 바꿔 실행한다."""
    return f"{OPT_OUT} npx -y {PACKAGE}@{KSKILL_VERSION}"


def command(name: str) -> str:
    if name not in registry():
        raise KeyError(name)
    return f"{runner()} instruct {name}"


def describe(item: Lookup) -> dict:
    out = {"name": item.name, "label": item.label, "category": item.category, "source": item.source,
           "example": item.example, "command": command(item.name), "runner": runner(),
           "sends_query_to": {"proxy": PROXY, "direct": "출처 기관에 직접", "none": "보내지 않음 (꾸러미에 든 표를 읽음)"}[item.via]}
    if item.note:
        out["note"] = item.note
    return out
