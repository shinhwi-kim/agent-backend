import json
import uuid

from google.genai import types

from db.connection import conn

# running이 이보다 오래 갱신되지 않으면 프로세스가 죽은 것으로 보고 무시
STALE_RUNNING = "-5 minutes"


def _dump(items):
    # thought_signature(bytes) 때문에 model_dump_json으로 하나씩 직렬화
    return json.dumps([i.model_dump_json(exclude_none=True) for i in items])


def _load(text, cls):
    return [cls.model_validate_json(s) for s in json.loads(text or "[]")]


def create_run(thread_id):
    run_id = uuid.uuid4().hex
    with conn:
        conn.execute("INSERT INTO runs (id, thread_id, status) VALUES (?, ?, 'running')", (run_id, thread_id))
    return run_id


# 이어 갈 수 있게 실행 상태를 저장 (승인 대기로 멈출 때, 모델 호출이 실패했을 때)
def save_state(run, status, error=None):
    with conn:
        conn.execute(
            """UPDATE runs
               SET status = ?, step = ?, turn = ?, results = ?, pending = ?, error = ?,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (
                status, run["step"], _dump(run["turn"]), _dump(run["results"]),
                json.dumps(run["pending"], ensure_ascii=False), error, run["id"],
            ),
        )


def claim_run(run_id, from_status):
    # from_status 상태인 실행만 running으로 바꾸고 상태를 꺼냄
    # 같은 요청이 두 번 와도 UPDATE는 한 번만 성공하니 도구가 두 번 실행되지 않음
    with conn:
        cur = conn.execute(
            """UPDATE runs SET status = 'running', error = NULL, updated_at = CURRENT_TIMESTAMP
               WHERE id = ? AND status = ?""",
            (run_id, from_status),
        )
    if cur.rowcount == 0:
        return None
    thread_id, step, turn, results, pending = conn.execute(
        "SELECT thread_id, step, turn, results, pending FROM runs WHERE id = ?", (run_id,)
    ).fetchone()
    return {
        "id": run_id,
        "thread_id": thread_id,
        "step": step,
        "turn": _load(turn, types.Content),
        "results": _load(results, types.Part),
        "pending": json.loads(pending),
    }


# status: completed, 또는 가드레일이 입력을 막았으면 blocked
def finish_run(run_id, answer, status="completed"):
    with conn:
        conn.execute(
            """UPDATE runs SET status = ?, answer = ?, pending = NULL,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (status, answer, run_id),
        )


def get_run(run_id):
    row = conn.execute(
        "SELECT id, thread_id, status, pending, answer, error, created_at, updated_at FROM runs WHERE id = ?",
        (run_id,),
    ).fetchone()
    if row is None:
        return None
    run_id, thread_id, status, pending, answer, error, created_at, updated_at = row
    waiting = json.loads(pending)[0] if status == "waiting_approval" else None
    return {
        "run_id": run_id,
        "thread_id": thread_id,
        "status": status,
        "approval": {"tool": waiting["name"], "args": waiting["args"]} if waiting else None,
        "answer": answer,
        "error": error,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def latest_run(thread_id):
    row = conn.execute(
        "SELECT id FROM runs WHERE thread_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", (thread_id,)
    ).fetchone()
    return row[0] if row else None


def active_run(thread_id):
    # 이 thread에서 아직 끝나지 않은 실행 (있으면 새 메시지를 받지 않음)
    row = conn.execute(
        f"""SELECT id FROM runs
            WHERE thread_id = ?
              AND (status = 'waiting_approval'
                   OR (status = 'running' AND updated_at > datetime('now', '{STALE_RUNNING}')))
            ORDER BY created_at DESC LIMIT 1""",
        (thread_id,),
    ).fetchone()
    return row[0] if row else None
