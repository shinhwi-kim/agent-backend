"""MCP 서버 하나와의 연결 (stdio)

서버를 자식 프로세스로 띄워 도구 목록을 받아오고, 호출 결과를 {"result"} / {"error"}로 바꿔 돌려준다.
여러 서버를 묶어 관리하는 건 connectors/hub.py가 맡는다.
"""
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent


class McpConnection:
    def __init__(self, module, timeout=30):
        # 서버를 이 프로젝트의 파이썬으로 자식 프로세스로 띄움
        self.params = StdioServerParameters(command=sys.executable, args=["-m", module], cwd=ROOT)
        self.timeout = timeout          # 응답이 이보다 늦으면 실패로 봄 (서버가 안 뜨거나 멈춘 경우)
        self.tools = {}                 # 도구 이름 → MCP Tool (이름, 설명, input_schema, annotations)
        self.instructions = None        # 서버가 initialize 때 알려주는 사용 안내

    async def __aenter__(self):
        self._stack = AsyncExitStack()
        try:
            read, write = await self._stack.enter_async_context(stdio_client(self.params))
            self.session = await self._stack.enter_async_context(
                ClientSession(read, write, read_timeout_seconds=self.timeout)
            )
            self.instructions = (await self.session.initialize()).instructions
            self.tools = {t.name: t for t in (await self.session.list_tools()).tools}
        except BaseException:
            await self._stack.aclose()  # 연결 도중 실패하면 띄운 프로세스까지 정리
            raise
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    async def call(self, name, args):
        res = await self.session.call_tool(name, args)
        text = "\n".join(c.text for c in res.content if c.type == "text")
        if res.is_error:
            return {"error": text}
        if res.structured_content is not None:
            return {"result": res.structured_content.get("result", res.structured_content)}
        return {"result": text}
