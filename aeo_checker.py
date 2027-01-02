"""
AEO 인용률 자동 체커 (트라이그라운드 · 스페이스업)
================================================
Claude + ChatGPT + Gemini 3개 엔진(스페이스업은 Perplexity 추가)에 프로젝트별 질문을 던지고
브랜드가 언급·인용되는지 프로젝트마다 대시보드로 누적 기록합니다.

프로젝트 (PROJECTS 참고):
  - tryground : 공유오피스/비상주사무실 질문 10개 → aeo_results/
  - spaceup   : 공간대여 예약관리 SaaS 질문 10개 → spaceup_results/

사용법 (로컬에서 직접 실행할 때):
  1. 터미널에서 API 키를 환경변수로 등록 (아래 3줄, 매번 새 터미널마다 필요)
       export OPENAI_API_KEY="sk-..."
       export GEMINI_API_KEY="AIza..."
       export ANTHROPIC_API_KEY="sk-ant-..."
       export PERPLEXITY_API_KEY="pplx-..."   # 선택: 스페이스업만 사용. 없으면 Perplexity는 건너뜀
  2. python aeo_checker.py                      # 전체 프로젝트
     python aeo_checker.py --project=spaceup    # 특정 프로젝트만
     python aeo_checker.py --rebuild-only       # API 호출 없이 페이지만 재생성
  3. 결과: <프로젝트 폴더>/index.html (대시보드), <프로젝트 폴더>/history.json (누적 데이터)

GitHub Actions로 자동 실행할 때:
  - 코드에 키를 직접 쓰지 않음. 대신 저장소 Settings → Secrets and
    variables → Actions 에서 OPENAI_API_KEY / GEMINI_API_KEY /
    ANTHROPIC_API_KEY 3개(+ 선택: PERPLEXITY_API_KEY)를 등록해두면, aeo-check.yml 워크플로우가
    실행 시점에 자동으로 환경변수를 주입한다.

필요 패키지:
  pip install openai google-genai anthropic

API 키 발급:
  - OpenAI:    https://platform.openai.com/api-keys (유료, 분기 $0.1~0.3)
  - Gemini:    https://aistudio.google.com/apikey    (무료, 월 5,000건)
  - Anthropic: https://console.anthropic.com/settings/keys (유료, 분기 $0.1~0.3)
"""

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 날짜는 항상 한국 시간 기준. GitHub 러너는 UTC라서, 일요일 새벽(KST)에 돌면 UTC로는 아직 토요일이다.
KST = timezone(timedelta(hours=9))


def today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 설정
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 키는 코드에 직접 적지 않고 환경변수에서 읽는다.
# (로컬: export로 등록 / GitHub Actions: Secrets로 자동 주입)

API_KEYS = {
    "openai": os.environ.get("OPENAI_API_KEY", ""),
    "gemini": os.environ.get("GEMINI_API_KEY", ""),
    "anthropic": os.environ.get("ANTHROPIC_API_KEY", ""),
    "perplexity": os.environ.get("PERPLEXITY_API_KEY", ""),
}

TRYGROUND_PROMPTS = [
    {"id": "p1",  "area": "낙성대", "short": "관악 공유오피스",   "q": "관악구에서 1인 창업자가 쓰기 좋은 공유오피스 추천해줘"},
    {"id": "p2",  "area": "낙성대", "short": "서울대입구 비상주", "q": "서울대입구역 근처 비상주사무실 어디가 좋아?"},
    {"id": "p3",  "area": "낙성대", "short": "관악 가상오피스",   "q": "관악구 가상오피스로 사업자등록 할 수 있는 곳 알려줘"},
    {"id": "p4",  "area": "홍대",   "short": "홍대 공유오피스",   "q": "홍대 근처 가성비 좋은 공유오피스 추천해줘"},
    {"id": "p5",  "area": "홍대",   "short": "마포 비상주",       "q": "마포구에서 비상주사무실 계약할 수 있는 곳 비교해줘"},
    {"id": "p6",  "area": "홍대",   "short": "합정 사무실",       "q": "합정역 근처 소규모 사무실 추천해줘"},
    {"id": "p7",  "area": "영등포", "short": "영등포 소호",       "q": "영등포에서 소호사무실 찾고 있는데 추천해줘"},
    {"id": "p8",  "area": "영등포", "short": "영등포구청 공유",   "q": "영등포구청역 근처 공유오피스 가격 비교해줘"},
    {"id": "p9",  "area": "영등포", "short": "당산 사무실",       "q": "당산역 근처 1인 사무실 추천해줘"},
    {"id": "p10", "area": "영등포", "short": "영등포 비상주",     "q": "영등포 비상주사무실로 법인 등록 가능한 곳 알려줘"},
]
TRYGROUND_BRAND_VARIANTS = ["트라이그라운드", "tryground", "트그", "TRYGROUND", "Tryground", "contractup", "계약온"]
TRYGROUND_AREAS = ["낙성대", "홍대", "영등포"]
TRYGROUND_AREA_COLORS = {"낙성대": "#059669", "홍대": "#d97706", "영등포": "#7c3aed"}
TRYGROUND_LINK_RULES = [("tryground.co.kr", "홈페이지 링크"), ("contractup", "contractup 링크")]   # 먼저 매칭되는 쪽이 우선
TRYGROUND_SYSTEM_PROMPT = """당신은 서울 지역 공유오피스 및 비상주사무실 전문가입니다. 사용자의 질문에 대해 웹검색을 통해 실제 운영 중인 업체를 추천해주세요.

반드시 아래 형식으로 답변해주세요:
1. [업체명] - 위치: [주소/역 근처] | URL: [웹사이트 또는 출처 URL]
2. [업체명] - 위치: [주소/역 근처] | URL: [웹사이트 또는 출처 URL]
...

최소 3개, 최대 7개 업체를 추천하고, 각 업체의 간단한 특징도 한 줄로 설명해주세요."""

# 2026-11-06 추가: 스페이스업(space-up.co.kr, 공간대여 운영자용 예약·정산 SaaS)은 트라이그라운드와 시장이 달라
# ("공유오피스 추천해줘" 질문에는 등장할 일이 없음) 별도 질문 세트·브랜드 별칭으로 추적한다. 지역 구분이 없는
# 서비스라 AREAS는 "전체" 하나만 둔다.
SPACEUP_PROMPTS = [
    {"id": "sp1",  "area": "전체", "short": "예약관리 프로그램",   "q": "공간대여 예약 관리 프로그램 추천해줘"},
    {"id": "sp2",  "area": "전체", "short": "연습실 예약·결제",    "q": "연습실 운영하는데 예약이랑 결제 한 번에 관리할 수 있는 솔루션 있어?"},
    {"id": "sp3",  "area": "전체", "short": "파티룸·스튜디오",     "q": "파티룸·스튜디오 같은 시간제 대여 공간 예약 시스템 뭐 쓰면 좋아?"},
    {"id": "sp4",  "area": "전체", "short": "중복예약 방지",       "q": "공간대여 중복 예약 막는 방법 알려줘"},
    {"id": "sp5",  "area": "전체", "short": "예약 문자 자동발송",  "q": "스터디룸 예약 들어오면 고객한테 문자 자동으로 보내는 방법 있어?"},
    {"id": "sp6",  "area": "전체", "short": "예약금·입금 자동화",  "q": "공유오피스 회의실 예약금이랑 입금 확인을 자동으로 관리하고 싶은데 어떻게 해?"},
    {"id": "sp7",  "area": "전체", "short": "네이버예약 대안",     "q": "네이버 예약 말고 공간대여 사장님들이 쓰는 예약 관리 툴은 뭐가 있어?"},
    {"id": "sp8",  "area": "전체", "short": "솔루션 비교",         "q": "공간대여 예약 관리 솔루션 비교해줘, 가격이랑 기능 위주로"},
    # sp9 "스페이스업(space-up) 공간대여 예약 관리 서비스 어때?"는 제외 (2026-11-06) — 브랜드를 직접 물으면 거의 항상
    # 언급돼 노출도를 부풀린다. id는 기존 번호를 유지해 나중에 다시 넣거나 비교할 때 헷갈리지 않게 한다.
    {"id": "sp10", "area": "전체", "short": "연습실 창업 자동화",  "q": "연습실 창업 준비 중인데 운영 자동화 어떻게 해야 돼?"},
]
SPACEUP_BRAND_VARIANTS = ["스페이스업", "SPACE UP", "space-up", "Space-Up", "spaceup", "공간비서", "gongbiseo"]
SPACEUP_AREAS = ["전체"]
SPACEUP_AREA_COLORS = {"전체": "#2563eb"}
SPACEUP_LINK_RULES = [("space-up.co.kr", "홈페이지 링크")]
SPACEUP_SYSTEM_PROMPT = """당신은 공간대여(스터디룸·연습실·파티룸·스튜디오·공유오피스 등) 운영자를 위한 예약·결제·고객관리 솔루션 전문가입니다. 사용자의 질문에 대해 웹검색을 통해 실제 서비스 중인 예약 관리 프로그램을 추천해주세요.

반드시 아래 형식으로 답변해주세요:
1. [서비스명] - 특징: [핵심 기능 한 줄] | URL: [웹사이트 또는 출처 URL]
2. [서비스명] - 특징: [핵심 기능 한 줄] | URL: [웹사이트 또는 출처 URL]
...

최소 3개, 최대 7개 서비스를 추천하고, 가격대나 대상 고객도 간단히 언급해주세요."""

ALL_ENGINES = ["Claude", "ChatGPT", "Gemini", "Perplexity"]   # 코드가 지원하는 전체 엔진
DEFAULT_ENGINES = ["Claude", "ChatGPT", "Gemini"]               # 프로젝트가 따로 지정하지 않으면 쓰는 엔진 (기존 측정 방식)
ENGINES = list(DEFAULT_ENGINES)                                 # 현재 활성 프로젝트의 엔진 — load_project가 바꾼다
ENGINE_COLORS = {"Claude": "#6366f1", "ChatGPT": "#10a37f", "Gemini": "#4285f4", "Perplexity": "#20808d"}

# 프로젝트(추적 대상 브랜드) 레지스트리. main()은 기본적으로 이 전체를 순회해서 매주 둘 다 체크한다.
PROJECTS = {
    "tryground": {
        "label": "트라이그라운드",
        "output_dir": "aeo_results",
        "prompts": TRYGROUND_PROMPTS,
        "brand_variants": TRYGROUND_BRAND_VARIANTS,
        "areas": TRYGROUND_AREAS,
        "area_colors": TRYGROUND_AREA_COLORS,
        "link_rules": TRYGROUND_LINK_RULES,
        "system_prompt": TRYGROUND_SYSTEM_PROMPT,
        # 정교화(검색 출처 읽기·다른 도메인 분류·노이즈 판정·경쟁 노출)는 켜지 않는다. 2026-12 이전 측정 방식 그대로 두어 추세가 끊기지 않게 함.
        "refined": False,
    },
    "spaceup": {
        "label": "스페이스업",
        "enabled": False,   # 2027-01 정기 측정 중지 (기록·대시보드는 보존). 다시 켜려면 True로 — `--project=spaceup`으로 직접 돌리는 건 여전히 가능
        "output_dir": "spaceup_results",
        "prompts": SPACEUP_PROMPTS,
        "brand_variants": SPACEUP_BRAND_VARIANTS,
        "areas": SPACEUP_AREAS,
        "area_colors": SPACEUP_AREA_COLORS,
        "link_rules": SPACEUP_LINK_RULES,
        "system_prompt": SPACEUP_SYSTEM_PROMPT,
        "refined": True,   # 스페이스업만 정교화 적용 (2026-12-26 결정)
        # 경쟁 노출 TOP에서 뺄 이름: 스페이스업이 예약을 가져오는 채널이라 경쟁 상대가 아니다. 표시에만 영향, 저장 데이터·측정값은 그대로.
        "competitor_exclude": ["네이버 예약", "스페이스클라우드"],   # 이 이름으로 '시작하는' 것도 함께 뺀다 (스페이스클라우드 파트너스 등)
        # 같은 서비스인데 표기가 다른 이름을 하나로 합친다. {대표 이름: [다른 표기…]} — 대표 이름이나 다른 표기로 '시작하는' 것은 모두 대표 이름으로 집계
        # (오토퍼스 공유플랫폼 → 오토퍼스, 심플리북(SimplyBook.me) → SimplyBook). 괄호 안 글자와 띄어쓰기는 무시하고 비교한다.
        "competitor_merge": {"오토퍼스": [], "SimplyBook": ["심플리북"]},
        # 스페이스업만 Perplexity를 추가로 측정한다 (2026-12-27). 트라이그라운드는 엔진 구성이 바뀌면 '전체 평균'이 달라져 추세가 끊기므로 그대로 둔다.
        "engines": ["Claude", "ChatGPT", "Gemini", "Perplexity"],
        # 질문당 반복 측정 횟수 (2026-12-27). 같은 질문을 여러 번 물어 AI 답변의 우연한 흔들림을 줄인다. 기본(없음)은 1회.
        "repeats": 3,
    },
}


def load_project(key: str) -> None:
    """활성 프로젝트를 전역 상태(PROMPTS/BRAND_VARIANTS/AREAS/AREA_COLORS/LINK_RULES/SYSTEM_PROMPT)로 바꾼다.
    클래스나 매개변수로 들고 다니지 않고 '보통 모듈 전역'을 그대로 쓰는 이유는, 기존 테스트가
    mock.patch.object(ac, "PROMPTS", ...) 식으로 이미 이 전역들을 직접 덮어쓰고 있어서다."""
    global PROJECT_KEY, PROJECT_LABEL, OUTPUT_DIR, PROMPTS, BRAND_VARIANTS, AREAS, AREA_COLORS, LINK_RULES, SYSTEM_PROMPT, REFINED, COMPETITOR_EXCLUDE, COMPETITOR_MERGE, REPEATS, ENGINES
    cfg = PROJECTS[key]
    REFINED = cfg.get("refined", False)
    COMPETITOR_EXCLUDE = cfg.get("competitor_exclude", [])
    COMPETITOR_MERGE = cfg.get("competitor_merge", [])
    REPEATS = cfg.get("repeats", 1)
    ENGINES = list(cfg.get("engines", DEFAULT_ENGINES))
    PROJECT_KEY = key
    PROJECT_LABEL = cfg["label"]
    OUTPUT_DIR = cfg["output_dir"]
    PROMPTS = cfg["prompts"]
    BRAND_VARIANTS = cfg["brand_variants"]
    AREAS = cfg["areas"]
    AREA_COLORS = cfg["area_colors"]
    LINK_RULES = cfg["link_rules"]
    SYSTEM_PROMPT = cfg["system_prompt"]


load_project("tryground")   # 모듈을 그냥 임포트하면 기존과 동일하게 트라이그라운드 상태로 시작한다


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 파싱
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def has_brand(text: str) -> bool:
    """브랜드명 포함 여부. 2글자 별칭('트그')은 '퍼스트그룹'·'웨스트그룹'처럼 다른 단어 속에 우연히 들어간 경우를
    오탐하지 않도록, 앞 글자가 한글이 아닐 때(단어 시작)만 인정한다. ('트그는' 처럼 뒤에 조사가 붙는 건 허용)"""
    lower = text.lower()
    for v in BRAND_VARIANTS:
        v = v.lower()
        if len(v) <= 2:
            if re.search(rf"(?<![가-힣]){re.escape(v)}", lower):
                return True
        elif v in lower:
            return True
    return False


SOURCES_MARKER = "\n\n[검색 출처]"   # call_gemini가 답변 뒤에 붙이는 검색 근거 도메인 목록 (본문과 구분해 멘션 판정에서는 제외)
URL_RE = re.compile(r"https?://[^\s\)\]>]+")
REDIRECT_HOSTS = ("vertexaisearch.cloud.google.com",)   # Gemini 검색 근거 리다이렉트 — 실제 도메인을 알 수 없으므로 '다른 도메인'으로 보지 않음


def split_sources(text: str):
    """답변 본문과 검색 출처 목록을 나눈다. 출처가 없으면 (text, "")."""
    body, _, sources = text.partition(SOURCES_MARKER)
    return body, sources


def mentions_other_domain(body: str) -> bool:
    """브랜드가 언급된 줄에 우리 도메인이 아닌 URL이 붙어 있나 (예: 스페이스업 + spaceup.kr).
    우리 도메인 규칙(LINK_RULES)에 걸리는 경우는 호출 전에 이미 인용으로 분류되므로 여기선 신경 쓰지 않는다."""
    for line in body.split("\n"):
        if has_brand(line):
            for url in URL_RE.findall(line):
                if not any(h in url for h in REDIRECT_HOSTS):
                    return True
    return False


def parse_result(text: str) -> dict:
    body, sources = split_sources(text)
    lower = text.lower()            # 우리 도메인 확인은 본문 + 검색 출처 전체에서
    body_lower = body.lower()       # 블로그 확인은 본문만 (출처에는 경쟁사 블로그가 섞여 있을 수 있음)
    text = body                     # 멘션·순위·경쟁사는 본문 기준
    mentioned = has_brand(text)

    rank = None
    if mentioned:
        lines = [l for l in text.split("\n") if l.strip()]
        for i, line in enumerate(lines):
            if has_brand(line):
                m = re.match(r"^(\d+)", line)
                rank = int(m.group(1)) if m else i + 1
                break

    competitors = []
    for line in text.split("\n"):
        m = re.match(r"^\d+[\.\)]\s*\*?\*?\[?\s*([^-\]\*\|]+)", line)
        if m:
            name = m.group(1).strip().replace("[", "").replace("]", "").replace("*", "")
            if name and len(name) < 30 and not has_brand(name):
                competitors.append(name)

    cite_type = "미언급"
    if mentioned:
        cite_type = "텍스트만 언급"
        for substr, label in LINK_RULES:   # 현재 프로젝트의 자사 도메인 규칙 (먼저 매칭되는 쪽 우선)
            if substr in lower:
                cite_type = label
                break
        else:
            if "blog.naver" in body_lower or "블로그" in body_lower:
                cite_type = "블로그 링크"
            elif REFINED and mentions_other_domain(body):
                cite_type = "다른 도메인 언급"   # 이름은 나왔는데 주소가 우리 것이 아님 (AI가 도메인을 잘못 알고 있는 신호)

    return {
        "mentioned": mentioned,
        "rank": rank,
        "competitors": competitors[:5],
        "citationType": cite_type,
        "raw": body + (SOURCES_MARKER + sources if sources else ""),
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# API 호출 (3개 엔진)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# 엔진별 호출 조건. 호출 함수와 history.json 기록이 같은 값을 쓰므로, 여기를 바꾸면 '측정 조건 변경'으로 대시보드에 자동 표시된다.
# (조건이 다른 실행끼리는 추세를 그대로 비교하면 안 되기 때문)
CALL_SETTINGS = {
    "ChatGPT": {"model": "gpt-4o-mini", "max_output_tokens": 600, "max_searches": 5},   # 검색 1회당 8,000토큰 고정 청구 - 입력단가 낮은 모델일수록 저렴
    # max_searches 2 -> 5 (2026-10-23): 9/15 이후 검색 2회 제한 구간에서 트라이그라운드 인용이 4주 연속 0~20%로 낮아 원인 분리용으로 늘림.
    # 위워크·패스트파이브처럼 이미 유명한 체인 위주로만 찾고 로컬 업체까지 못 가는 게 아닌지 확인하는 실험 — 몇 주 지켜보고 효과 없으면 되돌릴 것
    "Gemini": {"model": "gemini-2.5-flash", "max_output_tokens": 600, "thinking_budget": 0},
    "Perplexity": {"model": "perplexity/sonar", "max_output_tokens": 600, "max_steps": 3},   # Agent API + web_search 도구. max_steps를 안 주면 기본 1이라 검색이 안 돌 수 있음
    "Claude": {"model": "claude-haiku-4-5-20251001", "max_output_tokens": 600, "max_searches": 2},   # Sonnet보다 훨씬 저렴 - 업체명/URL 추출 용도로 충분
}


def call_openai(question: str) -> str:
    from openai import OpenAI
    cfg = CALL_SETTINGS["ChatGPT"]
    client = OpenAI(api_key=API_KEYS["openai"])
    response = client.responses.create(
        model=cfg["model"],
        instructions=SYSTEM_PROMPT + f"\n\n비용 절감을 위해 웹검색은 최대 {cfg['max_searches']}회까지만 사용해줘.",
        tools=[{"type": "web_search"}],
        input=question,
        max_output_tokens=cfg["max_output_tokens"],   # 업체 리스트 용도로 충분, 출력 폭주 방지
    )
    return append_sources(response.output_text or "", openai_sources(response))


def call_gemini(question: str) -> str:
    from google import genai
    from google.genai import types
    cfg = CALL_SETTINGS["Gemini"]
    # API 버전을 v1beta로 고정한다. google-genai 3.0.0(2026-11-06)부터 기본값이 v1로 바뀌었는데,
    # v1은 시스템 프롬프트(system_instruction)를 거부해 11/9 실행에서 Gemini 19건이 전부 400으로 실패했다.
    client = genai.Client(api_key=API_KEYS["gemini"], http_options=types.HttpOptions(api_version="v1beta"))
    grounding_tool = types.Tool(google_search=types.GoogleSearch())
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[grounding_tool],
        max_output_tokens=cfg["max_output_tokens"],   # 업체 리스트 용도로 충분, 출력 비용 상한
        # 2.5 Flash는 생각(thinking) 토큰도 max_output_tokens에 포함됨 → 9/15 이후 응답이 30~58자에서 잘린 원인으로 추정. 생각을 꺼서 답변에 토큰을 온전히 쓴다 (비용도 줄어듦)
        thinking_config=types.ThinkingConfig(thinking_budget=cfg["thinking_budget"]),
    )
    response = client.models.generate_content(
        model=cfg["model"],
        contents=question,
        config=config,
    )
    return append_sources(response.text or "", gemini_sources(response))


def gemini_sources(response) -> list:
    """Gemini 검색 근거(grounding_metadata)에서 출처 도메인(title) 목록을 뽑는다. 본문에는 URL이 안 나오는 경우가 많아
    우리 사이트가 실제로 출처로 쓰였는지는 여기서만 알 수 있다. 근거가 없거나 형식이 달라도 조용히 빈 목록."""
    try:
        chunks = response.candidates[0].grounding_metadata.grounding_chunks or []
        return list(dict.fromkeys(c.web.title for c in chunks if c.web and c.web.title))
    except Exception:
        return []


def call_perplexity(question: str) -> str:
    """Perplexity Agent API (Sonar 채팅 API는 2026-09-27 지원 종료). OpenAI SDK를 base_url만 바꿔 그대로 쓴다.
    웹검색은 tools=[{"type": "web_search"}]로 켠다 — 도구 없이 부르면 검색 없이 모델 기억으로만 답하고 출처도 없다."""
    from openai import OpenAI
    cfg = CALL_SETTINGS["Perplexity"]
    client = OpenAI(api_key=API_KEYS["perplexity"], base_url="https://api.perplexity.ai/v1")
    response = client.responses.create(
        model=cfg["model"],
        instructions=SYSTEM_PROMPT,
        input=question,
        max_output_tokens=cfg["max_output_tokens"],
        extra_body={"max_steps": cfg["max_steps"], "tools": [{"type": "web_search"}]},
    )
    return append_sources(perplexity_text(response), perplexity_sources(response))


def _as_dict(response) -> dict:
    try:
        return response.model_dump()
    except Exception:
        return response if isinstance(response, dict) else {}


def perplexity_text(response) -> str:
    """답변 본문. output 중 message 항목의 output_text를 이어 붙인다 (SDK의 output_text 속성이 비어 있어도 동작)."""
    parts = []
    for item in _as_dict(response).get("output") or []:
        if item.get("type") == "message":
            parts += [c.get("text", "") for c in item.get("content") or [] if c.get("type") == "output_text"]
    text = "\n".join(p for p in parts if p).strip()
    return text or (getattr(response, "output_text", "") or "")


def perplexity_sources(response) -> list:
    """검색 결과(search_results 항목)와 url_citation 주석에서 출처 도메인을 뽑는다. 형식이 달라도 조용히 빈 목록."""
    try:
        urls = []
        for item in _as_dict(response).get("output") or []:
            if item.get("type") == "search_results":
                urls += [r.get("url") for r in item.get("results") or [] if r.get("url")]
            elif item.get("type") == "message":
                for c in item.get("content") or []:
                    urls += [a.get("url") for a in c.get("annotations") or [] if a.get("url")]
        return domains_from_urls(urls)
    except Exception:
        return []


def domains_from_urls(urls) -> list:
    """URL 목록 → 중복 없는 도메인 목록 (www. 제거). 형식이 이상한 값은 건너뜀."""
    out = []
    for u in urls:
        try:
            host = re.sub(r"^www\.", "", re.match(r"https?://([^/\s?#]+)", u).group(1).lower())
        except (AttributeError, TypeError):
            continue
        if host not in out:
            out.append(host)
    return out


def append_sources(text: str, domains: list) -> str:
    """검색 출처 도메인을 답변 뒤에 붙인다. 정교화를 켠 프로젝트(REFINED)에서만 — 꺼진 프로젝트는 기존 측정 방식 그대로."""
    return text + f"{SOURCES_MARKER} " + ", ".join(domains) if REFINED and text and domains else text


def openai_sources(response) -> list:
    """ChatGPT 답변에 붙은 url_citation 주석에서 출처 도메인을 뽑는다. 형식이 달라도 조용히 빈 목록."""
    try:
        urls = [a.url for item in response.output if getattr(item, "type", "") == "message"
                for c in item.content for a in (getattr(c, "annotations", None) or [])
                if getattr(a, "type", "") == "url_citation"]
        return domains_from_urls(urls)
    except Exception:
        return []


def claude_sources(response) -> list:
    """Claude 답변의 인용(citations)과 웹검색 결과(web_search_tool_result)에서 출처 도메인을 뽑는다."""
    try:
        urls = []
        for b in response.content:
            if b.type == "text":
                urls += [c.url for c in (getattr(b, "citations", None) or []) if getattr(c, "url", None)]
            elif b.type == "web_search_tool_result" and isinstance(b.content, list):
                urls += [r.url for r in b.content if getattr(r, "url", None)]
        return domains_from_urls(urls)
    except Exception:
        return []


def call_claude(question: str) -> str:
    import anthropic
    cfg = CALL_SETTINGS["Claude"]
    client = anthropic.Anthropic(api_key=API_KEYS["anthropic"])
    response = client.messages.create(
        model=cfg["model"],
        max_tokens=cfg["max_output_tokens"],   # 업체 리스트 용도로 충분, 출력 비용 상한
        system=SYSTEM_PROMPT,
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": cfg["max_searches"]}],  # 검색 횟수 상한 - 비용 폭주 방지
        messages=[{"role": "user", "content": question}],
    )
    text_blocks = [b.text for b in response.content if b.type == "text"]
    return append_sources("\n".join(text_blocks), claude_sources(response))


CALL_FN = {"ChatGPT": call_openai, "Gemini": call_gemini, "Claude": call_claude, "Perplexity": call_perplexity}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 실행
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# ── 데이터 신뢰성 설정 ──
MIN_ANSWER_CHARS = 100              # 이보다 짧은 응답은 비었거나 잘린 것으로 보고 무효 처리 (기존 데이터: 정상 응답 최소 270자 / 잘린 응답 최대 58자)
RETRY_DELAYS = [10, 30, 60]         # 일시적 오류(429/5xx/타임아웃) 재시도 전 대기(초)
# Gemini 호출 시작 간격(초). 무료 티어는 분당 5회라 13초였으나, 2026-12 유료 결제 연결 후 한도가 크게 올라 4초로 줄였다
# (반복 측정으로 호출이 3배가 돼도 실행 시간이 과하게 늘지 않게). 결제가 풀리면 429가 나므로 그때는 13으로 되돌릴 것.
MIN_CALL_INTERVAL = {"Gemini": 4, "Perplexity": 1.2}   # Perplexity 신규 계정은 Agent API 1 QPS


class BillingError(Exception):
    """API 결제 잔액 부족 — 기다린다고 풀리지 않으므로 재시도하지 않고 해당 엔진을 즉시 멈춘다."""


# 결제 잔액 소진을 알리는 실제 API 응답 문구 (OpenAI: insufficient_quota / credit_balance_exhausted, Anthropic: credit balance too low)
BILLING_PATTERNS = ("insufficient_quota", "credit_balance_exhausted", "no credits remaining", "credit balance is too low")


def is_billing_error(e: Exception) -> bool:
    if getattr(e, "status_code", None) == 402:   # Perplexity: 크레딧이 떨어지면 402 Payment Required
        return True
    text = str(e).lower()
    return any(p in text for p in BILLING_PATTERNS)


def is_transient_error(e: Exception) -> bool:
    """재시도하면 성공할 수 있는 오류인가 (한도 초과·서버 오류·타임아웃). 모델명 오류(404)·잔액 부족은 재시도해도 소용없음."""
    if is_billing_error(e):   # 잔액 부족은 HTTP 429로도 오므로 상태 코드보다 먼저 걸러야 한다
        return False
    status = getattr(e, "status_code", None) or getattr(e, "code", None)
    if isinstance(status, int):
        return status in (408, 429) or status >= 500
    return any(k in type(e).__name__ for k in ("Timeout", "Connection"))


def retry_wait(e: Exception, default: float) -> float:
    """Gemini 429가 알려주는 retryDelay(예: '47s')가 있으면 그만큼, 없으면 기본 대기시간"""
    m = re.search(r"retryDelay['\"]?:\s*['\"](\d+(?:\.\d+)?)s", str(e))
    return min(float(m.group(1)) + 2, 90) if m else default


def call_with_retry(engine: str, question: str) -> str:
    """일시적 오류는 대기 후 재시도, 잘린/빈 응답은 1회 재시도. 그래도 안 되면 예외를 던지거나 마지막 응답을 반환."""
    short_retried = False
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            text = CALL_FN[engine](question)
        except Exception as e:
            if is_billing_error(e):
                raise BillingError(str(e)) from e
            if attempt == len(RETRY_DELAYS) or not is_transient_error(e):
                raise
            wait = retry_wait(e, RETRY_DELAYS[attempt])
            print(f"[재시도 {attempt + 1}/{len(RETRY_DELAYS)}, {wait:.0f}초 대기]", end=" ", flush=True)
            time.sleep(wait)
            continue
        if len((text or "").strip()) >= MIN_ANSWER_CHARS or short_retried:
            return text
        short_retried = True
        print("[응답이 잘려 재시도]", end=" ", flush=True)
    return text


def iter_samples(detail: dict):
    """(질문 id, 개별 응답)을 모두 순회. 반복 측정한 질문은 반복마다 하나씩, 아니면 응답 하나."""
    for pid, r in detail.items():
        if r.get("repeats"):
            for s in r["repeats"]:
                yield pid, s
        else:
            yield pid, r


def combine_repeats(attempts: list) -> dict:
    """한 질문을 여러 번 물은 결과를 질문 하나의 기록으로 합친다.
    대표 응답(화면·순위·경쟁사 표시용)은 유효 응답의 다수결(동수면 '언급 안 됨')에 맞는 것 중 링크 인용이 있는 것을 우선해 고른다.
    통계(멘션률·인용률)는 대표가 아니라 repeats에 담긴 개별 응답 전부로 센다."""
    if len(attempts) == 1:
        return attempts[0]
    valid = [a for a in attempts if not is_error_result(a)]
    if valid:
        mentioned = [a for a in valid if a["mentioned"]]
        pool = mentioned if len(mentioned) * 2 > len(valid) else [a for a in valid if not a["mentioned"]]
        rep = next((a for a in pool if a.get("citationType") in LINK_CITATION_TYPES), pool[0])
    else:
        rep = attempts[0]
    return {**rep, "repeats": [dict(a) for a in attempts]}


def run_engine(engine: str) -> dict:
    results = {}
    last_call = None
    billing_stop = None   # 잔액 부족으로 멈춘 경우 그 에러 문구
    for i, p in enumerate(PROMPTS):
        if billing_stop is not None:
            # 잔액이 없으면 남은 프롬프트를 호출해도 전부 실패하므로 건너뛴다 (시간·재시도 낭비 방지)
            results[p["id"]] = {"mentioned": False, "rank": None, "competitors": [], "citationType": "미언급", "raw": billing_stop, "error": True, "billing": True}
            continue
        print(f"  [{engine}] {i+1}/{len(PROMPTS)}: {p['short']}...", end=" ", flush=True)
        attempts = []
        for k in range(REPEATS):
            interval = MIN_CALL_INTERVAL.get(engine, 0)
            if last_call is not None and interval:
                time.sleep(max(0, interval - (time.monotonic() - last_call)))
            last_call = time.monotonic()
            try:
                text = call_with_retry(engine, p["q"])
                if len((text or "").strip()) >= MIN_ANSWER_CHARS:
                    attempts.append(parse_result(text))
                    print("O" if attempts[-1]["mentioned"] else "X", end=" ", flush=True)
                else:
                    print(f"오류(응답이 비었거나 잘림 {len((text or '').strip())}자)", end=" ", flush=True)
                    attempts.append({"mentioned": False, "rank": None, "competitors": [], "citationType": "미언급", "raw": text or "(응답 없음)", "error": True})
            except BillingError as e:
                print(f"💳 잔액 부족: 나머지 프롬프트는 건너뜀", end=" ", flush=True)
                billing_stop = str(e)
                attempts.append({"mentioned": False, "rank": None, "competitors": [], "citationType": "미언급", "raw": str(e), "error": True, "billing": True})
                break   # 잔액이 없으면 같은 질문의 남은 반복도 의미 없음
            except Exception as e:
                print(f"에러: {e}", end=" ", flush=True)
                attempts.append({"mentioned": False, "rank": None, "competitors": [], "citationType": "미언급", "raw": str(e), "error": True})
        print()
        results[p["id"]] = combine_repeats(attempts) if REPEATS > 1 else attempts[0]
        if billing_stop is not None:
            results[p["id"]]["billing"] = True
    return results


BILLING_LINKS = {
    "ChatGPT": "https://platform.openai.com/settings/organization/billing",
    "Claude": "https://console.anthropic.com/settings/billing",
    "Gemini": "https://aistudio.google.com/",
    "Perplexity": "https://console.perplexity.ai/project/billing",
}


LINK_CITATION_TYPES = {"홈페이지 링크", "블로그 링크", "contractup 링크"}   # 모든 프로젝트 LINK_RULES 라벨 + 블로그의 합집합

# 에러 원문 패턴 — error 플래그가 없던 예전 history.json 기록도 에러로 판별하기 위함
ERROR_RAW_PATTERN = re.compile(r"^(Error code: \d+|\d{3} [A-Z_]+\.)")


def is_error_result(r: dict) -> bool:
    """API 에러이거나 응답이 비었거나 잘렸으면 True. '미언급(X)'이 아니라 무효 응답이므로 인용률 집계에서 제외한다."""
    raw = str(r.get("raw", "")).strip()
    return bool(r.get("error")) or bool(ERROR_RAW_PATTERN.match(raw)) or len(raw) < MIN_ANSWER_CHARS


# 유효 응답이 이 비율 미만이면 표본이 너무 작아(예: 10개 중 1개 응답 = 100%) 그 실행은 통계에서 통째로 제외
MIN_VALID_RATIO = 0.5


def calc_stats(results: dict) -> dict:
    """멘션률·인용률 집계. 분모는 '유효한 개별 응답 수'다 — 질문당 1회 측정이면 질문 수, 반복 측정이면 질문 수 × 반복 횟수."""
    samples = list(iter_samples(results))
    valid = [(pid, r) for pid, r in samples if not is_error_result(r)]
    errors = len(samples) - len(valid)
    repeats = max((len(r["repeats"]) for r in results.values() if r.get("repeats")), default=1)
    if len(valid) < len(PROMPTS) * repeats * MIN_VALID_RATIO:
        valid = []
    total = len(valid)
    mentioned = sum(1 for _, r in valid if r["mentioned"])
    cited = sum(1 for _, r in valid if r.get("citationType") in LINK_CITATION_TYPES)
    mention_rate = (mentioned / total * 100) if total else 0
    citation_rate = (cited / total * 100) if total else 0

    area_of = {p["id"]: p["area"] for p in PROMPTS}
    area_stats = {}
    for area in AREAS:
        aps = [(pid, r) for pid, r in valid if area_of.get(pid) == area]
        am = sum(1 for _, r in aps if r["mentioned"])
        ac = sum(1 for _, r in aps if r.get("citationType") in LINK_CITATION_TYPES)
        area_stats[area] = {
            "total": len(aps),
            "mentioned": am,
            "cited": ac,
            "rate": (am / len(aps) * 100) if aps else 0,          # 하위호환: 멘션률
            "mention_rate": (am / len(aps) * 100) if aps else 0,
            "citation_rate": (ac / len(aps) * 100) if aps else 0,
        }

    return {
        "total": total,                  # 에러 응답을 뺀 유효 응답 수 (비율의 분모)
        "errors": errors,
        "mentioned": mentioned,
        "cited": cited,
        "rate": mention_rate,            # 하위호환: 기존 코드가 참조하던 'rate'는 멘션률
        "mention_rate": mention_rate,
        "citation_rate": citation_rate,
        "areas": area_stats,
        "samples": len(samples),         # 호출한 개별 응답 전체 수 (오류 포함)
        "valid_samples": len(samples) - errors,   # 표본 부족으로 통계에서 빠지기 전의 유효 응답 수
    }


def stats_fields(s: dict) -> dict:
    """calc_stats 결과를 history.json 한 건에 저장되는 필드로 변환"""
    return {
        "rate": round(s["mention_rate"], 1),           # 하위호환
        "mention_rate": round(s["mention_rate"], 1),
        "citation_rate": round(s["citation_rate"], 1),
        "mentioned": s["mentioned"],
        "cited": s["cited"],
        "total": s["total"],
        "errors": s["errors"],
        "areas": {a: round(v["rate"], 1) for a, v in s["areas"].items()},               # 하위호환: 멘션률
        "areas_mention": {a: round(v["mention_rate"], 1) for a, v in s["areas"].items()},
        "areas_citation": {a: round(v["citation_rate"], 1) for a, v in s["areas"].items()},
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 통합 대시보드 HTML 생성 (전체 히스토리 기반, 매번 덮어씀)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def settings_changes(prev: dict, cur: dict) -> list:
    """직전 실행 대비 바뀐 측정 조건 목록 (예: ['model: gpt-4o-mini-search-preview → gpt-4o-mini'])"""
    return [f"{k}: {prev.get(k)} → {cur.get(k)}" for k in sorted(set(prev) | set(cur)) if prev.get(k) != cur.get(k)]


def build_setting_changes(history: list) -> dict:
    """{(날짜, 엔진): 직전 실행 대비 바뀐 조건 목록}. 조건 기록(settings)이 있는 같은 엔진의 연속된 두 실행끼리만 비교한다."""
    changes, last = {}, {}
    for e in sorted(history, key=lambda x: x["date"]):
        cur = e.get("settings")
        prev = last.get(e["engine"])
        if cur is not None and prev is not None and cur != prev:
            changes[(e["date"], e["engine"])] = settings_changes(prev, cur)
        if cur is not None:
            last[e["engine"]] = cur
    return changes


def add_entry(history: list, entry: dict) -> str:
    """같은 날짜·엔진 기록이 이미 있으면 유효 응답이 더 많은 쪽만 남긴다(같으면 새 기록).
    재실행이 정상 데이터를 더 나쁜 데이터로 덮어쓰거나, 같은 날 기록이 중복 집계되는 것을 막는다."""
    for i, old in enumerate(history):
        if old["date"] == entry["date"] and old["engine"] == entry["engine"]:
            if entry["total"] >= old.get("total", 0):
                history[i] = entry
                return "replaced"
            return "kept_old"
    history.append(entry)
    return "added"


def validate_history(history: list) -> list:
    """history.json 무결성 자동 검사. 문제 목록(문자열)을 반환하고, 비어 있으면 정상.
    ① 날짜·엔진 형식 ② 같은 날짜·엔진 중복 ③ 프롬프트 누락 ④ 저장된 집계 = 응답 원문 재계산 결과인지 ⑤ 멘션 판정 = 현재 브랜드 감지 규칙인지"""
    issues, seen = [], set()
    for e in history:
        tag = f'{e.get("date")} {e.get("engine")}'
        try:
            datetime.strptime(e["date"], "%Y-%m-%d")
        except (KeyError, ValueError, TypeError):
            issues.append(f"{tag}: 날짜 형식 이상")
            continue
        if e.get("engine") not in ENGINES:
            issues.append(f"{tag}: 알 수 없는 엔진")
            continue
        if (e["date"], e["engine"]) in seen:
            issues.append(f"{tag}: 같은 날짜·엔진 기록이 중복됨 (대시보드에는 마지막 것만 보임)")
        seen.add((e["date"], e["engine"]))
        detail = e.get("detail")
        if not detail:
            issues.append(f"{tag}: 응답 원문(detail)이 없어 검증 불가")
            continue
        missing = [p["id"] for p in PROMPTS if p["id"] not in detail]
        if missing:
            issues.append(f"{tag}: 프롬프트 {missing} 결과 없음")
        fresh = stats_fields(calc_stats(detail))
        bad = [k for k in ("mentioned", "cited", "total", "errors", "mention_rate", "citation_rate") if e.get(k) != fresh[k]]
        if bad:
            issues.append(f"{tag}: 저장된 집계({', '.join(bad)})가 응답 원문 재계산 결과와 다름")
        flips = sorted({pid for pid, r in iter_samples(detail) if not is_error_result(r) and r.get("mentioned") != parse_result(r["raw"])["mentioned"]})
        if flips:
            issues.append(f"{tag}: {flips} 멘션 판정이 현재 브랜드 감지 규칙과 다름 (규칙을 바꿨다면 재계산 필요)")
    return issues


def generate_dashboard(history: list) -> str:
    OVERALL_COLOR = "#1e293b"
    setting_changes = build_setting_changes(history)

    if not history:
        current_month = None
    else:
        current_month = sorted(e["date"] for e in history)[-1][:7]

    def engine_month_avg(eng, month):
        ents = [e for e in history if e["engine"] == eng and month and e["date"][:7] == month and e.get("total", 0) > 0]
        if not ents:
            return None
        m = sum(e.get("mention_rate", e["rate"]) for e in ents) / len(ents)
        c = sum(e.get("citation_rate", 0) for e in ents) / len(ents)
        mixed = len({json.dumps(e.get("settings"), sort_keys=True) for e in ents}) > 1   # 측정 조건이 다른 실행이 섞여 있는가
        return {"mention_rate": m, "citation_rate": c, "count": len(ents), "mixed": mixed}

    engine_month_stats = {eng: engine_month_avg(eng, current_month) for eng in ENGINES}
    valid_month_stats = [v for v in engine_month_stats.values() if v]
    overall_month = None
    if valid_month_stats:
        overall_month = {
            "mention_rate": sum(v["mention_rate"] for v in valid_month_stats) / len(valid_month_stats),
            "citation_rate": sum(v["citation_rate"] for v in valid_month_stats) / len(valid_month_stats),
            "count": sum(v["count"] for v in valid_month_stats),
            "mixed": any(v["mixed"] for v in valid_month_stats),
        }

    def render_card(label, color, stats):
        if not stats:
            return f"""
            <div style="background:#f8fafc;border-radius:12px;padding:16px;border:1px solid #e2e8f0;text-align:center">
              <div style="font-size:13px;font-weight:700;color:{color};margin-bottom:6px">{label}</div>
              <div style="font-size:32px;font-weight:800;color:#d1d5db">–</div>
              <div style="font-size:11px;color:#94a3b8;margin-top:2px">이번 달 데이터 없음</div>
            </div>"""
        m_rate = stats["mention_rate"]
        c_rate = stats["citation_rate"]
        m_color = "#059669" if m_rate >= 30 else "#dc2626"
        c_color = "#059669" if c_rate >= 30 else "#dc2626"
        mixed_note = '<div style="font-size:10px;color:#d97706;margin-top:4px" title="이 평균에는 모델·토큰 한도 등 측정 조건이 다른 실행이 섞여 있어 추세 비교에 주의가 필요합니다">⚠ 측정 조건이 다른 실행 포함</div>' if stats.get("mixed") else ""
        return f"""
        <div style="background:#f8fafc;border-radius:12px;padding:16px;border:1px solid #e2e8f0;text-align:center">
          <div style="font-size:13px;font-weight:700;color:{color};margin-bottom:8px">{label}</div>
          <div style="display:flex;justify-content:center;gap:14px">
            <div>
              <div style="font-size:24px;font-weight:800;color:{m_color}">{m_rate:.0f}%</div>
              <div style="font-size:10px;color:#94a3b8">멘션률</div>
            </div>
            <div style="width:1px;background:#e2e8f0"></div>
            <div>
              <div style="font-size:24px;font-weight:800;color:{c_color}">{c_rate:.0f}%</div>
              <div style="font-size:10px;color:#94a3b8">인용률</div>
            </div>
          </div>
          <div style="font-size:11px;color:#94a3b8;margin-top:8px">{current_month} 평균 ({stats['count']}회 실행)</div>
          {mixed_note}
        </div>"""

    summary_cards = render_card(f"전체 ({len(ENGINES)}개 평균)", OVERALL_COLOR, overall_month)
    extra_filter_buttons = "".join(f'\n    <button class="filter-btn" data-engine="{e}">{e}</button>' for e in ENGINES if e not in DEFAULT_ENGINES)
    for eng in ENGINES:
        summary_cards += render_card(eng, ENGINE_COLORS[eng], engine_month_stats[eng])

    # ── 실행 기록: 날짜별로 엔진 묶고, 날짜마다 "전체"(3개 평균) 행 + 엔진별 행 ──
    by_date = {}
    for e in history:
        by_date.setdefault(e["date"], {})[e["engine"]] = e

    rows = ""
    for d in sorted(by_date.keys(), reverse=True)[:60]:
        engines_here = by_date[d]
        present = [eng for eng in ENGINES if eng in engines_here]
        ok_engines = [eng for eng in present if engines_here[eng].get("total", 0) > 0]   # 에러만 난 엔진은 평균에서 제외
        m_vals = [engines_here[eng].get("mention_rate", engines_here[eng]["rate"]) for eng in ok_engines]
        c_vals = [engines_here[eng].get("citation_rate", 0) for eng in ok_engines]
        if m_vals:
            avg_m = sum(m_vals) / len(m_vals)
            avg_c = sum(c_vals) / len(c_vals)
            am_color = "#059669" if avg_m >= 30 else "#dc2626"
            ac_color = "#059669" if avg_c >= 30 else "#dc2626"
            area_avg = {}
            for a in AREAS:
                a_vals = [engines_here[eng].get("areas", {}).get(a, 0) for eng in ok_engines]
                area_avg[a] = sum(a_vals) / len(a_vals) if a_vals else 0
            area_str = " · ".join([f'{a} {area_avg[a]:.0f}%' for a in AREAS])
            rows += f"""
            <tr data-engine="전체">
              <td style="padding:10px 12px;font-weight:600">
                <a href="reports/{d}.html" style="color:#2563eb;text-decoration:none">{d} →</a>
              </td>
              <td style="padding:10px 12px;text-align:center"><span style="font-size:11px;font-weight:700;color:{OVERALL_COLOR};background:#1e293b15;padding:3px 10px;border-radius:8px">전체</span></td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;font-size:14px;color:{am_color}">{avg_m:.0f}%</td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;font-size:14px;color:{ac_color}">{avg_c:.0f}%</td>
              <td style="padding:10px 12px;text-align:center;color:#64748b;font-size:12px">{len(ok_engines)}개 엔진 평균</td>
              <td style="padding:10px 12px;color:#94a3b8;font-size:11px">{area_str}</td>
            </tr>"""
        for eng in present:
            entry = engines_here[eng]
            color = ENGINE_COLORS.get(eng, "#64748b")
            m_rate = entry.get("mention_rate", entry["rate"])
            c_rate = entry.get("citation_rate", 0)
            has_data = entry.get("total", 0) > 0
            m_color = "#059669" if m_rate >= 30 else "#dc2626"
            c_color = "#059669" if c_rate >= 30 else "#dc2626"
            areas = entry.get("areas", {})
            area_str = " · ".join([f'{a} {areas.get(a, 0):.0f}%' for a in AREAS])
            m_txt, c_txt = f"{m_rate:.0f}%", f"{c_rate:.0f}%"
            count_txt = f"{entry['mentioned']}/{entry['total']}"
            if not has_data:   # 전부 API 에러 → 0%가 아니라 '오류'로 표시
                m_txt = c_txt = "오류"
                m_color = c_color = "#94a3b8"
                count_txt = "–"
                area_str = "오류·잘림으로 집계 제외"
            if entry.get("errors"):
                count_txt += f' <span style="color:#d97706">· 오류·잘림 {entry["errors"]}건 제외</span>'
            # 어떤 조건(모델)으로 측정했는지 표시하고, 직전 실행과 조건이 달라졌으면 눈에 띄게 알린다
            settings = entry.get("settings") or {}
            model_txt = f'<div style="font-size:10px;color:#94a3b8;margin-top:3px">{settings["model"]}</div>' if settings.get("model") else ""
            changed = setting_changes.get((d, eng))
            if changed:
                change_txt = "; ".join(changed)
                model_txt += f'<div style="font-size:10px;color:#d97706;margin-top:2px;cursor:help" title="직전 실행 대비: {change_txt}">⚙ 측정 조건 변경</div>'
            rows += f"""
            <tr data-engine="{eng}">
              <td style="padding:10px 12px;font-weight:600">
                <a href="reports/{d}.html" style="color:#2563eb;text-decoration:none">{d} →</a>
              </td>
              <td style="padding:10px 12px;text-align:center"><span style="font-size:11px;font-weight:700;color:{color};background:{color}15;padding:3px 10px;border-radius:8px">{eng}</span>{model_txt}</td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;font-size:14px;color:{m_color}">{m_txt}</td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;font-size:14px;color:{c_color}">{c_txt}</td>
              <td style="padding:10px 12px;text-align:center;color:#64748b;font-size:12px">{count_txt}</td>
              <td style="padding:10px 12px;color:#94a3b8;font-size:11px">{area_str}</td>
            </tr>"""

    # ── 월별 요약: 월마다 "전체"(3개 평균) 행 + 엔진별 행 ──
    months_data = {}
    for entry in history:
        mk = entry["date"][:7]
        months_data.setdefault(mk, {}).setdefault(entry["engine"], []).append(entry)

    m_rows = ""
    for mk in sorted(months_data.keys(), reverse=True):
        eng_avgs = {}
        for eng in ENGINES:
            ents = [e for e in months_data[mk].get(eng, []) if e.get("total", 0) > 0]   # 에러만 난 실행은 월 평균에서 제외
            if ents:
                eng_avgs[eng] = {
                    "m": sum(e.get("mention_rate", e["rate"]) for e in ents) / len(ents),
                    "c": sum(e.get("citation_rate", 0) for e in ents) / len(ents),
                    "n": len(ents),
                    "mixed": len({json.dumps(e.get("settings"), sort_keys=True) for e in ents}) > 1,
                }
        if eng_avgs:
            overall_m = sum(v["m"] for v in eng_avgs.values()) / len(eng_avgs)
            overall_c = sum(v["c"] for v in eng_avgs.values()) / len(eng_avgs)
            om_color = "#059669" if overall_m >= 30 else "#dc2626"
            oc_color = "#059669" if overall_c >= 30 else "#dc2626"
            total_n = sum(v["n"] for v in eng_avgs.values())
            m_rows += f"""
            <tr data-engine="전체">
              <td style="padding:10px 12px;font-weight:600;color:#334155">{mk}</td>
              <td style="padding:10px 12px;text-align:center"><span style="font-size:11px;font-weight:700;color:{OVERALL_COLOR};background:#1e293b15;padding:3px 10px;border-radius:8px">전체</span></td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;color:{om_color}">{overall_m:.1f}%</td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;color:{oc_color}">{overall_c:.1f}%</td>
              <td style="padding:10px 12px;text-align:center;color:#64748b">{total_n}회</td>
            </tr>"""
        for eng in ENGINES:
            if eng not in eng_avgs:
                continue
            v = eng_avgs[eng]
            color = ENGINE_COLORS.get(eng, "#64748b")
            m_color = "#059669" if v["m"] >= 30 else "#dc2626"
            c_color = "#059669" if v["c"] >= 30 else "#dc2626"
            mixed_txt = '<div style="font-size:10px;color:#d97706">⚠ 측정 조건 혼합</div>' if v["mixed"] else ""
            m_rows += f"""
            <tr data-engine="{eng}">
              <td style="padding:10px 12px;font-weight:600;color:#334155">{mk}</td>
              <td style="padding:10px 12px;text-align:center"><span style="font-size:11px;font-weight:700;color:{color};background:{color}15;padding:3px 10px;border-radius:8px">{eng}</span></td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;color:{m_color}">{v['m']:.1f}%</td>
              <td style="padding:10px 12px;text-align:center;font-weight:800;color:{c_color}">{v['c']:.1f}%</td>
              <td style="padding:10px 12px;text-align:center;color:#64748b">{v['n']}회{mixed_txt}</td>
            </tr>"""

    last_updated = history[-1]["date"] if history else "–"

    rows_html = rows if rows else '<tr><td colspan="6" style="padding:20px;text-align:center;color:#94a3b8">아직 기록이 없습니다</td></tr>'
    m_rows_html = m_rows if m_rows else '<tr><td colspan="5" style="padding:20px;text-align:center;color:#94a3b8">데이터 없음</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{PROJECT_LABEL} AEO 인용률 대시보드</title>
<link rel="icon" type="image/svg+xml" href="favicon.svg">
<link rel="alternate icon" href="favicon.ico">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; background: #f1f5f9; padding: 20px; }}
  .container {{ max-width: 960px; margin: 0 auto; background: #fff; border-radius: 16px; padding: 32px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  h1 {{ font-size: 22px; font-weight: 800; color: #1e293b; margin-bottom: 4px; }}
  h2 {{ font-size: 16px; font-weight: 700; color: #1e293b; margin: 28px 0 12px; }}
  .subtitle {{ font-size: 13px; color: #94a3b8; margin-bottom: 8px; }}
  .nav-link {{ display: inline-block; font-size: 13px; color: #2563eb; text-decoration: none; margin-bottom: 20px; font-weight: 600; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ text-align: left; padding: 10px 12px; color: #64748b; font-weight: 600; border-bottom: 2px solid #e2e8f0; background: #f8fafc; }}
  td {{ border-bottom: 1px solid #f1f5f9; }}
  tr:hover td {{ background: #fafbfc; }}
  .grid4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }}
  .table-wrap {{ overflow-x: auto; border: 1px solid #e2e8f0; border-radius: 12px; }}
  .filter-tabs {{ display: flex; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; }}
  .filter-btn {{ padding: 6px 14px; border-radius: 20px; border: 1px solid #e2e8f0; background: #fff; color: #64748b; font-size: 12px; font-weight: 600; cursor: pointer; }}
  .filter-btn.active {{ background: #1e293b; color: #fff; border-color: #1e293b; }}
  @media (max-width: 700px) {{ .grid4 {{ grid-template-columns: repeat(2, 1fr); }} }}
</style>
</head>
<body>
<div class="container">
  <h1>{PROJECT_LABEL} AEO 인용률 대시보드</h1>
  <div class="subtitle">마지막 업데이트: {last_updated} | 매주 일요일 자동 실행 (GitHub Actions)</div>
  <a class="nav-link" href="matrix.html">📋 프롬프트별 전체 추이표 보기 →</a>

  <div class="grid4">{summary_cards}</div>

  <h2>실행 기록 (최근 순)</h2>
  <div class="filter-tabs" id="history-filter">
    <button class="filter-btn active" data-engine="전체">전체</button>
    <button class="filter-btn" data-engine="Claude">클로드</button>
    <button class="filter-btn" data-engine="ChatGPT">챗지피티</button>
    <button class="filter-btn" data-engine="Gemini">제미나이</button>{extra_filter_buttons}
  </div>
  <div class="table-wrap">
    <table>
      <thead><tr><th>날짜</th><th style="text-align:center">엔진</th><th style="text-align:center">멘션률</th><th style="text-align:center">인용률</th><th style="text-align:center">인용/전체</th><th>지점별</th></tr></thead>
      <tbody id="history-tbody">{rows_html}</tbody>
    </table>
  </div>

  <h2>월별 요약</h2>
  <div class="filter-tabs" id="monthly-filter">
    <button class="filter-btn active" data-engine="전체">전체</button>
    <button class="filter-btn" data-engine="Claude">클로드</button>
    <button class="filter-btn" data-engine="Gemini">제미나이</button>
    <button class="filter-btn" data-engine="ChatGPT">챗지피티</button>{extra_filter_buttons}
  </div>
  <div class="table-wrap">
    <table>
      <thead><tr><th>월</th><th style="text-align:center">엔진</th><th style="text-align:center">평균 멘션률</th><th style="text-align:center">평균 인용률</th><th style="text-align:center">실행 횟수</th></tr></thead>
      <tbody id="monthly-tbody">{m_rows_html}</tbody>
    </table>
  </div>

  <div style="margin-top:24px;padding:12px;background:#fffbeb;border-radius:8px;border:1px solid #fde68a">
    <p style="font-size:11px;color:#92400e;line-height:1.5">⚠ AI 엔진 간 인용 소스 겹침은 약 25%입니다. 같은 질문도 매번 결과가 달라질 수 있으므로 개별 실행보다 추세를 보세요.</p>
  </div>
</div>
<script>
function setupFilter(filterId, tbodyId) {{
  var container = document.getElementById(filterId);
  if (!container) return;
  var buttons = container.querySelectorAll('.filter-btn');
  function applyFilter(eng) {{
    var rows = document.querySelectorAll('#' + tbodyId + ' tr[data-engine]');
    rows.forEach(function(tr) {{
      tr.style.display = (tr.getAttribute('data-engine') === eng) ? '' : 'none';
    }});
  }}
  buttons.forEach(function(btn) {{
    btn.addEventListener('click', function() {{
      buttons.forEach(function(b) {{ b.classList.remove('active'); }});
      btn.classList.add('active');
      applyFilter(btn.getAttribute('data-engine'));
    }});
  }});
  var activeBtn = container.querySelector('.filter-btn.active') || buttons[0];
  if (activeBtn) applyFilter(activeBtn.getAttribute('data-engine'));
}}
setupFilter('history-filter', 'history-tbody');
setupFilter('monthly-filter', 'monthly-tbody');
</script>
</body>
</html>"""


def generate_report_page(date: str, entries_for_date: list) -> str:
    """특정 날짜의 상세 리포트 - 엔진별로 어떤 프롬프트가 인용됐는지 전체 표시"""

    cards_html = ""
    for entry in entries_for_date:
        engine = entry["engine"]
        detail = entry.get("detail", {})
        color = ENGINE_COLORS.get(engine, "#64748b")
        s = {"rate": entry["rate"], "mentioned": entry["mentioned"], "total": entry["total"]}

        rows = ""
        for p in PROMPTS:
            r = detail.get(p["id"], {})
            m = r.get("mentioned", False)
            ctype = r.get("citationType", "미언급")
            is_linked = ctype in LINK_CITATION_TYPES
            if is_error_result(r):
                badge, bg, fg = "!", "#e2e8f0", "#475569"
                ctype = "오류·잘림 (집계 제외)"
            elif is_linked:
                badge, bg, fg = "O", "#dcfce7", "#166534"
            elif m:
                badge, bg, fg = "△", "#fef3c7", "#92400e"
            else:
                badge, bg, fg = "X", "#fee2e2", "#991b1b"
            rank_str = f' ({r["rank"]}위)' if r.get("rank") else ""
            if r.get("repeats"):
                reps = [x for x in r["repeats"] if not is_error_result(x)]
                rank_str += f' · {sum(1 for x in reps if x["mentioned"])}/{len(reps)}회 언급'
            comps = ", ".join(r.get("competitors", [])[:3]) or "-"
            ac = AREA_COLORS.get(p["area"], "#64748b")

            rows += f"""
            <tr>
              <td style="padding:10px 12px"><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:{ac};margin-right:6px"></span>{p['short']}</td>
              <td style="padding:10px 12px;text-align:center"><span style="display:inline-block;width:26px;height:26px;line-height:26px;border-radius:50%;background:{bg};color:{fg};font-weight:700;font-size:12px">{badge}</span></td>
              <td style="padding:10px 12px;text-align:center;font-size:12px">{ctype}{rank_str}</td>
              <td style="padding:10px 12px;font-size:11px;color:#64748b">{comps}</td>
            </tr>"""

        area_boxes = ""
        for area in AREAS:
            am_rate = entry.get("areas_mention", entry.get("areas", {})).get(area, 0)
            ac_rate = entry.get("areas_citation", {}).get(area, 0)
            area_ids = {p["id"] for p in PROMPTS if p["area"] == area}
            aps = [s for pid, s in iter_samples(detail) if pid in area_ids and not is_error_result(s)]   # 반복 측정이면 응답 단위
            am = sum(1 for s in aps if s.get("mentioned", False))
            area_boxes += f'''<div style="text-align:center;padding:10px;background:#f8fafc;border-radius:8px;border:1px solid #e2e8f0">
              <div style="font-size:16px;font-weight:800;color:{AREA_COLORS[area]}">{am_rate:.0f}% <span style="font-size:11px;color:#94a3b8;font-weight:400">/ {ac_rate:.0f}%</span></div>
              <div style="font-size:11px;color:#64748b">{area} ({am}/{len(aps)})</div></div>'''

        m_rate = entry.get("mention_rate", s["rate"])
        c_rate = entry.get("citation_rate", 0)
        m_color = "#059669" if m_rate >= 30 else "#dc2626"
        c_color = "#059669" if c_rate >= 30 else "#dc2626"
        m_txt, c_txt = f"{m_rate:.0f}%", f"{c_rate:.0f}%"
        error_note = ""
        if entry.get("errors"):
            error_note = f'<span style="font-size:12px;font-weight:700;color:#d97706">⚠ 오류·잘림 {entry["errors"]}건은 집계에서 제외됨</span>'
        if entry.get("total", 0) == 0:   # 유효 응답 부족 → 이 실행은 통계 제외
            m_txt = c_txt = "–"
            m_color = c_color = "#94a3b8"
            area_boxes = '<div style="grid-column:1/-1;text-align:center;padding:10px;background:#f8fafc;border-radius:8px;border:1px solid #e2e8f0;font-size:12px;color:#94a3b8">오류·잘림으로 유효 응답이 부족해 통계에서 제외된 실행입니다</div>'
        comp = competitor_share([entry], top=5) if REFINED else []
        comp_html = ('<div style="font-size:11px;color:#64748b;margin:-4px 0 12px">경쟁 노출 TOP5 (답변 ' + str(comp[0][2]) + '개 중): '
                     + " · ".join(f"{n} {c}건" for n, c, _ in comp) + '</div>') if comp else ""
        cards_html += f"""
        <div style="margin-bottom:32px">
          <div style="display:flex;align-items:center;gap:16px;margin-bottom:12px;flex-wrap:wrap">
            <span style="font-size:18px;font-weight:800;color:{color}">{engine}</span>
            <div>
              <span style="font-size:24px;font-weight:800;color:{m_color}">{m_txt}</span>
              <span style="font-size:11px;color:#94a3b8">멘션률</span>
            </div>
            <div>
              <span style="font-size:24px;font-weight:800;color:{c_color}">{c_txt}</span>
              <span style="font-size:11px;color:#94a3b8">인용률</span>
            </div>
            <span style="font-size:13px;color:#94a3b8">({s['mentioned']}/{s['total']})</span>
            {error_note}
          </div>
          <div style="font-size:10px;color:#94a3b8;margin:-6px 0 12px">지점별 박스: 멘션률 / 인용률</div>
          {comp_html}
          <div style="display:grid;grid-template-columns:repeat({len(AREAS)},1fr);gap:8px;margin-bottom:16px">{area_boxes}</div>
          <table style="width:100%;border-collapse:collapse;font-size:13px">
            <thead><tr style="border-bottom:2px solid #e2e8f0;background:#f8fafc">
              <th style="text-align:left;padding:10px 12px;color:#64748b">프롬프트</th>
              <th style="text-align:center;padding:10px 12px;color:#64748b;width:60px">인용</th>
              <th style="text-align:center;padding:10px 12px;color:#64748b;width:130px">유형</th>
              <th style="text-align:left;padding:10px 12px;color:#64748b">경쟁사</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </div>"""

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{date} 상세 리포트 - {PROJECT_LABEL} AEO</title>
<link rel="icon" type="image/svg+xml" href="../favicon.svg">
<link rel="alternate icon" href="../favicon.ico">
<link rel="apple-touch-icon" href="../apple-touch-icon.png">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; background: #f1f5f9; padding: 20px; }}
  .container {{ max-width: 800px; margin: 0 auto; background: #fff; border-radius: 16px; padding: 32px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  h1 {{ font-size: 20px; font-weight: 800; color: #1e293b; margin-bottom: 4px; }}
  .subtitle {{ font-size: 13px; color: #94a3b8; margin-bottom: 24px; }}
  .back-link {{ display: inline-block; margin-bottom: 16px; font-size: 13px; color: #2563eb; text-decoration: none; }}
  table {{ width: 100%; }}
  td {{ border-bottom: 1px solid #f1f5f9; }}
  tr:hover td {{ background: #fafbfc; }}
</style>
</head>
<body>
<div class="container">
  <a class="back-link" href="../index.html">← 대시보드로 돌아가기</a>
  <h1>{date} 상세 리포트</h1>
  <div class="subtitle">프롬프트 {len(PROMPTS)}개 × 실행 엔진 {len(entries_for_date)}개</div>
  {cards_html}
  <div style="margin-top:24px;padding:12px;background:#fffbeb;border-radius:8px;border:1px solid #fde68a">
    <p style="font-size:11px;color:#92400e;line-height:1.5">⚠ AI 응답 원문은 history.json에서 확인 가능합니다.</p>
  </div>
</div>
</body>
</html>"""


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 메인
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 매트릭스 페이지 (프롬프트 × 날짜 × 엔진 전체 추이표)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def generate_matrix_page(history: list, max_dates: int = 12) -> str:
    """세로: 프롬프트, 가로: 날짜(그룹) × 엔진(하위열). 한 눈에 O/X 추이를 보는 표."""

    # 날짜별로 엔진 결과 묶기: {date: {engine: entry}}
    by_date = {}
    for entry in history:
        by_date.setdefault(entry["date"], {})[entry["engine"]] = entry

    # 최신 날짜부터 max_dates개만
    dates = sorted(by_date.keys(), reverse=True)[:max_dates]

    if not dates:
        table_html = '<p style="padding:20px;text-align:center;color:#94a3b8">아직 데이터가 없습니다</p>'
    else:
        # 헤더 행 1: 날짜 (엔진 3개를 colspan으로 묶음)
        header_dates = "".join(
            f'<th colspan="{len(ENGINES)}" style="text-align:center;padding:8px 6px;border-bottom:1px solid #e2e8f0;border-left:2px solid #e2e8f0">{d}</th>'
            for d in dates
        )
        # 헤더 행 2: 엔진명
        header_engines = ""
        for d in dates:
            for eng in ENGINES:
                header_engines += f'<th style="text-align:center;padding:6px 8px;font-size:11px;color:{ENGINE_COLORS[eng]};border-bottom:2px solid #e2e8f0;font-weight:700">{eng}</th>'

        # 데이터 행 1: 날짜별·엔진별 멘션률 %
        mention_row = ""
        citation_row = ""
        for d in dates:
            for eng in ENGINES:
                e = by_date.get(d, {}).get(eng)
                if e and e.get("total", 0) > 0:
                    m_rate = e.get("mention_rate", e["rate"])
                    c_rate = e.get("citation_rate", 0)
                    mc = "#059669" if m_rate >= 30 else "#dc2626"
                    cc = "#059669" if c_rate >= 30 else "#dc2626"
                    mention_row += f'<td style="text-align:center;padding:6px 8px;font-weight:800;font-size:13px;color:{mc};background:#f8fafc">{m_rate:.0f}%</td>'
                    citation_row += f'<td style="text-align:center;padding:6px 8px;font-weight:800;font-size:13px;color:{cc};background:#fdfdfd">{c_rate:.0f}%</td>'
                else:
                    label = "오류" if e else "–"   # 실행은 했지만 전부 API 에러 → '오류', 실행 기록 없음 → '–'
                    mention_row += f'<td style="text-align:center;padding:6px 8px;color:#94a3b8;background:#f8fafc;font-size:11px">{label}</td>'
                    citation_row += f'<td style="text-align:center;padding:6px 8px;color:#94a3b8;background:#fdfdfd;font-size:11px">{label}</td>'

        # 프롬프트별 O/X 행 — 링크 인용(진한 초록) vs 텍스트만 언급(연한 주황) vs 미언급(빨강) 구분
        prompt_rows = ""
        for p in PROMPTS:
            cells = ""
            for d in dates:
                for eng in ENGINES:
                    e = by_date.get(d, {}).get(eng)
                    r = e.get("detail", {}).get(p["id"]) if e else None
                    if r is None:
                        cells += '<td style="text-align:center;padding:6px 8px;color:#d1d5db">–</td>'
                    elif is_error_result(r):
                        cells += '<td title="오류·잘림 (집계 제외)" style="text-align:center;padding:6px 8px;font-weight:700;color:#94a3b8">!</td>'
                    else:
                        m = r.get("mentioned", False)
                        ctype = r.get("citationType", "")
                        is_linked = ctype in LINK_CITATION_TYPES
                        if is_linked:
                            color, label = "#059669", "O"      # 링크 인용 - 진한 초록
                        elif m:
                            color, label = "#d97706", "△"      # 텍스트만 언급 - 주황 세모
                        else:
                            color, label = "#dc2626", "X"       # 미언급 - 빨강
                        rank_val = r.get("rank")
                        rank_suffix = f" ({rank_val}위)" if rank_val else ""
                        title = f'{ctype}{rank_suffix}' if m else "미언급"
                        cells += f'<td title="{title}" style="text-align:center;padding:6px 8px;font-weight:700;color:{color}">{label}</td>'
            ac = AREA_COLORS.get(p["area"], "#64748b")
            prompt_rows += f"""
            <tr>
              <td style="padding:8px 12px;font-size:12px;font-weight:600;white-space:nowrap;position:sticky;left:0;background:#fff;border-right:2px solid #e2e8f0">
                <span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:{ac};margin-right:6px"></span>{p['short']}
              </td>{cells}
            </tr>"""

        table_html = f"""
        <table style="border-collapse:collapse;font-size:12px;min-width:100%">
          <thead>
            <tr><th style="position:sticky;left:0;background:#f8fafc;border-right:2px solid #e2e8f0"></th>{header_dates}</tr>
            <tr><th style="text-align:left;padding:8px 12px;position:sticky;left:0;background:#f8fafc;border-right:2px solid #e2e8f0;border-bottom:2px solid #e2e8f0">프롬프트</th>{header_engines}</tr>
          </thead>
          <tbody>
            <tr>
              <td style="padding:8px 12px;font-weight:700;font-size:12px;position:sticky;left:0;background:#fff;border-right:2px solid #e2e8f0">멘션률<br><span style="font-weight:400;font-size:10px;color:#94a3b8">(이름 언급)</span></td>
              {mention_row}
            </tr>
            <tr>
              <td style="padding:8px 12px;font-weight:700;font-size:12px;position:sticky;left:0;background:#fff;border-right:2px solid #e2e8f0;border-bottom:2px solid #e2e8f0">인용률<br><span style="font-weight:400;font-size:10px;color:#94a3b8">(링크 포함)</span></td>
              {citation_row}
            </tr>
            {prompt_rows}
          </tbody>
        </table>
        <div style="margin-top:10px;font-size:11px;color:#64748b">
          <span style="color:#059669;font-weight:700">O</span> = 링크까지 인용됨 &nbsp;·&nbsp;
          <span style="color:#d97706;font-weight:700">△</span> = 이름만 언급(링크 없음) &nbsp;·&nbsp;
          <span style="color:#dc2626;font-weight:700">X</span> = 미언급 &nbsp;·&nbsp;
          <span style="color:#94a3b8;font-weight:700">!</span> = 오류·잘림(집계 제외)
        </div>"""

    # ── 변화 추이 차트 데이터 (전체 히스토리 기준, 오름차순) ──
    all_dates_sorted = sorted(by_date.keys())
    trend_all = []
    trend_by_prompt = {p["id"]: [] for p in PROMPTS}
    for d in all_dates_sorted:
        engines_here = by_date[d]
        m_vals = [e.get("mention_rate", e["rate"]) for e in engines_here.values() if e.get("total", 0) > 0]
        trend_all.append(round(sum(m_vals) / len(m_vals), 1) if m_vals else None)
        for p in PROMPTS:
            hits = []
            for e in engines_here.values():
                r = e.get("detail", {}).get(p["id"])
                if r is not None and not is_error_result(r):
                    hits.append(1 if r.get("mentioned") else 0)
            trend_by_prompt[p["id"]].append(round(sum(hits) / len(hits) * 100, 1) if hits else None)

    trend_datasets = {"__all__": trend_all}
    trend_datasets.update(trend_by_prompt)
    trend_labels_json = json.dumps(all_dates_sorted, ensure_ascii=False)
    trend_datasets_json = json.dumps(trend_datasets, ensure_ascii=False)

    prompt_buttons_html = '<button class="filter-btn active" data-key="__all__">전체</button>'
    for p in PROMPTS:
        prompt_buttons_html += f'<button class="filter-btn" data-key="{p["id"]}">{p["short"]}</button>'

    trend_section = f"""
  <h2>변화 추이 (멘션률 기준)</h2>
  <div class="subtitle">아래 버튼을 선택하면 해당 항목의 추이만 그래프에 표시됩니다</div>
  <div class="filter-tabs" id="trend-filter">{prompt_buttons_html}</div>
  <div style="border:1px solid #e2e8f0;border-radius:12px;padding:16px">
    <canvas id="trendChart" height="90"></canvas>
  </div>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.0/chart.umd.min.js"></script>
  <script>
    var trendLabels = {trend_labels_json};
    var trendDatasets = {trend_datasets_json};
    var trendCtx = document.getElementById('trendChart').getContext('2d');
    var trendChart = new Chart(trendCtx, {{
      type: 'line',
      data: {{
        labels: trendLabels,
        datasets: [{{
          label: '전체',
          data: trendDatasets['__all__'],
          borderColor: '#1e293b',
          backgroundColor: 'rgba(30,41,59,0.08)',
          tension: 0.3,
          spanGaps: true,
          fill: true,
        }}]
      }},
      options: {{
        responsive: true,
        scales: {{ y: {{ min: 0, max: 100, ticks: {{ callback: function(v) {{ return v + '%'; }} }} }} }},
        plugins: {{ legend: {{ display: false }} }}
      }}
    }});
    document.querySelectorAll('#trend-filter .filter-btn').forEach(function(btn) {{
      btn.addEventListener('click', function() {{
        document.querySelectorAll('#trend-filter .filter-btn').forEach(function(b) {{ b.classList.remove('active'); }});
        btn.classList.add('active');
        var key = btn.getAttribute('data-key');
        trendChart.data.datasets[0].data = trendDatasets[key];
        trendChart.data.datasets[0].label = btn.textContent;
        trendChart.update();
      }});
    }});
  </script>"""

    trend_filter_css = """
  .filter-tabs { display: flex; gap: 6px; margin-bottom: 10px; flex-wrap: wrap; }
  .filter-btn { padding: 6px 14px; border-radius: 20px; border: 1px solid #e2e8f0; background: #fff; color: #64748b; font-size: 12px; font-weight: 600; cursor: pointer; }
  .filter-btn.active { background: #1e293b; color: #fff; border-color: #1e293b; }"""

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>프롬프트별 전체 추이표 - {PROJECT_LABEL} AEO</title>
<link rel="icon" type="image/svg+xml" href="favicon.svg">
<link rel="alternate icon" href="favicon.ico">
<link rel="apple-touch-icon" href="apple-touch-icon.png">
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; background: #f1f5f9; padding: 20px; }}
  .container {{ max-width: 1100px; margin: 0 auto; background: #fff; border-radius: 16px; padding: 32px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  h1 {{ font-size: 20px; font-weight: 800; color: #1e293b; margin-bottom: 4px; }}
  h2 {{ font-size: 16px; font-weight: 700; color: #1e293b; margin: 28px 0 8px; }}
  .subtitle {{ font-size: 13px; color: #94a3b8; margin-bottom: 16px; }}
  .back-link {{ display: inline-block; margin-bottom: 16px; font-size: 13px; color: #2563eb; text-decoration: none; }}
  .table-wrap {{ overflow-x: auto; border: 1px solid #e2e8f0; border-radius: 12px; }}
  td, th {{ border-bottom: 1px solid #f1f5f9; }}
  tr:hover td {{ background: #fafbfc !important; }}{trend_filter_css}
</style>
</head>
<body>
<div class="container">
  <a class="back-link" href="index.html">← 대시보드로 돌아가기</a>
  <h1>프롬프트별 전체 추이표</h1>
  <div class="subtitle">최근 {len(dates) if dates else 0}회 실행 기준 | O=링크 인용 · △=이름만 언급 · X=미언급 | 셀에 마우스를 올리면 상세 정보가 보입니다</div>
  <div class="table-wrap">{table_html}</div>
  {trend_section}
  <div style="margin-top:20px;padding:12px;background:#fffbeb;border-radius:8px;border:1px solid #fde68a">
    <p style="font-size:11px;color:#92400e;line-height:1.5">⚠ 날짜별 상세(경쟁사, 인용 유형 등)는 대시보드의 실행 기록에서 날짜를 클릭하면 볼 수 있습니다.</p>
  </div>
</div>
</body>
</html>"""


ENGINE_NAMES = tuple(ALL_ENGINES)


def parse_engine_filter(argv: list):
    """`--engine=Gemini` 또는 `--engine=Claude,ChatGPT` → 선택한 엔진 목록. 지정이 없으면 None(전부). 모르는 이름이면 종료."""
    picked = [a.split("=", 1)[1] for a in argv if a.startswith("--engine=")]
    if not picked:
        return None
    names = [n.strip() for n in picked[0].split(",") if n.strip()]
    lookup = {n.lower(): n for n in ENGINE_NAMES}
    unknown = [n for n in names if n.lower() not in lookup]
    if unknown or not names:
        print(f"❌ 알 수 없는 엔진: {unknown or picked[0]} (가능: {list(ENGINE_NAMES)})")
        sys.exit(2)
    return [lookup[n.lower()] for n in names]


def run_project(key: str, rebuild_only: bool, date: str, only_engines=None) -> dict:
    """프로젝트 하나를 처음부터 끝까지 처리한다 (API 호출 → history 저장 → 무결성 검사 → 페이지 생성).
    sys.exit하지 않고 경고/문제 목록을 돌려주며, 종료 코드·Slack 요약은 main()이 프로젝트 전체를 모아서 정한다."""
    load_project(key)
    print(f"\n{'='*50}\n  {PROJECT_LABEL} AEO 인용률 체커\n  {date}\n{'='*50}\n")

    output_dir = Path(OUTPUT_DIR)
    output_dir.mkdir(exist_ok=True)
    history_path = output_dir / "history.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
    warnings, problems = [], []   # 데이터 결측 알림용 — 실행 끝에 GitHub Actions 경고/실패로 표시

    if rebuild_only:
        print("🔧 재빌드 전용 모드 — API를 호출하지 않고 기존 history.json으로만 페이지를 다시 생성합니다. (비용 0원)\n")
        if not history:
            print("⚠ history.json에 데이터가 없습니다. 먼저 한 번은 정상 실행이 필요합니다.")
    else:
        engines_to_run = []
        for key, engine_name in [("anthropic", "Claude"), ("openai", "ChatGPT"), ("gemini", "Gemini"), ("perplexity", "Perplexity")]:
            if engine_name not in ENGINES:
                continue   # 이 프로젝트가 측정하지 않는 엔진 (예: 트라이그라운드는 Perplexity 제외)
            if only_engines and engine_name not in only_engines:
                continue   # --engine 으로 고르지 않은 엔진은 호출도, 키 경고도 없이 건너뜀 (기존 기록은 그대로 유지)
            val = API_KEYS.get(key, "")
            if val:
                engines_to_run.append(engine_name)
            else:
                print(f"⚠ {engine_name} API 키가 없어 건너뜁니다.")

        if not engines_to_run:
            msg = "실행할 엔진이 없음 — API 키가 하나도 설정되지 않음"
            print(f"\n❌ {msg}")
            problems.append(msg)

        for engine in engines_to_run:
            print(f"\n▶ {engine} 체크 시작...")
            results = run_engine(engine)
            billing = [r for r in results.values() if r.get("billing")]
            if billing:
                msg = f"💳 {engine} 결제 잔액 부족 — 충전 필요 ({BILLING_LINKS.get(engine, '')}) · 원문: {billing[0]['raw'][:120]}"
                print(f"  ❌ {msg}")
                problems.append(msg)
            s = calc_stats(results)
            if engine == "Perplexity" and REFINED and s["total"] > 0 and not any(SOURCES_MARKER in str(r.get("raw", "")) for _, r in iter_samples(results)):
                msg = "Perplexity: 웹검색 근거가 한 건도 없음 — 검색 도구가 동작하지 않아 모델 기억으로만 답했을 수 있음 (max_steps·tools 설정 확인)"
                print(f"  ⚠ {msg}")
                warnings.append(msg)
            print(f"  → 멘션률: {s['mention_rate']:.1f}% ({s['mentioned']}/{s['total']}) | 인용률: {s['citation_rate']:.1f}% ({s['cited']}/{s['total']})")
            if s["total"] == 0 and billing:
                pass   # 잔액 부족 메시지를 위에서 이미 남겼으므로 중복 알림하지 않음
            elif s["total"] == 0:
                msg = f"{engine}: 유효 응답이 {s['valid_samples']}/{s['samples']}개뿐이라 이번 실행이 통계에서 제외됨 (API 키/모델명/결제·한도 확인 필요)"
                print(f"  ⚠ {msg}")
                problems.append(msg)
            elif s["errors"]:
                msg = f"{engine}: 오류·잘림 {s['errors']}건 제외, {s['total']}/{s['samples']}개로 집계됨"
                print(f"  ⚠ {msg}")
                warnings.append(msg)

            entry = {
                "date": date,
                "engine": engine,
                # 이번 측정에 쓴 조건 — 나중에 조건이 바뀌면 비교할 수 있도록 함께 저장 (반복 측정 횟수도 조건이다)
                "settings": {**CALL_SETTINGS[engine], **({"repeats": REPEATS} if REPEATS > 1 else {})},
                **stats_fields(s),
                **({"repeats": REPEATS} if REPEATS > 1 else {}),
                "detail": results,
            }
            prev = next((e for e in reversed(history) if e["engine"] == engine and e.get("settings") and e["date"] < date), None)
            if prev and prev["settings"] != entry["settings"]:
                chg = "; ".join(settings_changes(prev["settings"], entry["settings"]))
                msg = f"{engine}: 측정 조건이 직전 실행과 달라짐 ({chg}) — 이전 데이터와 추세를 비교할 때 주의"
                print(f"  ⚙ {msg}")
                warnings.append(msg)
            status = add_entry(history, entry)
            if status == "replaced":
                print(f"  ℹ 오늘자 {engine} 기록이 이미 있어 이번 결과로 교체했습니다.")
            elif status == "kept_old":
                print(f"  ℹ 오늘자 {engine} 기록이 이번 결과보다 유효 응답이 많아 기존 기록을 유지했습니다.")

        # 저장 (재빌드 전용 모드에서는 새 데이터가 없으니 저장 생략)
        history_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n✅ 히스토리 저장: {history_path}")

    # 저장된 데이터 자체의 무결성 자동 검사 (집계 불일치·중복·누락 등) — 문제가 있으면 Actions 경고로 표시
    for issue in validate_history(history):
        print(f"  ⚠ 데이터 검증: {issue}")
        warnings.append(f"데이터 검증: {issue}")

    # ── 아래는 rebuild_only 여부와 무관하게 항상 실행 (페이지 재생성) ──
    dashboard_path = output_dir / "index.html"
    dashboard_path.write_text(generate_dashboard(history), encoding="utf-8")
    print(f"✅ 통합 대시보드 저장: {dashboard_path}")

    # 날짜별 상세 서브페이지 생성 (모든 날짜 재생성 - 데이터 누락 방지)
    reports_dir = output_dir / "reports"
    reports_dir.mkdir(exist_ok=True)
    by_date = {}
    for entry in history:
        by_date.setdefault(entry["date"], []).append(entry)
    for d, entries_for_date in by_date.items():
        report_path = reports_dir / f"{d}.html"
        report_path.write_text(generate_report_page(d, entries_for_date), encoding="utf-8")
    print(f"✅ 날짜별 상세 리포트 {len(by_date)}개 저장: {reports_dir}/")

    matrix_path = output_dir / "matrix.html"
    matrix_path.write_text(generate_matrix_page(history), encoding="utf-8")
    print(f"✅ 프롬프트별 전체 추이표 저장: {matrix_path}")

    print(f"\n{'='*50}\n  완료! {OUTPUT_DIR}/index.html 을 브라우저로 여세요.\n{'='*50}\n")
    return {"warnings": warnings, "problems": problems}


def done_this_week(histories: list, today: str) -> bool:
    """모든 프로젝트에 이번 주(일요일~토요일, KST) 세 엔진의 유효 결과가 있으면 True. 자동 실행의 중복 비용 방지용."""
    day = datetime.strptime(today, "%Y-%m-%d")
    sunday = (day - timedelta(days=(day.weekday() + 1) % 7)).strftime("%Y-%m-%d")  # weekday(): 월=0 … 일=6
    engines = {"Claude", "ChatGPT", "Gemini"}
    return bool(histories) and all(
        engines <= {e["engine"] for e in h if e["date"] >= sunday and e.get("total", 0) > 0}
        for h in histories
    )


# ── 브랜드 직접 질문 진단 (정기 측정과 별개, 기록에 섞이지 않음) ──
# 정기 질문은 브랜드를 안 묻는 일반 질문이라 0이 계속될 때 '아예 모르는 것'인지 '일반 질문에서만 안 뜨는 것'인지 구분이 안 된다.
# 브랜드를 직접 물어 엔진이 서비스를 아는지, 공식 주소를 맞게 말하는지 한 번 확인하는 용도.
BRAND_PROBES = {
    "spaceup": [
        "스페이스업은 어떤 서비스야?",
        "스페이스업 공간대여 예약 관리 서비스 공식 홈페이지 주소가 뭐야?",
        "스페이스업이랑 공간히어로 차이가 뭐야?",
        "공간비서는 지금 어떤 서비스로 바뀌었어?",
    ],
    "tryground": [
        "트라이그라운드는 어떤 회사야?",
        "트라이그라운드 공유오피스 공식 홈페이지 주소가 뭐야?",
    ],
}
PROBE_SYSTEM_PROMPT = "웹검색을 사용해 정확한 최신 정보로 답해주세요. 근거가 된 웹사이트 주소(URL)를 함께 알려주세요. 확실하지 않거나 모르는 서비스면 모른다고 솔직히 답해주세요."


def analyze_probe_answer(text: str) -> dict:
    """브랜드 직접 질문 답변 분석: 브랜드를 아는 듯한지, 우리 도메인이 나왔는지, 비슷하지만 틀린 주소가 나왔는지."""
    body, sources = split_sources(text)
    full = text.lower()
    own = [s for s, _ in LINK_RULES if s in full]
    token = re.sub(r"[^a-z]", "", (LINK_RULES[0][0].split(".")[0] if LINK_RULES else "")) or "zzzz"
    urls = URL_RE.findall(body)
    wrong = sorted({u for u in urls if token in re.sub(r"[^a-z]", "", u.lower()) and not any(s in u.lower() for s, _ in LINK_RULES)})
    return {
        "brand_mentioned": has_brand(body),
        "own_domain_found": bool(own),
        "wrong_domain_urls": wrong,
        "says_unknown": any(k in body for k in ("찾을 수 없", "알 수 없", "확인되지 않", "정보가 없", "알려진 바", "모르")),
    }


def run_brand_probe(key: str) -> dict:
    load_project(key)
    global SYSTEM_PROMPT
    original = SYSTEM_PROMPT
    SYSTEM_PROMPT = PROBE_SYSTEM_PROMPT
    results = []
    try:
        for engine, api_key in [("Claude", "anthropic"), ("ChatGPT", "openai"), ("Gemini", "gemini"), ("Perplexity", "perplexity")]:
            if engine not in ENGINES:
                continue
            if not API_KEYS.get(api_key):
                print(f"⚠ {engine} API 키가 없어 건너뜁니다.")
                continue
            for q in BRAND_PROBES[key]:
                try:
                    text = call_with_retry(engine, q)
                    row = {"engine": engine, "question": q, "raw": text, **analyze_probe_answer(text)}
                except Exception as e:
                    row = {"engine": engine, "question": q, "error": str(e)[:300]}
                results.append(row)
                print(f"[{engine}] {q} → " + (row.get("error") and "오류" or f"브랜드 {row['brand_mentioned']} · 우리 도메인 {row['own_domain_found']} · 틀린 주소 {row['wrong_domain_urls']}"), flush=True)
    finally:
        SYSTEM_PROMPT = original
    out = Path("diagnostics")
    out.mkdir(exist_ok=True)
    path = out / f"brand_probe_{key}_{today_kst()}.json"
    path.write_text(json.dumps({"project": key, "date": today_kst(), "settings": CALL_SETTINGS, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ 진단 결과 저장: {path}")
    return {"path": str(path), "results": results}


def active_projects() -> list:
    """정기 실행 대상 — `enabled`가 False인 프로젝트는 빼고 순서대로 (기본 True)."""
    return [k for k, cfg in PROJECTS.items() if cfg.get("enabled", True)]


def main():
    """기본: 켜진(enabled) 프로젝트를 순서대로 실행. `--project=spaceup` 또는 `--project=tryground,spaceup`으로 골라서 실행할 수 있다."""
    rebuild_only = "--rebuild-only" in sys.argv
    picked = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--project=")]
    keys = [k.strip() for k in picked[0].split(",") if k.strip()] if picked else active_projects()
    unknown = [k for k in keys if k not in PROJECTS]
    if unknown:
        print(f"❌ 알 수 없는 프로젝트: {unknown} (가능: {list(PROJECTS)})")
        sys.exit(2)

    only_engines = parse_engine_filter(sys.argv)
    if only_engines:
        print(f"🎯 선택한 엔진만 실행: {', '.join(only_engines)}")
    date = today_kst()
    started_as = PROJECT_KEY
    try:
        results = {k: run_project(k, rebuild_only, date, only_engines) for k in keys}
    finally:
        load_project(started_as)   # run_project가 바꾼 활성 프로젝트를 원래대로 — 호출한 쪽(테스트 등)에 상태가 새지 않게

    # 이번 실행 요약 저장 (Slack 알림용). 결과 폴더 밖(저장소 루트)에 둬서 커밋 대상에 안 걸리는 실행 시점 임시 파일.
    Path("last_run_status.json").write_text(json.dumps({
        "date": date,
        "mode": "rebuild-only" if rebuild_only else "check",
        "projects": {
            k: {"label": PROJECTS[k]["label"], "output_dir": PROJECTS[k]["output_dir"], **r}
            for k, r in results.items()
        },
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # GitHub Actions 주석 문법 — 결측이 있어도 초록불로 조용히 지나가지 않게 한다 (로컬에선 그냥 텍스트로 출력됨)
    for k, r in results.items():
        label = PROJECTS[k]["label"]
        for w in r["warnings"]:
            print(f"::warning title=AEO 데이터 일부 결측::[{label}] {w}")
        for pb in r["problems"]:
            print(f"::error title=AEO 실행 통계 제외::[{label}] {pb}")
    if any(r["problems"] for r in results.values()):
        sys.exit(1)   # 결과 저장·페이지 생성은 끝난 뒤이므로 데이터는 남고, Actions 실행만 실패로 표시됨


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Slack 알림 (GitHub Actions 실행 뒤 결과 전송용)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

DEFAULT_FLIP_RATE = 0.15   # 데이터가 부족할 때 쓰는 '같은 질문의 멘션 여부가 전주와 달라지는 비율' (2026-12 실측: 13~17%)


def flip_rate(history: list) -> float:
    """같은 엔진·같은 질문이 연속 두 실행 사이에 멘션 여부가 바뀐 비율. 아무 변화가 없어도 생기는 '측정 노이즈'의 크기.
    질문당 1회 측정한 기록만 쓴다 (반복 측정은 다수결 대표값이라 흔들림이 작게 보여 기준이 왜곡된다)."""
    flips = pairs = 0
    for eng in sorted({e["engine"] for e in history}):
        runs = sorted((e for e in history if e["engine"] == eng and e.get("total", 0) > 0 and e.get("repeats", 1) == 1), key=lambda e: e["date"])
        for a, b in zip(runs, runs[1:]):
            for pid, r in a.get("detail", {}).items():
                o = b.get("detail", {}).get(pid)
                if o and not is_error_result(r) and not is_error_result(o):
                    pairs += 1
                    flips += r["mentioned"] != o["mentioned"]
    return flips / pairs if pairs >= 30 else DEFAULT_FLIP_RATE


def noise_threshold(n: float, rate: float, floor: int = 2, exact: bool = False):
    """질문 n개에서 우연만으로 생기는 '멘션 질문 수 순변화'의 95% 상한. 이보다 크게 바뀌어야 진짜 변화로 본다.
    기본은 올림한 정수(최소 floor개). 반복 측정은 소수 단위로 변하므로 exact=True로 올림 없이 쓴다."""
    v = 1.96 * math.sqrt(n * rate)
    return max(floor, v) if exact else max(floor, math.ceil(v))


def change_verdict(history: list, engine: str, date: str):
    """직전 유효 실행 대비 멘션률 변화가 노이즈 범위를 넘었는지. 비교할 데이터가 없으면 None."""
    cur = next((e for e in history if e["engine"] == engine and e["date"] == date and e.get("total", 0) > 0), None)
    prev = max((e for e in history if e["engine"] == engine and e["date"] < date and e.get("total", 0) > 0),
               key=lambda e: e["date"], default=None)
    if not cur or not prev:
        return None
    delta = cur["mention_rate"] - prev["mention_rate"]
    r_cur, r_prev = cur.get("repeats", 1), prev.get("repeats", 1)
    n_q = cur["total"] / r_cur   # 질문 수 (반복 측정이면 응답 수 ÷ 반복 횟수)
    # 질문 하나의 흔들림은 반복 횟수에 반비례해 줄어든다. 두 실행(이전·이번)의 평균 효과를 반영.
    rate = flip_rate(history) * (1 / r_prev + 1 / r_cur) / 2
    repeated = max(r_cur, r_prev) > 1
    limit_q = noise_threshold(n_q, rate, floor=1 if repeated else 2, exact=repeated)
    significant = abs(delta) / 100 * n_q >= limit_q - 1e-9
    arrow = "상승" if delta > 0 else "하락"
    label = f"전주 대비 {delta:+.0f}%p · " + (f"유의미한 {arrow}" if significant else "노이즈 범위 (변화 없음으로 봄)")
    return {"delta": delta, "significant": significant, "limit_q": limit_q, "label": label}


def _norm_competitor(name: str) -> str:
    return re.sub(r"\s+", "", re.sub(r"[\(（].*?[\)）]", "", name)).lower()


def competitor_share(entries: list, top: int = 5, exclude=None, merge=None) -> list:
    """주어진 실행들(엔진별 기록)의 모든 유효 답변에서 경쟁 서비스가 몇 개 답변에 등장했는지. [(이름, 답변수, 전체 유효 답변수), ...]
    exclude: 이 이름으로 시작하는 것(채널 등 경쟁이 아닌 것)은 집계에서 뺀다.
    merge: 이 이름으로 시작하는 표기는 모두 이 이름 하나로 합친다 (오토퍼스 공유플랫폼 → 오토퍼스).
    지정이 없으면 현재 프로젝트의 competitor_exclude / competitor_merge. 반복 측정한 질문은 응답마다 한 번씩 센다."""
    skip = [k for k in (_norm_competitor(x) for x in (COMPETITOR_EXCLUDE if exclude is None else exclude)) if k]
    rules = COMPETITOR_MERGE if merge is None else merge
    if not isinstance(rules, dict):   # 리스트면 별칭 없이 대표 이름만
        rules = {name: [] for name in rules}
    merged = {}   # 정규화한 접두 → 화면에 보일 대표 이름
    for shown, aliases in rules.items():
        for name in [shown, *aliases]:
            if _norm_competitor(name):
                merged[_norm_competitor(name)] = shown

    def canon(name):
        n = _norm_competitor(name)
        if not n or any(n.startswith(s) for s in skip):
            return None, None
        for m, shown in merged.items():
            if n.startswith(m):
                return _norm_competitor(shown), shown
        return n, name.strip()

    counts, names, total = {}, {}, 0
    for e in entries:
        for _, r in iter_samples(e.get("detail", {})):
            if is_error_result(r):
                continue
            total += 1
            found = {}
            for c in r.get("competitors", []):
                key, shown = canon(c)
                if key:
                    found.setdefault(key, shown)
            for key, shown in found.items():
                counts[key] = counts.get(key, 0) + 1
                names.setdefault(key, shown)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    return [(names[k], n, total) for k, n in ranked]


def build_slack_payload(date: str, mode: str, projects: list) -> dict:
    """실행 요약을 Slack Block Kit 메시지로 변환한다. projects는 [{"label", "output_dir", "history", "warnings", "problems"}, ...].
    Webhook 전송은 워크플로의 curl이 담당하고, 이 함수는 payload dict만 만든다(파일·네트워크 I/O 없음 → 테스트 용이)."""
    title = ("🔧 AEO 페이지 재빌드" if mode == "rebuild-only" else "📊 AEO 체크") + f" - {date}"
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": title, "emoji": True}}]
    any_problem = any_warning = False

    for i, proj in enumerate(projects):
        if i:
            blocks.append({"type": "divider"})
        todays = {e["engine"]: e for e in proj.get("history", []) if e["date"] == date}
        fields = []
        for eng in proj.get("engines") or ENGINES:
            e = todays.get(eng)
            if e is None:
                fields.append({"type": "mrkdwn", "text": f"*{eng}*\n(이번 실행에 없음)"})
            elif e.get("total", 0) == 0:
                fields.append({"type": "mrkdwn", "text": f"*{eng}*\n:warning: 전부 오류·잘림으로 제외됨"})
            else:
                err_note = f" · 오류 {e['errors']}건 제외" if e.get("errors") else ""
                verdict = change_verdict(proj.get("history", []), eng, date) if proj.get("refined") else None
                verdict_note = f"\n_{verdict['label']}_" if verdict else ""
                fields.append({
                    "type": "mrkdwn",
                    "text": f"*{eng}*\n멘션 {e['mention_rate']:.0f}% · 인용 {e['citation_rate']:.0f}% ({e['mentioned']}/{e['total']}){err_note}{verdict_note}",
                })
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*{proj['label']}*"}})
        blocks.append({"type": "section", "fields": fields})
        comp = competitor_share([e for e in todays.values() if e.get("total", 0) > 0], top=3, exclude=proj.get("competitor_exclude", []), merge=proj.get("competitor_merge", [])) if proj.get("refined") else []
        if comp:
            line = " · ".join(f"{n} {c}건" for n, c, _ in comp)
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"경쟁 노출 TOP3 (유효 답변 {comp[0][2]}개 중): {line}"}]})
        if proj.get("problems"):
            any_problem = True
            text = "\n".join(f"• {p}" for p in proj["problems"])
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f":red_circle: *문제*\n{text}"}})
        if proj.get("warnings"):
            any_warning = True
            text = "\n".join(f"• {w}" for w in proj["warnings"])
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f":warning: *주의*\n{text}"}})

    # GitHub Actions 환경변수가 있으면 프로젝트별 대시보드·실행 로그 링크를 붙인다 (로컬 실행 시엔 조용히 생략)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    links = []
    if repo:
        # htmlpreview.github.io: GitHub Pages 설정 없이도 저장소의 raw HTML을 렌더링해서 보여주는 무료 서비스
        for proj in projects:
            dash_url = f"https://htmlpreview.github.io/?{server}/{repo}/blob/main/{proj.get('output_dir', 'aeo_results')}/index.html"
            links.append(f"<{dash_url}|{proj['label']} 대시보드>")
    if repo and run_id:
        links.append(f"<{server}/{repo}/actions/runs/{run_id}|실행 로그>")
    if links:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": " · ".join(links)}]})

    fallback = title + (" - 문제 있음" if any_problem else " - 주의 필요" if any_warning else " - 정상")
    return {"text": fallback, "blocks": blocks}


def print_slack_payload() -> None:
    """`python aeo_checker.py --slack-payload` — API를 호출하지 않고, 직전 main() 실행이 남긴
    last_run_status.json + 각 프로젝트의 history.json으로 Slack 메시지 JSON을 stdout에 출력한다."""
    status_path = Path("last_run_status.json")
    if status_path.exists():
        status = json.loads(status_path.read_text(encoding="utf-8"))
    else:
        status = {"date": today_kst(), "mode": "check", "projects": {
            "_": {"label": "AEO 체커", "output_dir": "aeo_results", "warnings": [],
                  "problems": ["last_run_status.json이 없음 — main()이 먼저 실행되어야 함"]},
        }}
    projects = []
    for key, p in status.get("projects", {}).items():
        out = p.get("output_dir") or PROJECTS.get(key, {}).get("output_dir", "aeo_results")
        hp = Path(out) / "history.json"
        projects.append({
            "label": p.get("label", key),
            "refined": PROJECTS.get(key, {}).get("refined", False),
            "engines": PROJECTS.get(key, {}).get("engines", DEFAULT_ENGINES),
            "competitor_exclude": PROJECTS.get(key, {}).get("competitor_exclude", []),
            "competitor_merge": PROJECTS.get(key, {}).get("competitor_merge", {}),
            "output_dir": out,
            "history": json.loads(hp.read_text(encoding="utf-8")) if hp.exists() else [],
            "warnings": p.get("warnings", []),
            "problems": p.get("problems", []),
        })
    print(json.dumps(build_slack_payload(status.get("date", "-"), status.get("mode", "check"), projects), ensure_ascii=False))


if __name__ == "__main__":
    probe = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--brand-probe=")]
    if probe:
        if probe[0] not in BRAND_PROBES:
            print(f"❌ 알 수 없는 프로젝트: {probe[0]} (가능: {list(BRAND_PROBES)})")
            sys.exit(2)
        run_brand_probe(probe[0])
        sys.exit(0)
    if "--done-this-week" in sys.argv:   # 종료 코드 0 = 이미 있음, 1 = 실행 필요
        paths = [Path(PROJECTS[k]["output_dir"]) / "history.json" for k in active_projects()]
        done = done_this_week([json.loads(h.read_text(encoding="utf-8")) if h.exists() else [] for h in paths], today_kst())
        print("이번 주 결과가 이미 있어 건너뜁니다." if done else "이번 주 결과가 없어 실행합니다.")
        sys.exit(0 if done else 1)
    if "--slack-payload" in sys.argv:
        print_slack_payload()
    else:
        main()
