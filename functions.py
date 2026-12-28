from google.genai import types
from knowledge_base import search
# 실제 함수들 (가짜 데이터)
def get_next_trip():
    return "부산, 1월 12일"

LIMITS = {"부산": 150_000, "서울": 200_000}
EXPENSES = []

def get_travel_limit(city):
    limit = LIMITS.get(city)
    return f"{limit:,}원" if limit else "정보 없음"

def submit_expense(city, amount):
    limit = LIMITS.get(city)
    if limit is None:
        raise ValueError(f"{city}의 한도 정보가 없습니다")
    if not 0 < amount <= limit:
        raise ValueError(f"{city} 한도는 {limit:,}원인데 {amount:,}원을 신청했습니다")
    EXPENSES.append({"city": city, "amount": amount})
    return f"신청 완료 (번호 {len(EXPENSES)})"


def search_policy(query):
    hits = search(query)
    if not hits:
        return "관련 규정을 찾지 못했습니다"
    return [
        {"source": c["source"], "text": c["text"], "score": round(score, 3)}
        for score, c in hits
    ]

# 이름 → 함수
FUNCTIONS = {
    "get_next_trip": get_next_trip,
    "get_travel_limit": get_travel_limit,
    "submit_expense": submit_expense,
    "search_policy": search_policy,
}

# 승인 없이 실행해도 되는 도구 (여기 없으면 무조건 승인)
NEED_APPROVED = {"submit_expense"}

# LLM에게 줄 설명서
SPECS = [
    {
        "name": "get_next_trip",
        "description": "로그인한 직원의 다음 출장 도시와 날짜를 조회한다",
    },
    {
        "name": "get_travel_limit",
        "description": "우리 회사의 도시별 출장 숙박비 한도를 조회한다",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string", "description": "도시 이름, 예: 부산"}},
            "required": ["city"],
        },
    },
    {
        "name": "submit_expense",
        "description": "출장 숙박비를 신청한다",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "도시 이름, 예: 부산"},
                "amount": {"type": "integer", "description": "신청 금액(원), 예: 120000"},
            },
            "required": ["city", "amount"],
        },
    },
    {
        "name": "search_policy",
        "description": "사내 규정 문서를 검색한다. 절차, 예외, 기한, 금지 사항을 물을 때 쓴다",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "찾을 내용, 예: 숙박비 한도 초과 절차"}
            },
            "required": ["query"],
        },
    },
]
