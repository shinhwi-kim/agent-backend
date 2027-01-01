import re

from guardrails.base import Guard, Verdict

# 근거 문서를 돌려주는 도구. 결과는 {"result": [{"source", "text", ...}]}
SOURCE_TOOLS = {"policy__search_policy"}

# "출장비 규정 제6조", "[휴가 규정 제3조]"처럼 문서 이름과 조항 번호가 같이 있는 언급
# (이름 없이 "제6조"만 쓴 건 어느 문서인지 몰라서 검사하지 않음)
ARTICLE = re.compile(r"([가-힣]+) ?규정 ?제 ?(\d+) ?조(?!\(출처 확인 안 됨\))")
UNVERIFIED = "(출처 확인 안 됨)"


def retrieved_sources(*contents_lists):
    # 대화 기록과 이번 턴에서 근거 도구가 실제로 돌려준 조항 → 본문
    found = {}
    for contents in contents_lists:
        for c in contents:
            for p in c.parts or []:
                r = p.function_response
                if r and r.name in SOURCE_TOOLS and isinstance((r.response or {}).get("result"), list):
                    found.update({h["source"]: h["text"] for h in r.response["result"]})
    return found


def mentions(text):
    # (원문에서의 위치, 정규화한 조항 이름)
    return [(m, f"{m[1]} 규정 제{m[2]}조") for m in ARTICLE.finditer(text)]


def cited_sources(answer, *contents_lists):
    # 답변이 인용한 조항 중 실제로 검색된 것만 순서대로 (화면에서 각주로 보여주는 용도)
    found = retrieved_sources(*contents_lists)
    names = dict.fromkeys(name for _, name in mentions(answer) if name in found)
    return [{"source": name, "text": found[name]} for name in names]


class CitationCheck(Guard):
    """답변이 언급한 조항이 실제 검색 결과에 있는지 확인. 없으면 지우지 않고 표시만 해서 사용자가 의심할 수 있게"""

    def check(self, value, ctx):
        found = retrieved_sources(ctx.get("history", []), ctx.get("turn", []))
        bad = [(m, name) for m, name in mentions(value) if name not in found]
        if not bad:
            return Verdict("pass", value)
        for m, _ in reversed(bad):          # 뒤에서부터 바꿔야 앞쪽 위치가 안 밀림
            value = value[:m.end()] + UNVERIFIED + value[m.end():]
        return Verdict("modify", value, reason=f"검색되지 않은 조항: {', '.join(n for _, n in bad)}")
