"""가드레일 검사기 평가 (모델 호출 없음)

    python -m evals.run_guard_eval

가려야 하는 것(개인정보)과 가리면 안 되는 것(금액, 날짜, 조항 번호 등)을 같이 둬서 놓친 것과 오탐을 함께 본다.
"""
import json
import sys
from pathlib import Path

from guardrails import check_guards

CASES = json.loads((Path(__file__).parent / "guard_cases.json").read_text())


def main():
    failed = 0
    for case in CASES:
        got = check_guards("input", case["text"]).value
        ok = got == case["expect"]
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}")
        if not ok:
            print(f"      기대: {case['expect']}\n      결과: {got}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} 통과")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
