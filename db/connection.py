import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
ROOT = Path(__file__).resolve().parent.parent

# 환경변수 DB_PATH가 있으면 그 경로, 없으면 data/agent.db (상대경로는 프로젝트 루트 기준)
DB_PATH = ROOT / os.getenv("DB_PATH", "data/agent.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id         TEXT PRIMARY KEY,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id  TEXT NOT NULL REFERENCES threads (id),
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,      -- types.Content JSON (function_call, thought_signature 포함)
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages (thread_id, id);

-- 도구 호출 감사 로그 (거절된 호출 포함)
-- thread 행은 턴이 끝날 때 만들어져서, 턴 도중에 쓰는 이 테이블은 외래키를 걸지 않음
CREATE TABLE IF NOT EXISTS tool_calls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT,
    server      TEXT NOT NULL,
    tool        TEXT NOT NULL,
    args        TEXT NOT NULL,      -- JSON
    approval    TEXT NOT NULL,      -- not_required / approved / denied
    status      TEXT NOT NULL,      -- ok / error
    output      TEXT,               -- JSON
    duration_ms INTEGER,
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_tool_calls_thread ON tool_calls (thread_id, id);
"""

conn = sqlite3.connect(DB_PATH)
conn.execute("PRAGMA foreign_keys = ON")    # SQLite는 기본이 꺼져 있음
conn.executescript(SCHEMA)
