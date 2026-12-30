import asyncio

from dotenv import load_dotenv
from google import genai
from google.genai import types

from connectors.hub import ConnectorHub
from db.runs import claim_run, create_run, finish_run, save_state
from db.threads import load_history, save_messages
load_dotenv()
client = genai.Client(http_options=types.HttpOptions(timeout=25000))
MODEL = "gemini-3.5-flash-lite"
MAX_STEPS = 5

# 공통 규칙만 둔다. 시스템별 사용법은 각 MCP 서버가 instructions로 알려주고 Hub가 붙여줌
SYSTEM = """너는 사내 업무 도우미다.
- 만약 조사한 데이터의 결과가 충돌되는 경우 숨기지 말고 다르다고 알린다"""

FINAL_REQUEST = types.Content(
    role="user", parts=[
        types.Part(
            text="더 이상 도구를 쓸 수 없어. 지금까지 확인한 것과 확인하지 못한 것을 구분해서 답해줘."
        )
    ]
)


class RunStateError(Exception):
    """이어 갈 수 없는 상태의 실행 (이미 처리됐거나, 승인 대기/실패 상태가 아님)"""


# 실행 결과는 두 가지 중 하나
#   {"run_id", "status": "completed", "answer"}
#   {"run_id", "status": "waiting_approval", "approval": {"tool", "args"}}
#     → 사용자 결정을 받아 resume_run(run_id, approved)로 이어 감
# 모델 호출이 실패하면 상태를 저장하고 예외를 다시 던짐 → retry_run(run_id)로 실패 지점부터 재시도

# tools: 도구를 제공하는 ConnectorHub (승인 확인, 서버 라우팅, 호출 기록까지 맡음)
# trace: 리스트를 넘기면 도구 호출 기록을 여기에 쌓아줌
async def run_agent(question, thread_id, tools, trace=None):
    run = {
        "id": create_run(thread_id),
        "thread_id": thread_id,
        "step": 0,
        "turn": [types.Content(role="user", parts=[types.Part(text=question)])],  # 이번 턴에 생긴 메시지
        "results": [],      # 현재 스텝에서 이미 실행한 도구 결과
        "pending": [],      # 아직 처리 안 한 도구 호출
    }
    return await drive(run, tools, trace)


async def resume_run(run_id, approved, tools, trace=None):
    run = claim_run(run_id, "waiting_approval")
    if run is None:
        raise RunStateError("승인 대기 중인 실행이 아닙니다")
    return await drive(run, tools, trace, decision="approved" if approved else "denied")


# 이미 실행한 도구는 다시 실행하지 않고, 실패한 모델 호출부터 다시 함
async def retry_run(run_id, tools, trace=None):
    run = claim_run(run_id, "failed")
    if run is None:
        raise RunStateError("실패한 실행이 아닙니다")
    return await drive(run, tools, trace)


# 모델 호출과 도구 실행을 반복하다가, 승인이 필요한 호출을 만나면 상태를 DB에 저장하고 멈춤
# decision: 멈췄던 호출(pending의 첫 번째)에 대한 사용자 결정
async def drive(run, tools, trace=None, decision=None):
    system = "\n\n".join(filter(None, [SYSTEM, tools.instructions()]))
    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=tools.declarations())],
    )
    history = load_history(run["thread_id"])     # 턴이 끝나기 전엔 저장 안 하니 멈춘 사이에도 그대로

    try:
        while True:
            # 1. 모델이 요청한 도구 호출을 순서대로 처리
            while run["pending"]:
                call = run["pending"][0]
                if tools.needs_approval(call["name"]) and decision is None:
                    save_state(run, "waiting_approval")
                    return {
                        "run_id": run["id"], "status": "waiting_approval",
                        "approval": {"tool": call["name"], "args": call["args"]},
                    }
                output = await tools.call(call["name"], call["args"], run["thread_id"], decision)
                decision = None                  # 결정은 멈췄던 호출 하나에만 적용
                print(f"[{run['step']}번째] {call['name']}({call['args']}) → {output}")
                if trace is not None:
                    trace.append({"step": run["step"], "name": call["name"], "args": call["args"], "output": output})
                run["results"].append(types.Part(function_response=types.FunctionResponse(
                    id=call["id"], name=call["name"], response=output,
                )))
                run["pending"].pop(0)
            if run["results"]:
                run["turn"].append(types.Content(role="user", parts=run["results"]))
                run["results"] = []

            # 2. 스텝을 다 쓰면 도구 없이 마무리
            if run["step"] >= MAX_STEPS:
                final_config = types.GenerateContentConfig(
                    system_instruction=system,   # 마지막 답에도 근거 규칙 유지
                    tools=config.tools,
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(mode="NONE")  # 도구 사용 금지
                    ),
                )
                res = await client.aio.models.generate_content(
                    model=MODEL,
                    contents=history + run["turn"] + [FINAL_REQUEST],  # 강제 마무리 지시는 기록에 남기지 않음
                    config=final_config,
                )
                return complete(run, res, fallback="작업을 끝내지 못했습니다.")

            # 3. 모델 호출
            res = await client.aio.models.generate_content(
                model=MODEL, contents=history + run["turn"], config=config,
            )
            if not res.function_calls:           # 도구 요청이 없으면 끝
                return complete(run, res)
            run["step"] += 1
            run["turn"].append(res.candidates[0].content)
            run["pending"] = [
                {"id": c.id, "name": c.name, "args": dict(c.args or {})} for c in res.function_calls
            ]
    except Exception as e:
        # 도구 에러는 Hub가 결과로 돌려주니, 여기 오는 건 모델 호출 실패
        # 이미 실행한 도구 결과까지 저장해 두어야 재시도할 때 도구(예: 경비 신청)가 두 번 실행되지 않음
        save_state(run, "failed", error=repr(e))
        e.run_id = run["id"]                     # 호출한 쪽이 어떤 실행을 재시도할지 알 수 있게
        raise


def complete(run, res, fallback=None):
    if res.candidates and res.candidates[0].content:
        run["turn"].append(res.candidates[0].content)
    save_messages(run["thread_id"], run["turn"])
    answer = res.text or fallback
    finish_run(run["id"], answer)
    return {"run_id": run["id"], "status": "completed", "answer": answer}


def ask_approval(name, args):
    print(f"\n[승인 필요] {name} {args}")
    return input("실행할까요? (y/n) ").strip().lower() == "y"


async def main(thread_id):
    async with ConnectorHub() as tools:
        print(f"thread_id: {thread_id}  (이어서 하려면: python core.py {thread_id})")
        print(f"도구: {', '.join(tools.tools)}")
        while question := input("\n> ").strip():
            result = await run_agent(question, thread_id, tools)
            while result["status"] == "waiting_approval":
                approval = result["approval"]
                approved = ask_approval(approval["tool"], approval["args"])
                result = await resume_run(result["run_id"], approved, tools)
            print(result["answer"])


if __name__ == "__main__":
    import sys
    import uuid

    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else uuid.uuid4().hex[:8]))
