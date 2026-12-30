import uuid

from google.genai import types

from db.connection import conn

MAX_TURNS = 10      # 모델에 넣을 최근 턴 수 (DB에는 전부 남김)


def is_turn_start(content):
    # 사람이 직접 쓴 메시지만 턴의 시작 (도구 결과도 role이 user라서 구분 필요)
    return content.role == "user" and any(p.text for p in content.parts or [])


def create_thread():
    thread_id = uuid.uuid4().hex
    with conn:
        conn.execute("INSERT INTO threads (id) VALUES (?)", (thread_id,))
    return thread_id


def thread_exists(thread_id):
    return conn.execute("SELECT 1 FROM threads WHERE id = ?", (thread_id,)).fetchone() is not None


# max_turns=None 이면 자르지 않고 전부 (화면에 대화 기록을 보여줄 때)
def load_history(thread_id, max_turns=MAX_TURNS):
    rows = conn.execute(
        "SELECT content FROM messages WHERE thread_id = ? ORDER BY id", (thread_id,)
    ).fetchall()
    history = [types.Content.model_validate_json(r[0]) for r in rows]

    # 턴 경계에서만 잘라야 function_call / function_response 쌍이 안 깨짐
    starts = [i for i, c in enumerate(history) if is_turn_start(c)]
    if max_turns and len(starts) > max_turns:
        history = history[starts[-max_turns]:]
    return history


def save_messages(thread_id, contents):
    with conn:      # 한 턴을 한 트랜잭션으로 저장
        conn.execute("INSERT OR IGNORE INTO threads (id) VALUES (?)", (thread_id,))
        conn.executemany(
            "INSERT INTO messages (thread_id, role, content) VALUES (?, ?, ?)",
            [(thread_id, c.role, c.model_dump_json(exclude_none=True)) for c in contents],
        )
