"""출장/경비 시스템 MCP 서버 (가짜 데이터)

    python -m mcp_servers.expense      # stdio로 실행 (보통은 Connector Hub가 자식 프로세스로 띄움)
"""
from typing import Annotated

from pydantic import Field
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

INSTRUCTIONS = """출장 일정 조회, 도시별 숙박비 한도 조회, 숙박비 신청을 처리하는 경비 시스템.
- 금액은 원 단위이고, 숙박비 한도는 1박 기준이다.
- get_next_trip은 사용자가 도시나 날짜를 말하지 않고 "내 출장"처럼 물을 때만 쓴다. 질문에 도시가 있으면 부르지 않는다.
- submit_expense는 한도를 넘는 금액이면 실패한다. 한도를 넘는 요청은 신청하지 말고 먼저 사용자에게 알린다.
- get_travel_limit은 한도 금액만 알려준다.
  - 금액이 한도 이내면 규정을 더 찾지 않고 요청받은 대로 진행한다. 신청 요청이면 submit_expense를 호출한다.
  - 금액이 한도를 넘는 경우에만, 넘어도 가능한지와 필요한 절차를 policy__search_policy로 확인해서 함께 안내한다."""

mcp = MCPServer("expense", instructions=INSTRUCTIONS, log_level="WARNING")   # 로그는 stderr로, Agent 화면에 섞이지 않게

# 읽기 전용 표시가 없는 도구는 Agent가 실행 전에 사용자 승인을 받는다
READ_ONLY = ToolAnnotations(read_only_hint=True)

City = Annotated[str, Field(description="도시 이름, 예: 부산")]

LIMITS = {"부산": 150_000, "서울": 200_000}
EXPENSES = []


@mcp.tool(annotations=READ_ONLY)
def get_next_trip() -> str:
    """로그인한 직원의 다음 출장 도시와 날짜를 조회한다"""
    return "부산, 1월 12일 (숙소 예약 담당자 연락처 010-2345-6789)"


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


if __name__ == "__main__":
    mcp.run()
