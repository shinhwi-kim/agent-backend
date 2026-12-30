# agent-backend

사내 업무 도우미 Agent의 코어 런타임입니다.
LLM이 스스로 도구를 골라 호출하고, 사내 규정을 검색해 근거와 함께 답하며, 대화 흐름(thread)을 기억합니다.

프레임워크(LangChain, LangGraph 등) 없이 Gemini SDK만으로 Agent 루프, 승인 처리, RAG, 대화 메모리를 직접 구현해 각 구성 요소가 어떻게 동작하는지 드러내는 것을 목표로 합니다.

## 주요 기능

- **Tool-calling Agent 루프**: 모델이 도구 호출을 요청하면 실행 결과를 돌려주고, 답이 나올 때까지 반복합니다. 최대 스텝(`MAX_STEPS`)을 넘기면 도구를 끄고 "확인한 것 / 확인하지 못한 것"을 구분해 답하게 합니다.
- **Connector Hub와 MCP 서버**: 도구는 업무별 MCP 서버(`expense`, `policy`)가 제공하고, Hub가 레지스트리(`connectors/servers.json`)에 적힌 서버들에 연결해 도구 목록을 하나로 묶습니다. 도구 이름에는 항상 서버 이름을 붙여(`expense__submit_expense`) 서버가 늘어나도 이름이 충돌하거나 바뀌지 않게 합니다. 연결에 실패한 서버는 건너뛰고 나머지로 계속 동작합니다. 시스템별 사용 규칙은 각 MCP 서버가 `instructions`로 직접 알려주고, Hub가 연결된 서버들의 안내만 모아 시스템 프롬프트에 붙입니다. Agent 프롬프트에는 공통 규칙만 남습니다.
- **Human-in-the-loop 승인 (비동기)**: MCP 서버가 읽기 전용(`read_only_hint`)으로 표시하지 않은 도구는 사용자 승인 후에만 실행합니다. 승인이 필요한 호출을 만나면 실행 상태를 `runs` 테이블에 저장하고 "승인 대기"로 응답을 끝내며, 승인/거절 API가 오면 저장한 지점부터 이어 갑니다. 승인한 호출은 저장해 둔 인자 그대로만 실행되고, 같은 승인이 두 번 와도 한 번만 실행됩니다. Hub는 명시적인 승인 없이는 해당 도구를 실행하지 않으며, 레지스트리의 `"approval": "always"`로 서버 단위 승인을 강제할 수 있습니다.
- **HTTP API (FastAPI)**: thread 생성, 메시지 전송, 대화 기록 조회, 실행 상태 조회, 승인/거절, 실패한 실행 재시도를 제공합니다. 모델 호출이 실패하면 이미 실행한 도구 결과까지 저장해 두어, 재시도할 때 도구(예: 경비 신청)가 두 번 실행되지 않습니다.
- **도구 호출 감사 로그**: 모든 도구 호출(거절 포함)을 `tool_calls` 테이블에 thread, 서버, 도구, 인자, 승인 여부, 결과, 소요 시간과 함께 남깁니다.
- **규정 검색 (RAG)**: 조항 단위로 미리 임베딩한 규정에서 코사인 유사도로 검색합니다. 점수 하한선을 두어 관련 규정이 없으면 빈 결과를 돌려주고, 모델은 "규정에서 찾지 못했다"고 답합니다.
- **근거 기반 응답**: 시스템 프롬프트로 검색 결과에 있는 내용만 답하고 근거 조항을 인용하게 하며, 데이터끼리 충돌하면 숨기지 않고 알리게 합니다.
- **Thread 단위 대화 기억**: `thread_id`별로 메시지(도구 호출과 결과 포함)를 SQLite에 저장하고, 다음 턴에 불러와 이어서 대화합니다.

## 동작 흐름

```mermaid
flowchart TD
    U[사용자 질문 + thread_id] --> L[load_history: 지난 대화 불러오기]
    L --> M[Gemini 호출]
    M -->|도구 요청 없음| S[save_messages: 이번 턴 저장]
    S --> A[답변]
    M -->|도구 요청| T{승인 필요한 도구?}
    T -->|아니오| R[도구 실행]
    T -->|예| W[상태 저장 후 승인 대기 응답]
    W -.->|POST /runs/id/approve| R
    W -.->|POST /runs/id/deny| X[거절 결과 반환]
    R --> M
    X --> M
    M -.->|MAX_STEPS 초과| F[도구 끄고 마무리 답변] --> S
```

## 프로젝트 구조

```
.
├── app.py              # HTTP API (FastAPI)
├── cli.py              # 터미널 진입점 (승인은 그 자리에서 y/n)
├── core.py             # Agent 서비스 로직: 루프, 승인 대기로 멈추고 이어 가기, 재시도
├── connectors/
│   ├── hub.py          # Connector Hub: 여러 서버 연결, 도구 이름 붙이기, 승인 정책, 호출 기록
│   ├── mcp_client.py   # MCP 서버 하나와의 연결 (stdio)
│   └── servers.json    # 레지스트리: 연결할 MCP 서버 목록
├── mcp_servers/
│   ├── expense.py      # 출장/경비 MCP 서버 (출장 조회, 한도 조회, 비용 신청)
│   └── policy.py       # 규정 검색 MCP 서버
├── knowledge_base/
│   ├── search.py       # 임베딩, 유사도 검색, 점수 하한선
│   └── policy_data.py  # 규정 청크와 미리 계산한 임베딩 벡터 (가짜 데이터)
├── db/
│   ├── connection.py   # DB 경로, 접속, 스키마
│   ├── threads.py      # thread 대화 기록 불러오기와 저장
│   ├── runs.py         # 실행 상태 저장 (승인 대기, 실패 후 재시도)
│   └── tool_calls.py   # 도구 호출 감사 로그 기록
├── evals/
│   ├── cases.json            # Agent 평가 케이스
│   ├── run_eval.py           # Agent 전체 실행 후 채점
│   ├── retrieval_cases.json  # 검색 평가 질문과 정답 조항
│   └── tune_retrieval.py     # 검색 기준값 조합 탐색
└── data/agent.db       # 실행 중 생성되는 SQLite DB (git 제외)
```

## 실행 방법

Python 3.10 이상이 필요합니다.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env     # GEMINI_API_KEY 입력
```

### HTTP API

```bash
uvicorn app:app --reload      # http://127.0.0.1:8000/docs 에서 API 문서 확인
```

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/threads` | 새 thread 생성 |
| GET | `/threads/{id}/messages` | 대화 기록 |
| POST | `/threads/{id}/messages` | 메시지 전송 → 답변(`completed`) 또는 승인 대기(`waiting_approval`) |
| GET | `/runs/{run_id}` | 실행 상태 (승인 대기 중이면 대기 중인 도구와 인자) |
| POST | `/runs/{run_id}/approve`, `/deny` | 승인 대기 중인 실행을 이어 가기 |
| POST | `/runs/{run_id}/retry` | 모델 호출이 실패한 실행을 실패 지점부터 재시도 |

```bash
curl -X POST localhost:8000/threads
curl -X POST localhost:8000/threads/<thread_id>/messages -H 'Content-Type: application/json' \
     -d '{"content": "부산 출장 숙박비 12만 원 신청해줘"}'
# → {"run_id": "...", "status": "waiting_approval", "approval": {"tool": "expense__submit_expense", ...}}
curl -X POST localhost:8000/runs/<run_id>/approve
# → {"run_id": "...", "status": "completed", "answer": "..."}
```

승인 대기나 처리 중인 실행이 있는 thread에 새 메시지를 보내면 `409`를 돌려줍니다.

### CLI

```bash
python cli.py             # 새 thread로 시작
python cli.py 9b9faad2    # 기존 thread 이어서 대화
```

빈 줄을 입력하면 종료합니다. 검색만 따로 확인하려면 `python -m knowledge_base.search`를 실행합니다.

### 환경 변수

| 이름 | 설명 | 기본값 |
|---|---|---|
| `GEMINI_API_KEY` | Gemini API 키 | 없음 (필수) |
| `DB_PATH` | SQLite 파일 경로. 상대경로는 프로젝트 루트 기준 | `data/agent.db` |

## 예시

```
> 부산 호텔이 18만 원인데 묵어도 돼?
[1번째] expense__get_travel_limit({'city': '부산'}) → {'result': '150,000원'}
[1번째] policy__search_policy({'query': '부산 숙박비 한도'}) → {'result': [...]}
부산 지역의 숙박비 한도는 1박 기준 15만 원입니다 (출장비 규정 제5조).
18만 원은 한도를 초과하므로 사전에 부서장의 승인을 받아야 합니다 (출장비 규정 제6조).

> 그럼 서울이면?
서울 지역의 숙박비 한도는 1박 기준 20만 원입니다 (출장비 규정 제5조). ...

> 재택근무는 며칠까지 돼?
[1번째] policy__search_policy({'query': '재택근무 며칠'}) → {'result': '관련 규정을 찾지 못했습니다'}
사내 규정 문서에서 재택근무 일수와 관련된 내용을 찾지 못했습니다.
```

## 평가

```bash
python -m evals.run_eval              # Agent 평가 (특정 케이스만: python -m evals.run_eval submit_ok)
python -m evals.tune_retrieval        # 검색 기준값 평가
```

- **Agent 평가**: 케이스마다 Agent를 끝까지 실행하고, 필수/금지 도구 호출, 최대 호출 횟수, 근거 조항 인용, "찾지 못했다" 응답, 승인 후 실제 신청 여부를 채점합니다. 승인은 케이스에 정한 답(y/n)으로 대신하고, 대화는 `data/eval.db`에 따로 저장해 실제 기록과 섞이지 않습니다. 상세 기록은 `evals/results/`에 남습니다.
- **검색 평가**: 질문별로 임베딩을 한 번만 계산한 뒤 기준값 조합(0.50~0.80)을 전부 시험합니다. 답이 있는 질문과 없는 질문을 맞게 가르는지를 먼저 보고, 그다음 누락을 더 무겁게 치는 F2 점수로 고릅니다. 추천값은 출력만 하고 코드에 자동 반영하지 않습니다.

현재 결과: Agent 평가 10/10 통과. 검색은 현재 기준값(0.63/0.58)이 답 유무 판단 17/17, recall 100%(precision 42%)로, 추천값(0.65/0.65)보다 필요한 조항을 놓치지 않아 유지했습니다. 18만 원 질문의 제6조(0.596, 정답)와 영수증 질문의 휴가 규정(0.595, 오답)처럼 고정 기준값으로는 가를 수 없는 경우가 있어, 리랭커나 상대 기준이 다음 개선 대상입니다.

## 설계 메모

- **검색 점수 하한선을 두 단계로 나눈 이유**: 1등 점수가 `TOP_MIN_SCORE`(0.63)보다 낮으면 관련 규정이 없다고 보고, 1등이 기준을 넘으면 나머지는 `MIN_SCORE`(0.58) 이상만 남깁니다. 기준을 하나만 높게 잡으면 "한도 초과 시 승인" 같은 보조 조항이 잘려 답이 반쪽이 됩니다. 값은 현재 문서와 `gemini-embedding-2` 기준으로 잰 것이라, 문서가 늘어나면 다시 맞춰야 합니다.
- **대화 기록은 원본 그대로 저장하고, 모델에 넣을 때만 줄입니다**: 최근 `MAX_TURNS`(10)턴만 불러오며, 사람이 쓴 메시지를 기준으로 턴 경계에서만 잘라 `function_call`과 `function_response` 쌍이 깨지지 않게 합니다.
- **`types.Content`를 JSON으로 통째로 저장합니다**: Gemini 3 계열은 도구 호출 시 `thought_signature`를 다시 보내야 하므로, 텍스트만 저장하지 않고 메시지 전체를 보존합니다.
- **턴 단위로 저장합니다**: 대화 기록(`messages`)은 한 턴이 끝났을 때 트랜잭션 하나로 저장해 반쪽으로 남지 않게 합니다. 진행 중인 턴의 상태는 `runs`에 따로 둡니다. 스텝 초과 시 넣는 마무리 지시문은 기록에 남기지 않습니다.
- **승인을 대화 메시지가 아니라 실행 상태로 다루는 이유**: HTTP 요청은 응답과 함께 끝나서 `input()`처럼 멈춰 기다릴 수 없고, 승인 요청은 다른 서버 인스턴스가 받을 수도 있습니다. 그래서 멈춘 지점(이번 턴 메시지, 이미 실행한 도구 결과, 남은 도구 호출)을 저장했다가 이어 갑니다. 승인 여부를 모델이 대화에서 해석하게 두면 인젝션이나 오해로 승인 없이 실행되거나 승인과 다른 인자로 실행될 수 있어, 승인은 코드가 특정 호출에 묶어서 처리합니다.
- **실패해도 진행 상태를 남깁니다**: 도구 에러는 Hub가 결과로 바꿔 돌려주므로 실행이 실패하는 건 모델 호출뿐이고, 그 시점의 상태는 항상 도구 결과까지 반영돼 있습니다. 이 상태를 저장해 두고 재시도하면 이미 실행한 도구는 다시 실행하지 않습니다.

## 다음 단계

- [x] 평가셋: 질문별 기대 도구 호출과 근거 조항 자동 채점, 검색 기준값 탐색
- [ ] 평가 확장: 효율 지표(스텝, 토큰), LLM 채점관, 실패 원인 분류
- [ ] 검색 개선: 리랭커 또는 1등 점수 대비 상대 기준
- [x] 승인 대기 비동기화: `runs` 테이블에 대기 상태를 저장하고 승인 API로 재개, 실패한 실행 재시도
- [x] 도구를 MCP 서버로 분리
- [x] Connector Hub: 여러 MCP 서버 연결, 도구 이름 충돌 처리, 승인 정책, 감사 로그
- [ ] 도구 검색(`search_tools`)과 HTTP 원격 MCP 서버 연결
- [ ] 가드레일: 프롬프트 인젝션 탐지, PII 마스킹, 인용 조항 검증
- [x] FastAPI 서버
- [ ] SSE 스트리밍
- [ ] 트레이싱, Docker 배포
