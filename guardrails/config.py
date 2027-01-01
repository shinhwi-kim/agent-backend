# 단계별로 돌릴 검사기 (적힌 순서대로 실행, 앞 검사기가 바꾼 값을 다음 검사기가 받음)
#   input:  사용자 메시지 (모델에 보내기 전)
#   tool:   도구 실행 결과 (모델에 다시 넣기 전)
#   output: 모델 답변 (사용자에게 보내고 저장하기 전, 스트리밍 중에는 문장 단위로)
GUARDS = {
    "input": ["privacy"],
    "tool": ["privacy"],
    "output": ["privacy", "citation"],
}
