"""사내 업무 도구 MCP 서버 (가짜 데이터)

    python -m mcp_servers.company      # stdio로 실행 (보통은 Agent가 자식 프로세스로 띄움)
"""
from typing import Annotated

from pydantic import Field
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from knowledge_base import search

mcp = MCPServer("company", log_level="WARNING")   # stderr 로그가 Agent 화면에 섞이지 않게

# 읽기 전용 표시가 없는 도구는 Agent가 실행 전에 사용자 승인을 받는다
READ_ONLY = ToolAnnotations(read_only_hint=True)

City = Annotated[str, Field(description="도시 이름, 예: 부산")]

LIMITS = {"부산": 150_000, "서울": 200_000}
EXPENSES = []


@mcp.tool(annotations=READ_ONLY)
def get_next_trip() -> str:
    """로그인한 직원의 다음 출장 도시와 날짜를 조회한다"""
    return "부산, 1월 12일"


@mcp.tool(annotations=READ_ONLY)
def get_travel_limit(city: City) -> str:
    """우리 회사의 도시별 출장 숙박비 한도를 조회한다"""
    limit = LIMITS.get(city)
    return f"{limit:,}원" if limit else "정보 없음"


# ToolError로 던진 메시지만 모델에게 전달됨 (그 밖의 예외는 내용을 숨기고 서버에만 기록)
@mcp.tool(annotations=ToolAnnotations(read_only_hint=False))
def submit_expense(
    city: City,
    amount: Annotated[int, Field(description="신청 금액(원), 예: 120000")],
) -> str:
    """출장 숙박비를 신청한다"""
    limit = LIMITS.get(city)
    if limit is None:
        raise ToolError(f"{city}의 한도 정보가 없습니다")
    if not 0 < amount <= limit:
        raise ToolError(f"{city} 한도는 {limit:,}원인데 {amount:,}원을 신청했습니다")
    EXPENSES.append({"city": city, "amount": amount})
    return f"신청 완료 (번호 {len(EXPENSES)})"


@mcp.tool(annotations=READ_ONLY)
def search_policy(
    query: Annotated[str, Field(description="찾을 내용, 예: 숙박비 한도 초과 절차")],
) -> list[dict] | str:
    """사내 규정 문서를 검색한다. 절차, 예외, 기한, 금지 사항을 물을 때 쓴다"""
    hits = search(query)
    if not hits:
        return "관련 규정을 찾지 못했습니다"
    return [
        {"source": c["source"], "text": c["text"], "score": round(score, 3)}
        for score, c in hits
    ]


if __name__ == "__main__":
    mcp.run()
