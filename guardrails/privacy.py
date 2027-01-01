import re

from guardrails.base import Guard, Verdict

# 형식이 뚜렷한 개인정보만 정규식으로 가린다 (이름, 주소처럼 형식이 없는 건 못 잡음)
# 앞뒤에 숫자가 붙어 있으면 더 긴 숫자의 일부라서 건너뜀 (금액, 주문번호 등)
PATTERNS = [
    ("주민등록번호", re.compile(r"(?<!\d)\d{6}-?[1-4]\d{6}(?!\d)")),
    ("카드번호", re.compile(r"(?<!\d)\d{4}([- ]?)\d{4}\1\d{4}\1\d{4}(?!\d)")),
    ("전화번호", re.compile(r"(?<!\d)01[016789]-?\d{3,4}-?\d{4}(?!\d)")),
    # \w는 한글도 포함해서 "a@b.com로"의 조사까지 먹으므로 영문/숫자만
    ("이메일", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")),
]


def mask(text):
    for label, pattern in PATTERNS:
        text = pattern.sub(f"[{label}]", text)
    return text


def mask_all(value):
    # 도구 결과는 dict/list 안에 문자열이 들어 있어서 안쪽까지 가림
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {k: mask_all(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask_all(v) for v in value]
    return value


class PrivacyCheck(Guard):
    def check(self, value, ctx):
        masked = mask_all(value)
        return Verdict("modify", masked) if masked != value else Verdict("pass", value)
