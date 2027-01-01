from dataclasses import dataclass
from typing import Any


@dataclass
class Verdict:
    action: str          # "pass" | "modify" | "block"
    value: Any = None    # 검사를 거친 값 (modify면 바뀐 값)
    reason: str = ""     # block일 때 이유 (사용자 안내와 로그용)


class Guard:
    """검사기 하나. 어느 단계에 붙을지는 config.GUARDS에서 정한다"""

    def check(self, value, ctx) -> Verdict:
        raise NotImplementedError
