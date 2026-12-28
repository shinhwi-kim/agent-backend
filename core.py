from dotenv import load_dotenv
from google import genai
from google.genai import types

from functions import FUNCTIONS, NEED_APPROVED, SPECS
from knowledge_base import search
from db.threads import load_history, save_messages
load_dotenv()
client = genai.Client(http_options=types.HttpOptions(timeout=25000))
MODEL = "gemini-3.5-flash-lite"
MAX_STEPS = 5

SYSTEM = """너는 사내 업무 도우미다.
- 규정에 관한 답은 search_policy 결과에 있는 내용으로만 하고, 근거 조항을 함께 적는다.
- 검색 결과에 답이 없으면 규정에서 찾지 못했다고 말한다.
- 만약 조사한 데이터의 결과가 충돌되는 경우 숨기지 말고 다르다고 알린다"""

CONFIG = types.GenerateContentConfig(
    system_instruction=SYSTEM,
    tools=[types.Tool(function_declarations=SPECS)],
)

def ask_approval(call):
    print(f"\n[승인 필요] {call.name} {call.args}")
    return input("실행할까요? (y/n) ").strip().lower() == "y"


def run_tool(call, approve):
    func = FUNCTIONS.get(call.name)
    if func is None:
        return {"error": f"없는 도구: {call.name}"}

    if call.name in NEED_APPROVED and not approve(call):
        return {"error": "사용자가 거절했습니다. 다시 시도하지 마세요."}

    try:
        return {"result": func(**(call.args or {}))}
    except Exception as e:
        return {"error": str(e)}


# approve: 승인 방법 (평가할 때는 정해진 답을 주는 함수로 바꿔 끼움)
# trace: 리스트를 넘기면 도구 호출 기록을 여기에 쌓아줌
def run_agent(question, thread_id, approve=ask_approval, trace=None):
    history = load_history(thread_id)
    contents = history + [types.Content(role="user", parts=[types.Part(text=question)])]
    start = len(history)                      # 여기부터가 이번 턴에 새로 생긴 메시지

    for step in range(1, MAX_STEPS + 1):
        res = client.models.generate_content(model=MODEL, contents=contents, config=CONFIG)

        if not res.function_calls:            # 도구 요청이 없으면 끝
            contents.append(res.candidates[0].content)
            save_messages(thread_id, contents[start:])
            return res.text

        contents.append(res.candidates[0].content)
        results = []
        for call in res.function_calls:
            output = run_tool(call, approve)
            print(f"[{step}번째] {call.name}({call.args}) → {output}")
            if trace is not None:
                trace.append({"step": step, "name": call.name, "args": dict(call.args or {}), "output": output})
            results.append(types.Part(function_response=types.FunctionResponse(
                id=call.id, name=call.name, response=output,
            )))
        contents.append(types.Content(role="user", parts=results))

    final_request = types.Content(
        role="user", parts=[
            types.Part(
                text="더 이상 도구를 쓸 수 없어. 지금까지 확인한 것과 확인하지 못한 것을 구분해서 답해줘."
            )
        ]
    )
    final_config = types.GenerateContentConfig(
        system_instruction=SYSTEM,           # 마지막 답에도 근거 규칙 유지
        tools=CONFIG.tools,
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode="NONE")  # 도구 사용 금지
        ),
    )
    res = client.models.generate_content(
        model=MODEL,
        contents=contents + [final_request],  # 강제 마무리 지시는 기록에 남기지 않음
        config=final_config
    )
    if res.candidates and res.candidates[0].content:
        contents.append(res.candidates[0].content)
    save_messages(thread_id, contents[start:])
    return res.text or "작업을 끝내지 못했습니다."


if __name__ == "__main__":
    import sys
    import uuid

    thread_id = sys.argv[1] if len(sys.argv) > 1 else uuid.uuid4().hex[:8]
    print(f"thread_id: {thread_id}  (이어서 하려면: python core.py {thread_id})")
    while question := input("\n> ").strip():
        print(run_agent(question, thread_id))