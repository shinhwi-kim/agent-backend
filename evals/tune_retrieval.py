"""검색 기준값(TOP_MIN_SCORE, MIN_SCORE) 조합을 전부 시험해 가장 좋은 값을 추천한다.

    python -m evals.tune_retrieval

질문마다 임베딩은 한 번만 하고, 기준값만 바꿔가며 정답 조항과 비교한다.
추천값은 출력만 하고 코드에 자동으로 넣지는 않는다 (질문 수가 적어 과적합 위험).
"""
import json
from pathlib import Path

from knowledge_base.search import MIN_SCORE, TOP_MIN_SCORE, apply_thresholds, rank

TOP_K = 3
CASES = json.loads((Path(__file__).parent / "retrieval_cases.json").read_text())


def evaluate(ranked, top_min, min_score):
    tp = fp = fn = exact = gate = 0
    mistakes = []
    for case, scored in ranked:
        got = {c["source"] for _, c in apply_thresholds(scored, TOP_K, top_min, min_score)}
        want = set(case["relevant"])
        gate += bool(got) == bool(want)     # 답이 있는 질문인지 없는 질문인지는 맞혔나
        tp += len(got & want)
        fp += len(got - want)
        fn += len(want - got)
        if got == want:
            exact += 1
        else:
            mistakes.append((case["query"], sorted(got - want), sorted(want - got)))
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    # F2: 누락을 불필요한 결과보다 무겁게 침 (조항 하나 더 주는 것보다 놓치는 게 치명적)
    b2 = 4
    f2 = (1 + b2) * precision * recall / (b2 * precision + recall) if precision + recall else 0.0
    return {"gate": gate, "f2": f2, "precision": precision, "recall": recall, "exact": exact, "mistakes": mistakes}


def margin(ranked, top_min, min_score):
    # 기준값과 가장 가까운 점수까지의 거리. 클수록 점수가 조금 흔들려도 결과가 안 바뀜
    m = 1.0
    for _, scored in ranked:
        m = min(m, abs(scored[0][0] - top_min))
        for s, _ in scored[1:TOP_K]:
            m = min(m, abs(s - min_score))
    return m


def show(name, top_min, min_score, r, ranked):
    print(f"\n[{name}] TOP_MIN_SCORE={top_min:.2f}  MIN_SCORE={min_score:.2f}")
    print(f"  답 유무 판단 {r['gate']}/{len(ranked)}  F2={r['f2']:.3f}  precision={r['precision']:.3f}  "
          f"recall={r['recall']:.3f}  정확히 일치 {r['exact']}/{len(ranked)}  "
          f"여유={margin(ranked, top_min, min_score):.3f}")
    for query, extra, missing in r["mistakes"]:
        print(f"  - {query}  " + (f"불필요 {extra} " if extra else "") + (f"누락 {missing}" if missing else ""))


def main():
    ranked = [(case, rank(case["query"])) for case in CASES]

    print("질문별 점수 (상위 3개)")
    for case, scored in ranked:
        tops = "  ".join(f"{s:.3f} {c['source']}" for s, c in scored[:TOP_K])
        print(f"  {case['query']:<28} {tops}")

    grid = [round(0.50 + i * 0.01, 2) for i in range(31)]   # 0.50 ~ 0.80
    results = [
        (top_min, min_score, evaluate(ranked, top_min, min_score))
        for top_min in grid for min_score in grid if min_score <= top_min
    ]
    # 답 유무 판단 → F2 → 정확히 일치한 수 → 여유 순으로 고름
    best = max(results, key=lambda x: (
        x[2]["gate"], round(x[2]["f2"], 6), x[2]["exact"], margin(ranked, x[0], x[1])
    ))

    show("현재", TOP_MIN_SCORE, MIN_SCORE, evaluate(ranked, TOP_MIN_SCORE, MIN_SCORE), ranked)
    show("추천", best[0], best[1], best[2], ranked)


if __name__ == "__main__":
    main()
