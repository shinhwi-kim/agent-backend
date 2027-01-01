"""터미널에서 Agent와 대화하기

    python cli.py            # 새 thread로 시작
    python cli.py <thread>   # 기존 thread 이어서
"""
import asyncio
import logging
import sys
import uuid

from google.genai import errors

from connectors.hub import ConnectorHub
from core import ThreadBusy, stream_agent, stream_resume, stream_retry
from db.runs import get_run


def ask_approval(name, args):
    print(f"\n[승인 필요] {name} {args}")
    return input("실행할까요? (y/n) ").strip().lower() == "y"


async def show(events):
    # 답변은 생성되는 대로 바로 출력 (도구 호출 기록은 logging으로 나옴)
    result, printed = None, False
    async for e in events:
        if e["event"] == "token":
            print(e["text"], end="", flush=True)
            printed = True
        elif e["event"] == "done":
            result = {k: v for k, v in e.items() if k != "event"}
    if printed:
        print()
    elif result and result["status"] in ("completed", "blocked"):
        print(result["answer"])
    for s in (result or {}).get("sources", []):     # 답변이 인용한 조항 원문
        print(f"  [{s['source']}] {s['text']}")
    return result


async def with_retry(call, tools):
    # 모델 호출이 실패하면 물어보고, 실패 지점부터 재시도 (이미 실행한 도구는 다시 실행 안 함)
    try:
        return await call()
    except errors.APIError as e:
        print(f"\n모델 호출 실패 ({e.code})")
        if input("다시 시도할까요? (y/n) ").strip().lower() != "y":
            print(f"나중에 POST /runs/{e.run_id}/retry 로 이어 갈 수 있습니다")
            return None
        return await with_retry(lambda: show(stream_retry(e.run_id, tools)), tools)


async def until_done(result, tools):
    # 승인 대기로 멈출 때마다 그 자리에서 물어보고 이어 감
    while result and result["status"] == "waiting_approval":
        approval = result["approval"]
        approved = ask_approval(approval["tool"], approval["args"])
        run_id = result["run_id"]
        result = await with_retry(lambda: show(stream_resume(run_id, approved, tools)), tools)
    return result


async def main(thread_id):
    async with ConnectorHub() as tools:
        print(f"thread_id: {thread_id}  (이어서 하려면: python cli.py {thread_id})")
        print(f"도구: {', '.join(tools.tools)}")
        while question := input("\n> ").strip():
            try:
                result = await with_retry(lambda: show(stream_agent(question, thread_id, tools)), tools)
            except ThreadBusy as e:
                # 이전에(API 등에서) 승인 대기로 멈춘 실행이 있으면 그것부터 처리
                run = get_run(e.run_id)
                if run["status"] != "waiting_approval":
                    print(e)
                    continue
                print("이전에 승인 대기로 멈춘 실행이 있어 먼저 처리합니다. 처리 후 질문을 다시 입력해 주세요.")
                result = {"run_id": e.run_id, "status": "waiting_approval", "approval": run["approval"]}
            await until_done(result, tools)


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s")           # 라이브러리 로그는 WARNING 이상만
    logging.getLogger("core").setLevel(logging.INFO)     # 도구 호출 기록은 화면에 보여줌
    logging.getLogger("guardrails").setLevel(logging.INFO)
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else uuid.uuid4().hex[:8]))
