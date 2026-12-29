"""MCP 서버 하나에 붙어 도구 목록을 받아오고, 호출을 대신 전달한다.

Agent(Gemini 형식)와 MCP 서버(MCP 형식) 사이의 통역을 맡는다.
- MCP input_schema       → Gemini FunctionDeclaration
- Gemini function_call   → MCP tools/call
- MCP CallToolResult     → {"result": ...} / {"error": ...}
"""
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from google.genai import types
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent


class McpTools:
    def __init__(self, module):
        # 서버를 이 프로젝트의 파이썬으로 자식 프로세스로 띄움 (stdio)
        self.params = StdioServerParameters(command=sys.executable, args=["-m", module], cwd=ROOT)
        self.tools = {}

    async def __aenter__(self):
        self._stack = AsyncExitStack()
        read, write = await self._stack.enter_async_context(stdio_client(self.params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        self.tools = {t.name: t for t in (await self.session.list_tools()).tools}
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    def declarations(self):
        return [
            types.FunctionDeclaration(
                name=t.name, description=t.description, parameters_json_schema=t.input_schema,
            )
            for t in self.tools.values()
        ]

    def has(self, name):
        return name in self.tools

    def needs_approval(self, name):
        # 서버가 읽기 전용이라고 표시한 도구만 승인 없이 실행
        annotations = self.tools[name].annotations
        return not (annotations and annotations.read_only_hint)

    async def call(self, name, args):
        res = await self.session.call_tool(name, args)
        text = "\n".join(c.text for c in res.content if c.type == "text")
        if res.is_error:
            return {"error": text}
        if res.structured_content is not None:
            return {"result": res.structured_content.get("result", res.structured_content)}
        return {"result": text}
