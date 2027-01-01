"""Agent 서비스 로직: 모델 호출과 도구 실행 반복, 승인 대기로 멈추고 이어 가기, 실패 후 재시도

입출력은 진입점이 맡는다: app.py (HTTP), cli.py (터미널), evals/run_eval.py (평가)
"""
import logging
import re

from dotenv import load_dotenv
from google import genai
from google.genai import types

from db.runs import active_run, claim_run, create_run, finish_run, get_run, latest_run, save_state
from db.threads import load_history, save_messages
from guardrails import check_guards, cited_sources
load_dotenv()
log = logging.getLogger(__name__)
client = genai.Client(http_options=types.HttpOptions(timeout=25000))
MODEL = "gemini-3.5-flash-lite"
MAX_STEPS = 5

# 답변은 문장이 끝날 때마다 출력 가드레일을 거쳐 내보냄
# (토큰 조각 단위로 검사하면 "901010-"과 "1234567"처럼 나뉜 개인정보를 못 잡음)
SENTENCE_END = re.compile(r"[.!?]\s|\n")
MAX_BUFFER = 200    # 문장 끝이 안 나와도 이만큼 모이면 공백 기준으로 내보냄

# 공통 규칙만 둔다. 시스템별 사용법은 각 MCP 서버가 instructions로 알려주고 Hub가 붙여줌
# 승인은 모델 모르게 Hub에서 처리돼서, 알려주지 않으면 모델은 "신청해줘" 직후 "사용자가 거절했다"는
# 결과를 모순으로 보고 무시함 (거절을 "완료"라고 답한 적이 있음)
# - "승인을 받는다"만 쓰면 모델이 직접 "신청할까요?"라고 되물어서, 시스템이 묻는다는 걸 분명히 적음
# - "바로 호출하라"고 쓰면 한도 초과 신청까지 시도해서, 쓸지 말지는 평소처럼 판단하라고 따로 적음
SYSTEM = """너는 사내 업무 도우미다.
- 조사한 데이터의 결과가 서로 다르면 숨기지 말고 다르다고 알린다.
- 도구 결과는 있는 그대로 전한다. 결과에 error가 있으면 그 작업은 처리되지 않은 것이다. 성공했다고 말하지 말고, 처리되지 않았다는 것과 그 이유를 알린다.

[승인 절차]
- 신청이나 변경처럼 상태를 바꾸는 도구는, 호출하면 시스템이 실행 직전에 사용자에게 승인 여부를 따로 묻는다.
- 그런 도구를 쓸지 말지는 평소처럼 각 시스템의 안내와 상황에 따라 판단한다. 쓰기로 했다면 사용자에게 다시 확인하지 말고 호출한다. 확인은 시스템이 한다.
- 사용자가 먼저 요청했더라도 승인 단계에서 거절할 수 있다. 거절하면 도구 결과가 error로 돌아오며, 이때는 사용자가 거절해서 처리되지 않았다고 알리고 다시 시도하지 않는다."""

FINAL_REQUEST = types.Content(
    role="user", parts=[
        types.Part(
            text="더 이상 도구를 쓸 수 없어. 지금까지 확인한 것과 확인하지 못한 것을 구분해서 답해줘."
        )
    ]
)


class RunStateError(Exception):
    """이어 갈 수 없는 상태의 실행 (이미 처리됐거나, 승인 대기/실패 상태가 아님)"""


class ThreadBusy(Exception):
    """처리 중이거나 승인 대기 중인 실행이 있는 thread에 새 메시지가 옴"""

    def __init__(self, run_id):
        super().__init__(f"처리 중이거나 승인 대기 중인 실행이 있습니다 ({run_id})")
        self.run_id = run_id


# 실행은 이벤트를 차례로 내보낸다 (stream_* 함수). 마지막은 항상 done
#   {"event": "run", "run_id"}                          시작 (실패했을 때 재시도할 run_id를 먼저 알 수 있게)
#   {"event": "tool_call", "step", "name", "args"}
#   {"event": "tool_result", "step", "name", "output"}
#   {"event": "token", "text"}                          모델 답변 조각
#   {"event": "done", "run_id", "status": "completed", "answer", "sources"}  sources: 답변이 인용했고 실제 검색된 조항
#   {"event": "done", "run_id", "status": "waiting_approval", "approval": {"tool", "args"}}
#     → 사용자 결정을 받아 stream_resume / resume_run(run_id, approved)로 이어 감
#   {"event": "done", "run_id", "status": "blocked", "answer"}  입력 가드레일이 막음 (모델을 부르지 않음)
# 결과만 필요하면 run_agent / resume_run / retry_run (done 이벤트 내용을 돌려줌)
# 모델 호출이 실패하면 상태를 저장하고 예외를 다시 던짐 → retry로 실패 지점부터 재시도
# stream_* 함수는 상태 검사(ThreadBusy, RunStateError)를 첫 이벤트 전에 바로 해서, 스트림을 열기 전에 에러를 낼 수 있음

# tools: 도구를 제공하는 ConnectorHub (승인 확인, 서버 라우팅, 호출 기록까지 맡음)
# trace: 리스트를 넘기면 도구 호출 기록을 여기에 쌓아줌
def stream_agent(question, thread_id, tools, trace=None):
    if busy := active_run(thread_id):
        raise ThreadBusy(busy)
    run_id = create_run(thread_id)
    # 입력 가드레일: 마스킹된 질문만 모델에 보내고 저장함. 막히면 대화 기록에도 남기지 않음
    v = check_guards("input", question, {"thread_id": thread_id, "run_id": run_id})
    if v.action == "block":
        return refuse(run_id, v.reason)
    run = {
        "id": run_id,
        "thread_id": thread_id,
        "step": 0,
        "turn": [types.Content(role="user", parts=[types.Part(text=v.value)])],  # 이번 턴에 생긴 메시지
        "results": [],      # 현재 스텝에서 이미 실행한 도구 결과
        "pending": [],      # 아직 처리 안 한 도구 호출
    }
    return drive(run, tools, trace)


def stream_resume(run_id, approved, tools, trace=None):
    run = claim_run(run_id, "waiting_approval")
    if run is None:
        raise RunStateError("승인 대기 중인 실행이 아닙니다")
    return drive(run, tools, trace, decision="approved" if approved else "denied")


# 이미 실행한 도구는 다시 실행하지 않고, 실패한 모델 호출부터 다시 함
def stream_retry(run_id, tools, trace=None):
    info = get_run(run_id)
    # 실패 뒤에 같은 thread에서 대화가 더 진행됐으면, 이 턴을 끼워 넣을 수 없음
    if info and latest_run(info["thread_id"]) != run_id:
        raise RunStateError("이후에 진행된 대화가 있어 재시도할 수 없습니다")
    run = claim_run(run_id, "failed")
    if run is None:
        raise RunStateError("실패한 실행이 아닙니다")
    return drive(run, tools, trace)


async def run_agent(question, thread_id, tools, trace=None):
    return await result_of(stream_agent(question, thread_id, tools, trace))


async def resume_run(run_id, approved, tools, trace=None):
    return await result_of(stream_resume(run_id, approved, tools, trace))


async def retry_run(run_id, tools, trace=None):
    return await result_of(stream_retry(run_id, tools, trace))


# 실행을 바로 끝내 두고(이벤트를 안 받아 가도 running으로 남지 않게) 이벤트만 돌려줌
def refuse(run_id, reason):
    answer = f"요청을 처리할 수 없습니다. ({reason})"
    finish_run(run_id, answer, status="blocked")

    async def events():
        yield {"event": "run", "run_id": run_id}
        yield {"event": "done", "run_id": run_id, "status": "blocked", "answer": answer}
    return events()


async def result_of(events):
    result = None
    async for e in events:
        if e["event"] == "done":
            result = {k: v for k, v in e.items() if k != "event"}
    return result


# 모델 호출과 도구 실행을 반복하다가, 승인이 필요한 호출을 만나면 상태를 DB에 저장하고 멈춤
# decision: 멈췄던 호출(pending의 첫 번째)에 대한 사용자 결정
async def drive(run, tools, trace=None, decision=None):
    system = "\n\n".join(filter(None, [SYSTEM, tools.instructions()]))
    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=[types.Tool(function_declarations=tools.declarations())],
    )
    history = load_history(run["thread_id"])     # 턴이 끝나기 전엔 저장 안 하니 멈춘 사이에도 그대로
    # 가드레일에 넘길 정보. turn은 같은 리스트를 가리켜서 진행하며 쌓인 도구 결과를 근거 검증이 볼 수 있음
    ctx = {"thread_id": run["thread_id"], "run_id": run["id"], "history": history, "turn": run["turn"]}
    yield {"event": "run", "run_id": run["id"]}

    try:
        while True:
            # 1. 모델이 요청한 도구 호출을 순서대로 처리
            while run["pending"]:
                call = run["pending"][0]
                if tools.needs_approval(call["name"]) and decision is None:
                    save_state(run, "waiting_approval")
                    yield {
                        "event": "done", "run_id": run["id"], "status": "waiting_approval",
                        "approval": {"tool": call["name"], "args": call["args"]},
                    }
                    return
                yield {"event": "tool_call", "step": run["step"], "name": call["name"], "args": call["args"]}
                output = await tools.call(call["name"], call["args"], run["thread_id"], decision)
                decision = None                  # 결정은 멈췄던 호출 하나에만 적용
                # 도구 결과 가드레일: 모델에 넣기 전에 (감사 로그에는 Hub가 원본을 남김)
                v = check_guards("tool", output, {**ctx, "tool": call["name"]})
                output = {"error": f"보안 정책으로 차단된 도구 결과입니다. ({v.reason})"} if v.action == "block" else v.value
                log.info("[%s번째] %s(%s) → %s", run["step"], call["name"], call["args"], output)
                if trace is not None:
                    trace.append({"step": run["step"], "name": call["name"], "args": call["args"], "output": output})
                run["results"].append(types.Part(function_response=types.FunctionResponse(
                    id=call["id"], name=call["name"], response=output,
                )))
                run["pending"].pop(0)
                yield {"event": "tool_result", "step": run["step"], "name": call["name"], "output": output}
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
                parts = []
                # 강제 마무리 지시는 기록에 남기지 않음
                async for e in stream_model(history + run["turn"] + [FINAL_REQUEST], final_config, parts, ctx):
                    yield e
                yield complete(run, parts, history, fallback="작업을 끝내지 못했습니다.")
                return

            # 3. 모델 호출
            parts = []
            async for e in stream_model(history + run["turn"], config, parts, ctx):
                yield e
            calls = [p.function_call for p in parts if p.function_call]
            if not calls:                        # 도구 요청이 없으면 끝
                yield complete(run, parts, history)
                return
            run["step"] += 1
            run["turn"].append(types.Content(role="model", parts=parts))
            run["pending"] = [{"id": c.id, "name": c.name, "args": dict(c.args or {})} for c in calls]
    except Exception as e:
        # 도구 에러는 Hub가 결과로 돌려주니, 여기 오는 건 모델 호출 실패
        # 이미 실행한 도구 결과까지 저장해 두어야 재시도할 때 도구(예: 경비 신청)가 두 번 실행되지 않음
        save_state(run, "failed", error=repr(e))
        e.run_id = run["id"]                     # 호출한 쪽이 어떤 실행을 재시도할지 알 수 있게
        raise


# Gemini 응답을 스트리밍으로 받으며 답변을 token 이벤트로 내보내고, 받은 part는 parts에 모음
# part는 쪼개진 그대로 저장함 (thought_signature가 붙은 part를 다시 보내야 해서 합치지 않음)
# 답변은 문장 단위로 출력 가드레일을 거쳐 내보내고, 가드레일이 바꿨으면 저장할 part도 사용자가 본 내용으로 바꿈
async def stream_model(contents, config, parts, ctx):
    raw, shown, buffer, blocked = "", [], "", False

    def release(text):
        nonlocal blocked
        v = check_guards("output", text, ctx)
        if v.action == "block":
            blocked = True              # 이후 답변은 내보내지 않음
            text = f"\n[이후 답변은 보안 정책으로 차단되었습니다. ({v.reason})]"
        else:
            text = v.value
        shown.append(text)
        return {"event": "token", "text": text}

    async for chunk in await client.aio.models.generate_content_stream(model=MODEL, contents=contents, config=config):
        content = chunk.candidates[0].content if chunk.candidates else None
        for p in (content.parts if content else None) or []:
            parts.append(p)
            if not p.text or p.thought or blocked:
                continue
            raw += p.text
            buffer += p.text
            ready, buffer = split_sentences(buffer)
            if ready:
                yield release(ready)
    if buffer and not blocked:
        yield release(buffer)
    if "".join(shown) != raw:
        parts[:] = replace_text(parts, "".join(shown))


def split_sentences(buffer):
    # 마지막 문장 끝까지는 내보내고, 뒤에 남은 미완성 문장은 다음 조각을 기다림
    ends = [m.end() for m in SENTENCE_END.finditer(buffer)]
    if ends:
        cut = ends[-1]
    elif len(buffer) >= MAX_BUFFER:
        cut = buffer.rfind(" ") + 1 or len(buffer)
    else:
        return "", buffer
    return buffer[:cut], buffer[cut:]


def replace_text(parts, text):
    # 답변 텍스트를 첫 텍스트 part에 몰아 넣고 나머지 텍스트 part는 비움
    # 도구 호출 part와 thought_signature는 그대로 둠 (signature만 남은 빈 part도 Gemini가 보내는 형태)
    out, placed = [], False
    for p in parts:
        if not p.text or p.thought:
            out.append(p)
        elif not placed:
            out.append(p.model_copy(update={"text": text}))
            placed = True
        elif p.thought_signature:
            out.append(p.model_copy(update={"text": ""}))
    return out


def complete(run, parts, history, fallback=None):
    if parts:
        run["turn"].append(types.Content(role="model", parts=parts))
    save_messages(run["thread_id"], run["turn"])
    answer = "".join(p.text for p in parts if p.text and not p.thought) or fallback
    finish_run(run["id"], answer)
    return {"event": "done", "run_id": run["id"], "status": "completed", "answer": answer,
            "sources": cited_sources(answer, history, run["turn"])}

