import json

from db.connection import conn


def record_tool_call(thread_id, server, tool, args, approval, output, duration_ms):
    with conn:
        conn.execute(
            """INSERT INTO tool_calls
                   (thread_id, server, tool, args, approval, status, output, duration_ms)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                thread_id, server, tool,
                json.dumps(args, ensure_ascii=False, default=str),
                approval,
                "error" if "error" in output else "ok",
                json.dumps(output, ensure_ascii=False, default=str),
                duration_ms,
            ),
        )
