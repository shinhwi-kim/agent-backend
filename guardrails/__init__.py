"""가드레일: core의 정해진 지점(input, tool, output)에서 check_guards를 부르면,
그 단계에 설정된 검사기들을 차례로 돌린다. 검사기 추가나 순서 변경은 config.GUARDS만 고친다.

각 검사기는 Verdict로 답한다
    pass    그대로 진행
    modify  바뀐 값으로 진행 (예: 개인정보 마스킹)
    block   중단 (단계마다 core가 처리: 질문이면 모델을 부르지 않고, 도구 결과면 error로 바꿈)
"""
import logging

from guardrails.base import Guard, Verdict
from guardrails.config import GUARDS
from guardrails.privacy import PrivacyCheck

log = logging.getLogger(__name__)

REGISTRY = {
    "privacy": PrivacyCheck(),
}


# ctx: 검사기가 참고할 정보 (thread_id, run_id, 도구 이름 등). 로그에도 남김
def check_guards(stage, value, ctx=None):
    ctx = {**(ctx or {}), "stage": stage}
    modified = False
    for name in GUARDS.get(stage, []):
        v = REGISTRY[name].check(value, ctx)
        if v.action == "block":
            log.warning("[가드레일] %s 단계에서 %s가 차단: %s %s", stage, name, v.reason, ctx)
            return v
        if v.action == "modify":
            log.info("[가드레일] %s 단계에서 %s가 값을 수정 %s", stage, name, ctx)
            value, modified = v.value, True
    return Verdict("modify" if modified else "pass", value)
