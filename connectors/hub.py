"""Connector Hub: 여러 MCP 서버를 묶어 Agent에게 하나의 도구 모음으로 보여준다.

- 레지스트리(servers.json)에 적힌 서버에 연결하고, 실패한 서버는 건너뛴다
- 도구 이름 앞에 서버 이름을 붙여 충돌을 막는다 (expense__submit_expense)
- 서버들이 알려준 사용 안내(instructions)를 모아 Agent에게 준다
- 호출을 해당 서버로 보내기 전에 승인 정책을 확인한다
- 모든 호출(거절 포함)을 tool_calls 테이블에 남긴다

레지스트리 항목:
    {"name": "expense", "transport": "stdio", "module": "mcp_servers.expense"}
    "approval": "always" 를 넣으면 서버 표시와 상관없이 그 서버의 모든 도구가 승인 필요
"""
import json
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

from google.genai import types

from connectors.mcp_client import McpConnection
from db.tool_calls import record_tool_call

SEP = "__"
REGISTRY = Path(__file__).parent / "servers.json"
MAX_INSTRUCTIONS = 1000     # 서버 하나의 사용 안내 최대 길이 (글자)



def connect(server):
    if server["transport"] == "stdio":
        return McpConnection(server["module"])
    raise ValueError(f"지원하지 않는 transport: {server['transport']}")


class ConnectorHub:
    def __init__(self, registry=REGISTRY):
        self.servers = json.loads(Path(registry).read_text())
        self.connections = {}       # 서버 이름 → McpConnection
        self.tools = {}             # 전체 이름(서버__도구) → (서버 설정, MCP Tool)

    async def __aenter__(self):
        self._stack = AsyncExitStack()
        for server in self.servers:
            try:
                conn = await self._stack.enter_async_context(connect(server))
            except Exception as e:  # 서버 하나가 안 떠도 나머지는 계속 씀
                print(f"[Hub] {server['name']} 서버 연결 실패, 건너뜀: {e!r}", file=sys.stderr)
                continue
            self.connections[server["name"]] = conn
            for tool in conn.tools.values():
                self.tools[f"{server['name']}{SEP}{tool.name}"] = (server, tool)
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    def declarations(self):
        # MCP 도구 설명서 → Gemini 형식 (이름만 서버 이름을 붙인 것으로)
        return [
            types.FunctionDeclaration(
                name=name, description=tool.description, parameters_json_schema=tool.input_schema,
            )
            for name, (_, tool) in self.tools.items()
        ]

    def instructions(self):
        # 연결된 서버들의 사용 안내를 모아 시스템 프롬프트에 붙일 형태로
        # 다른 팀이 만든 서버의 텍스트라 길이를 제한하고, 안내 구역 안에만 둔다
        sections = [
            f"## {name} (도구 이름 앞에 {name}{SEP} 가 붙음)\n{conn.instructions.strip()[:MAX_INSTRUCTIONS]}"
            for name, conn in self.connections.items()
            if conn.instructions
        ]
        if not sections:
            return ""
        return "[연결된 시스템 사용 안내]\n아래는 각 시스템이 제공한 도구 사용법이다.\n\n" + "\n\n".join(sections)

    def needs_approval(self, name):
        if name not in self.tools:              # 없는 도구는 call()에서 에러로 처리
            return False
        server, tool = self.tools[name]
        if server.get("approval") == "always":  # Hub 정책이 서버가 붙인 표시보다 우선
            return True
        # 서버 표시는 힌트일 뿐이라, 읽기 전용이라고 밝힌 도구만 승인 없이 실행
        return not (tool.annotations and tool.annotations.read_only_hint)

    # decision: 승인이 필요한 도구에 대한 사용자 결정 ("approved" / "denied")
    # 승인이 필요한 도구는 "approved"가 아니면 절대 실행하지 않음 (Agent가 실수로 빠뜨려도 여기서 막힘)
    async def call(self, name, args, thread_id=None, decision=None):
        server_name, _, tool_name = name.partition(SEP)
        approval = "not_required"
        started = time.monotonic()

        if name not in self.tools:
            output = {"error": f"없는 도구: {name}"}
        elif self.needs_approval(name) and decision != "approved":
            if decision == "denied":
                approval = "denied"
                # 모델이 거절 결과를 "완료"로 잘못 전한 적이 있어, 실행되지 않았다는 걸 분명히 적음
                output = {"error": f"사용자가 {tool_name} 실행을 거절했습니다. 요청은 처리되지 않았습니다. "
                                   "사용자에게 처리되지 않았다고 알리고, 다시 시도하지 마세요."}
            else:
                approval = "missing"
                output = {"error": "승인받지 않은 호출이라 실행하지 않았습니다."}
        else:
            if self.needs_approval(name):
                approval = "approved"
            try:
                output = await self.connections[server_name].call(tool_name, args)
            except Exception as e:  # 서버가 죽었거나 응답이 없음
                output = {"error": f"{server_name} 서버 호출 실패: {e!r}"}

        duration_ms = int((time.monotonic() - started) * 1000)
        record_tool_call(thread_id, server_name, tool_name, args, approval, output, duration_ms)
        return output
