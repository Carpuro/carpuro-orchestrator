"""SQLite task registry (the graph checkpoints live in a separate database)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS task_events (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 0,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    agent TEXT,
    data TEXT
);
CREATE INDEX IF NOT EXISTS task_events_task ON task_events(task_id, created_at);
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

# Columns added after v0.3; existing databases are migrated on connect.
EXTRA_COLUMNS = {
    "objective_id": "TEXT",
    "title": "TEXT",
    "model": "TEXT",            # worker model ('' = agent default)
    "reviewer_model": "TEXT",
    "options": "TEXT",          # JSON: effort, permission, check_cmd, max_rounds, timeout_min, auto_merge
    "group_id": "TEXT",         # tasks launched together in compare mode
    "rounds": "INTEGER",
    "check_status": "TEXT",     # passed | failed | NULL (no check command)
    "worker_seconds": "REAL",   # total worker wall time across rounds
    "finished_at": "TEXT",
    "merge_conflicts": "TEXT",  # JSON file list, retained after aborting a merge/rebase
    "auto_resolve_attempts": "INTEGER DEFAULT 0",
    "superseded_work": "TEXT",
}

FIELDS = ("status", "verdict", "note", "rounds", "check_status", "worker_seconds", "finished_at", "agent", "model", "options", "merge_conflicts", "auto_resolve_attempts", "superseded_work", "objective_id")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    for name, kind in EXTRA_COLUMNS.items():
        if name not in existing:
            try:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError as exc:
                # Another request may have migrated the same database meanwhile.
                if "duplicate column name" not in str(exc):
                    raise


@contextmanager
def connect():
    conn = sqlite3.connect(config.db_path(), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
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


def options(row: sqlite3.Row) -> dict:
    try:
        return json.loads(row["options"] or "{}")
    except (ValueError, IndexError):
        return {}


def finished_tasks() -> list[sqlite3.Row]:
    """Tasks with an outcome, for the model scoreboard."""
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM tasks WHERE status IN "
            "('merged','rejected','no_changes','failed','error','merge_failed','awaiting_approval')"
        ).fetchall()


def all_tasks(limit: int = 50) -> list[sqlite3.Row]:
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
