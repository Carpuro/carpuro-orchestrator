"""SQLite task registry (the graph checkpoints live in a separate database)."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    task        TEXT NOT NULL,
    repo        TEXT NOT NULL,
    base        TEXT NOT NULL,
    branch      TEXT NOT NULL,
    worktree    TEXT NOT NULL,
    agent       TEXT NOT NULL,
    reviewer    TEXT,
    status      TEXT NOT NULL,
    verdict     TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

FIELDS = ("status", "verdict", "note")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    conn = sqlite3.connect(config.db_path())
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def create(**row) -> None:
    row.setdefault("status", "queued")
    row["created_at"] = row["updated_at"] = _now()
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with connect() as conn:
        conn.execute(f"INSERT INTO tasks ({cols}) VALUES ({marks})", tuple(row.values()))


def update(task_id: str, **fields) -> None:
    unknown = set(fields) - set(FIELDS)
    if unknown:
        raise ValueError(f"Cannot update fields: {unknown}")
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", (*fields.values(), task_id))


def get(task_id: str) -> sqlite3.Row | None:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM tasks WHERE id = ? OR id LIKE ?", (task_id, f"{task_id}%")
        ).fetchone()


def recent_repos(limit: int = 15) -> list[str]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT repo, MAX(created_at) AS last FROM tasks GROUP BY repo ORDER BY last DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [r["repo"] for r in rows]


def all_tasks(limit: int = 50) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
