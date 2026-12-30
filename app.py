"""Agent HTTP API

    uvicorn app:app --reload

    POST /threads                       새 thread
    GET  /threads/{id}/messages         대화 기록
    POST /threads/{id}/messages         메시지 보내기 → 답변, 또는 승인 대기
    GET  /runs/{run_id}                 실행 상태
    POST /runs/{run_id}/approve|deny    승인 대기 중인 실행을 이어 가기
    POST /runs/{run_id}/retry           모델 호출이 실패한 실행을 실패 지점부터 재시도

메시지, 승인/거절, 재시도에 ?stream=true 를 붙이면 SSE로 진행 상황을 흘려보낸다
(run, tool_call, tool_result, token 이벤트 뒤에 마지막으로 done 또는 error)
"""
import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.sse import format_sse_event
from google.genai import errors
from pydantic import BaseModel

from connectors.hub import ConnectorHub
from core import RunStateError, ThreadBusy, result_of, stream_agent, stream_resume, stream_retry
from db.runs import get_run
from db.threads import create_thread, load_history, thread_exists

log = logging.getLogger(__name__)

# 스트리밍 응답과 분리해서 돌고 있는 실행들 (참조를 들고 있어야 중간에 사라지지 않음)
RUNNING = set()


@asynccontextmanager
async def lifespan(app):
    # MCP 서버들은 API 서버가 켜질 때 한 번 연결하고 모든 요청이 같이 씀
    async with ConnectorHub() as hub:
        app.state.hub = hub
        yield
        # 서버를 끄기 전에 진행 중인 실행을 마저 끝냄 (Hub 연결을 닫으면 도구를 못 부름)
        await asyncio.gather(*RUNNING, return_exceptions=True)


app = FastAPI(title="agent-backend", lifespan=lifespan)


class MessageIn(BaseModel):
    content: str


@app.post("/threads", status_code=201)
async def new_thread():
    return {"thread_id": create_thread()}


@app.get("/threads/{thread_id}/messages")
async def list_messages(thread_id: str):
    require_thread(thread_id)
    return [m for c in load_history(thread_id, max_turns=None) for m in render(c)]


@app.post("/threads/{thread_id}/messages")
async def send_message(thread_id: str, body: MessageIn, request: Request, stream: bool = False):
    require_thread(thread_id)
    try:
        events = stream_agent(body.content, thread_id, request.app.state.hub)
    except ThreadBusy as e:
        raise HTTPException(409, {"message": str(e), "run_id": e.run_id})
    return await respond(events, stream)


@app.get("/runs/{run_id}")
async def read_run(run_id: str):
    run = get_run(run_id)
    if run is None:
        raise HTTPException(404, "없는 실행")
    return run


@app.post("/runs/{run_id}/approve")
async def approve(run_id: str, request: Request, stream: bool = False):
    return await resume(run_id, True, request, stream)


@app.post("/runs/{run_id}/deny")
async def deny(run_id: str, request: Request, stream: bool = False):
    return await resume(run_id, False, request, stream)


@app.post("/runs/{run_id}/retry")
async def retry(run_id: str, request: Request, stream: bool = False):
    if get_run(run_id) is None:
        raise HTTPException(404, "없는 실행")
    try:
        events = stream_retry(run_id, request.app.state.hub)
    except RunStateError as e:
        raise HTTPException(409, str(e))
    return await respond(events, stream)


async def resume(run_id, approved, request, stream):
    if get_run(run_id) is None:
        raise HTTPException(404, "없는 실행")
    try:
        events = stream_resume(run_id, approved, request.app.state.hub)
    except RunStateError as e:
        raise HTTPException(409, str(e))
    return await respond(events, stream)


async def respond(events, stream):
    if stream:
        return sse(events)
    try:
        return await result_of(events)
    except errors.APIError as e:
        raise HTTPException(502, model_error(e))


def sse(events):
    # 실행은 응답과 분리된 작업으로 돌리고, 응답은 그 작업이 만든 이벤트를 전달만 함
    # 클라이언트가 중간에 연결을 끊어도 실행은 끝까지 가서 결과가 저장됨
    # (응답과 같이 취소되면 경비 신청 같은 도구가 실행된 뒤 기록이 안 남을 수 있음)
    queue = asyncio.Queue()

    async def pump():
        try:
            async for e in events:
                await queue.put(e)
        except errors.APIError as e:
            await queue.put({"event": "error", **model_error(e)})
        except Exception as e:
            log.exception("실행 실패")
            await queue.put({"event": "error", "message": "실행 중 오류가 발생했습니다", "run_id": getattr(e, "run_id", None)})
        finally:
            await queue.put(None)

    task = asyncio.create_task(pump())
    RUNNING.add(task)
    task.add_done_callback(RUNNING.discard)

    async def body():
        while (e := await queue.get()) is not None:
            name = e.pop("event")
            yield format_sse_event(event=name, data_str=json.dumps(e, ensure_ascii=False, default=str))

    # X-Accel-Buffering: 앞단 프록시(nginx 등)가 모아서 한꺼번에 보내지 않게
    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def model_error(e):
    run_id = getattr(e, "run_id", None)
    return {
        "message": f"모델 호출 실패 ({e.code}). POST /runs/{run_id}/retry 로 재시도할 수 있습니다",
        "run_id": run_id,
    }


def require_thread(thread_id):
    if not thread_exists(thread_id):
        raise HTTPException(404, "없는 thread")


def render(content):
    # 저장된 Gemini 메시지를 화면용으로 (thought_signature 같은 내부 값은 뺌)
    # 스트리밍으로 받은 답변은 조각 part로 저장돼 있어서, 이어진 텍스트는 하나로 합침
    text = []
    for p in content.parts or []:
        if p.text and not p.thought:
            text.append(p.text)
            continue
        if text:
            yield {"role": content.role, "text": "".join(text)}
            text = []
        if p.function_call:
            yield {"role": "model", "tool_call": {"name": p.function_call.name, "args": p.function_call.args}}
        elif p.function_response:
            yield {"role": "tool", "name": p.function_response.name, "response": p.function_response.response}
    if text:
        yield {"role": content.role, "text": "".join(text)}
