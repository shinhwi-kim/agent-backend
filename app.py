"""Agent HTTP API

    uvicorn app:app --reload

    POST /threads                       새 thread
    GET  /threads/{id}/messages         대화 기록
    POST /threads/{id}/messages         메시지 보내기 → 답변, 또는 승인 대기
    GET  /runs/{run_id}                 실행 상태
    POST /runs/{run_id}/approve|deny    승인 대기 중인 실행을 이어 가기
    POST /runs/{run_id}/retry           모델 호출이 실패한 실행을 실패 지점부터 재시도
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from google.genai import errors
from pydantic import BaseModel

from connectors.hub import ConnectorHub
from core import RunStateError, ThreadBusy, resume_run, retry_run, run_agent
from db.runs import get_run
from db.threads import create_thread, load_history, thread_exists


@asynccontextmanager
async def lifespan(app):
    # MCP 서버들은 API 서버가 켜질 때 한 번 연결하고 모든 요청이 같이 씀
    async with ConnectorHub() as hub:
        app.state.hub = hub
        yield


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
async def send_message(thread_id: str, body: MessageIn, request: Request):
    require_thread(thread_id)
    try:
        return await call_model(run_agent(body.content, thread_id, request.app.state.hub))
    except ThreadBusy as e:
        raise HTTPException(409, {"message": str(e), "run_id": e.run_id})


@app.get("/runs/{run_id}")
async def read_run(run_id: str):
    run = get_run(run_id)
    if run is None:
        raise HTTPException(404, "없는 실행")
    return run


@app.post("/runs/{run_id}/approve")
async def approve(run_id: str, request: Request):
    return await resume(run_id, True, request)


@app.post("/runs/{run_id}/deny")
async def deny(run_id: str, request: Request):
    return await resume(run_id, False, request)


@app.post("/runs/{run_id}/retry")
async def retry(run_id: str, request: Request):
    if get_run(run_id) is None:
        raise HTTPException(404, "없는 실행")
    try:
        return await call_model(retry_run(run_id, request.app.state.hub))
    except RunStateError as e:
        raise HTTPException(409, str(e))


async def resume(run_id, approved, request):
    if get_run(run_id) is None:
        raise HTTPException(404, "없는 실행")
    try:
        return await call_model(resume_run(run_id, approved, request.app.state.hub))
    except RunStateError as e:
        raise HTTPException(409, str(e))


async def call_model(coro):
    try:
        return await coro
    except errors.APIError as e:
        run_id = getattr(e, "run_id", None)
        raise HTTPException(502, {
            "message": f"모델 호출 실패 ({e.code}). POST /runs/{run_id}/retry 로 재시도할 수 있습니다",
            "run_id": run_id,
        })


def require_thread(thread_id):
    if not thread_exists(thread_id):
        raise HTTPException(404, "없는 thread")


def render(content):
    # 저장된 Gemini 메시지를 화면용으로 (thought_signature 같은 내부 값은 뺌)
    for p in content.parts or []:
        if p.function_call:
            yield {"role": "model", "tool_call": {"name": p.function_call.name, "args": p.function_call.args}}
        elif p.function_response:
            yield {"role": "tool", "name": p.function_response.name, "response": p.function_response.response}
        elif p.text and not p.thought:
            yield {"role": content.role, "text": p.text}
