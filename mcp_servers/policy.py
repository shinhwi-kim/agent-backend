"""사내 규정 검색 MCP 서버

    python -m mcp_servers.policy       # stdio로 실행 (보통은 Connector Hub가 자식 프로세스로 띄움)
"""
from typing import Annotated

from pydantic import Field
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from knowledge_base.search import search

mcp = MCPServer("policy", log_level="WARNING")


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
