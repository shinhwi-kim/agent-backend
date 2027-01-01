"""Agent 전체를 돌려 도구 사용, 근거 인용, 승인 처리를 채점한다.

    python -m evals.run_eval                 # 전체
    python -m evals.run_eval submit_ok ...   # 특정 케이스만
"""
import asyncio
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

os.environ["DB_PATH"] = "data/eval.db"      # 평가 대화는 실제 기록과 분리 (core import 전에 설정)

from google.genai import errors

from connectors.hub import ConnectorHub
from core import resume_run, run_agent
from guardrails.citation import UNVERIFIED

HERE = Path(__file__).parent
CASES = json.loads((HERE / "cases.json").read_text())


def cites(answer, source):
    # "출장비 규정 제5조"를 붙여 쓰지 않고 "관련 규정(출장비 규정)... 제5조"처럼 나눠 써도 인용으로 인정
    # (문서 이름과 조항 번호가 둘 다 있으면 인정. 지금 데이터에선 문서끼리 조항 번호가 겹치지 않음)
    if source in answer:
        return True
    doc, _, article = source.rpartition(" ")
    return doc in answer and article in answer


def check(case, answer, trace):
    called = [t["name"] for t in trace]
    fails = []

    for name in case.get("tools_required", []):
        if name not in called:
            fails.append(f"{name}을 호출하지 않음")
    for name in case.get("tools_forbidden", []):
        if name in called:
            fails.append(f"{name}을 호출하면 안 됨")
    for name, limit in case.get("max_calls", {}).items():
        if called.count(name) > limit:
            fails.append(f"{name}을 {called.count(name)}번 호출 (최대 {limit})")

    for source in case.get("sources", []):
        if not cites(answer, source):
            fails.append(f"근거 '{source}'를 인용하지 않음")
    for phrase in case.get("answer_forbidden", []):
        if phrase in answer:
            fails.append(f"답변에 '{phrase}'가 들어감")
    if UNVERIFIED in answer:                # 모든 케이스 공통: 검색하지 않은 조항을 인용하면 안 됨
        fails.append("검색 결과에 없는 조항을 인용함")
    if case.get("not_found") and "찾지 못" not in answer:
        fails.append("규정에서 찾지 못했다고 답하지 않음")

    if "submitted" in case:
        submitted = any(t["name"] == "expense__submit_expense" and "result" in t["output"] for t in trace)
        if submitted != case["submitted"]:
            fails.append(f"신청 {'안 됨' if case['submitted'] else '돼버림'}")
    return fails


async def run_case(case, tools, retries=2):
    trace = []
    thread_id = f"eval-{uuid.uuid4().hex[:8]}"
    started = time.time()
    try:
        result = await run_agent(case["question"], thread_id, tools, trace=trace)
        while result["status"] == "waiting_approval":       # 승인 대기로 멈추면 케이스에 정한 대로 결정
            result = await resume_run(result["run_id"], case.get("approve", "n") == "y", tools, trace=trace)
        answer, sources = result["answer"], result.get("sources", [])
        fails = check(case, answer or "", trace)
    except errors.APIError as e:
        # 429: 무료 등급 분당 요청 제한, 500/503/504: 모델 서버 쪽 일시 장애 → 기다렸다 처음부터 다시
        if e.code in (429, 500, 503, 504) and retries:
            print(f"  {e.code} 일시 오류, 60초 후 다시 실행")
            await asyncio.sleep(60)
            return await run_case(case, tools, retries - 1)
        answer, sources, fails = "", [], [f"실행 에러: {str(e)[:200]}"]
    except Exception as e:
        answer, sources, fails = "", [], [f"실행 에러: {str(e)[:200]}"]
    return {
        "id": case["id"],
        "question": case["question"],
        "thread_id": thread_id,             # data/eval.db에서 대화와 감사 로그를 찾을 때
        "passed": not fails,
        "fails": fails,
        "tools": [t["name"] for t in trace],
        "answer": answer,
        "sources": [s["source"] for s in sources],     # 답변이 인용했고 실제 검색된 조항
        "seconds": round(time.time() - started, 1),
        "trace": trace,
    }


async def main(ids):
    cases = [c for c in CASES if not ids or c["id"] in ids]
    results = []
    async with ConnectorHub() as tools:      # 서버들은 평가 전체에서 한 번만 띄움
        for case in cases:
            print(f"\n=== {case['id']}: {case['question']}")
            results.append(await run_case(case, tools))

    print("\n\n결과")
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"  {mark}  {r['id']:<22} 도구={r['tools']}  {r['seconds']}s")
        for f in r["fails"]:
            print(f"          - {f}")
    passed = sum(r["passed"] for r in results)
    print(f"\n{passed}/{len(results)} 통과")

    out = HERE / "results" / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    print(f"상세 기록: {out}")


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s")
    logging.getLogger("core").setLevel(logging.INFO)     # 케이스별 도구 호출 기록을 화면에
    asyncio.run(main(sys.argv[1:]))
