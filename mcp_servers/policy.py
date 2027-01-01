"""사내 규정 검색 MCP 서버

    python -m mcp_servers.policy       # stdio로 실행 (보통은 Connector Hub가 자식 프로세스로 띄움)
"""
from typing import Annotated

from pydantic import Field
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from knowledge_base.search import search

INSTRUCTIONS = """사내 규정(출장비, 휴가, 보안 등) 검색 시스템.
- 규정에 관한 답은 search_policy 결과에 있는 내용으로만 한다.
- 근거는 그 내용을 말한 문장 끝에 결과의 source를 그대로 대괄호로 적는다. 예: 사전에 부서장 승인을 받아야 합니다 [출장비 규정 제6조].
- 검색 결과에 답이 없으면 규정에서 찾지 못했다고 말한다."""

mcp = MCPServer("policy", instructions=INSTRUCTIONS, log_level="WARNING")


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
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
