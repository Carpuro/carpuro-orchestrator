"""SQLite task registry (the graph checkpoints live in a separate database)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

_init_lock = threading.Lock()
_initialized: set[str] = set()

SCHEMA = """
CREATE TABLE IF NOT EXISTS validations (
    task_id TEXT NOT NULL,
    identity TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY(task_id, identity)
);
CREATE TABLE IF NOT EXISTS project_queue (
    project_id TEXT PRIMARY KEY,
    queue_enabled INTEGER NOT NULL DEFAULT 1,
    max_parallel INTEGER NOT NULL DEFAULT 2 CHECK(max_parallel BETWEEN 1 AND 4)
);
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
CREATE TABLE IF NOT EXISTS task_followups (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 1,
    severity TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    backlog_task_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS task_followups_task ON task_followups(task_id, created_at);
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
CREATE INDEX IF NOT EXISTS tasks_updated_time ON tasks(julianday(updated_at));
"""

# Columns added after v0.3; existing databases are migrated on connect.
EXTRA_COLUMNS = {
    "train_state": "TEXT",
    "train_id": "TEXT",
    "train_head": "TEXT",
    "rebase_target": "TEXT",
    "rebase_pending": "INTEGER DEFAULT 0",
    "rebase_state": "TEXT",
    "priority": "INTEGER",
    "depends_on": "TEXT",
    "estimate": "TEXT",
    "target_date": "TEXT",
    "acceptance": "TEXT",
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
FIELDS += ("priority", "depends_on", "estimate", "target_date", "acceptance")
FIELDS += ("rebase_pending", "rebase_state", "rebase_target")
FIELDS += ("reviewer", "reviewer_model")  # automatic routing picks them when the task starts
FIELDS += ("train_state", "train_id", "train_head")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    if "max_parallel" not in {r[1] for r in conn.execute("PRAGMA table_info(project_queue)")}:
        try:
            conn.execute("ALTER TABLE project_queue ADD COLUMN max_parallel INTEGER NOT NULL DEFAULT 2")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise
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
    path = str(config.db_path().resolve())
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=ON")
        # Initialize every feature before exposing the connection, so reads never
        # need lazy DDL or migrations. Publish the guard only after commit.
        with _init_lock:
            if path not in _initialized:
                from . import chat, context, coord, objectives, projects, work

                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(SCHEMA + work.SCHEMA + context.SCHEMA + coord.SCHEMA + chat.SCHEMA)
                _migrate(conn)
                work._migrate(conn)
                projects._init(conn)
                objectives._init(conn)
                objectives._backfill(conn)
                conn.commit()
                _initialized.add(path)
        yield conn
        conn.commit()
    finally:
        conn.close()


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def create(**row) -> None:
    row.setdefault("status", "queued")
    row["created_at"] = row["updated_at"] = _now()
    assign_priority = row["status"] in ("backlog", "ready") and row.get("priority") is None
    if assign_priority:
        from . import projects
        project = projects.for_repo(row["repo"])
        repo_keys = {projects.repo_key(r) for r in (project["repos"] if project else [row["repo"]])}
    with connect() as conn:
        if assign_priority:
            conn.execute("BEGIN IMMEDIATE")
            row["priority"] = max((r["priority"] for r in conn.execute("SELECT repo, priority FROM tasks WHERE priority IS NOT NULL")
                                   if projects.repo_key(r["repo"]) in repo_keys), default=0) + 1
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        conn.execute(f"INSERT INTO tasks ({cols}) VALUES ({marks})", tuple(row.values()))


def update(task_id: str, **fields) -> None:
    unknown = set(fields) - set(FIELDS)
    if unknown:
        raise ValueError(f"Cannot update fields: {unknown}")
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", (*fields.values(), task_id))
        if fields.get("status") == "merged":
            from . import objectives
            objectives.tick_criterion(task_id, conn=conn)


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


def all_tasks(limit: int = 50, *, include_pending: bool = False) -> list[sqlite3.Row]:
    with connect() as conn:
        if include_pending:
            return conn.execute("SELECT * FROM tasks WHERE status IN ('backlog','ready') OR id IN "
                                "(SELECT id FROM tasks ORDER BY created_at DESC LIMIT ?) ORDER BY created_at DESC", (limit,)).fetchall()
        return conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()


def tasks_since(since: str) -> list[sqlite3.Row]:
    """Read changed tasks without the full-list history limit."""
    with connect() as conn:
        return conn.execute(
            "SELECT * FROM tasks WHERE julianday(updated_at) > julianday(?) ORDER BY created_at DESC",
            (since,),
        ).fetchall()


def queue_enabled(project_id: str, enabled: bool | None = None) -> bool:
    with connect() as conn:
        if enabled is not None:
            if type(enabled) is not bool:
                raise ValueError("queue_enabled must be a boolean")
            conn.execute("INSERT INTO project_queue (project_id, queue_enabled) VALUES (?, ?) ON CONFLICT(project_id) "
                         "DO UPDATE SET queue_enabled=excluded.queue_enabled", (project_id, int(enabled)))
        row = conn.execute("SELECT queue_enabled FROM project_queue WHERE project_id=?", (project_id,)).fetchone()
        return bool(row[0]) if row else True


def max_parallel(project_id: str, value: int | None = None) -> int:
    if value is not None and (type(value) is not int or not 1 <= value <= 4):
        raise ValueError("max_parallel must be an integer between 1 and 4")
    with connect() as conn:
        if value is not None:
            conn.execute("INSERT INTO project_queue (project_id, queue_enabled, max_parallel) VALUES (?, 1, ?) "
                         "ON CONFLICT(project_id) DO UPDATE SET max_parallel=excluded.max_parallel", (project_id, value))
        row = conn.execute("SELECT max_parallel FROM project_queue WHERE project_id=?", (project_id,)).fetchone()
        return row[0] if row else 2


def reorder(task_id: str, repos: list[str], body: dict) -> None:
    """Reorder pending tasks atomically, including equal or missing priorities."""
    from .projects import repo_key
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        keys = {repo_key(r) for r in repos}
        rows = [r for r in conn.execute("SELECT * FROM tasks WHERE status IN ('backlog','ready') "
                                       "ORDER BY priority IS NULL, priority, created_at, id")
                if repo_key(r["repo"]) in keys]
        ids = [r["id"] for r in rows]
        if task_id not in ids:
            raise ValueError("Only backlog or ready tasks can be reordered")
        if "before" in body:
            before = body["before"]
            if before not in ids or before == task_id:
                raise ValueError("before must name another pending task in the same project")
            ids.remove(task_id)
            ids.insert(ids.index(before), task_id)
            for priority, item_id in enumerate(ids, 1):
                conn.execute("UPDATE tasks SET priority=?, updated_at=? WHERE id=?", (priority, _now(), item_id))
        elif type(body.get("priority")) is int:
            conn.execute("UPDATE tasks SET priority=?, updated_at=? WHERE id=?", (body["priority"], _now(), task_id))
        else:
            raise ValueError("Provide before or an integer priority")


def add_followups(task_id: str, round_: int, findings: list[dict]) -> list[dict]:
    """Persist P2/P3 follow-up suggestions for a task, deduplicating by severity and text."""
    if not findings:
        return []
    now = _now()
    created = []
    with connect() as conn:
        existing = {
            (r["severity"], r["text"].strip().lower())
            for r in conn.execute("SELECT severity, text FROM task_followups WHERE task_id=?", (task_id,))
        }
        for item in findings:
            severity = (item.get("severity") or "").strip().upper()
            text = (item.get("text") or "").strip()
            if severity not in ("P2", "P3") or not text:
                continue
            key = (severity, text.lower())
            if key in existing:
                continue
            existing.add(key)
            fid = new_id()
            conn.execute(
                "INSERT INTO task_followups (id, task_id, round, severity, text, status, backlog_task_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'open', NULL, ?, ?)",
                (fid, task_id, int(round_ or 1), severity, text, now, now),
            )
            created.append({
                "id": fid, "task_id": task_id, "round": int(round_ or 1),
                "severity": severity, "text": text, "status": "open",
                "backlog_task_id": None, "created_at": now, "updated_at": now,
            })
    return created


def followups(task_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM task_followups WHERE task_id=? ORDER BY severity, created_at, id",
            (task_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_followup(followup_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM task_followups WHERE id = ? OR id LIKE ?",
            (followup_id, f"{followup_id}%"),
        ).fetchone()
    return dict(row) if row else None


def update_followup(followup_id: str, **fields) -> dict:
    allowed = {"status", "backlog_task_id"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Cannot update followup fields: {unknown}")
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE task_followups SET {assignments} WHERE id = ?", (*fields.values(), followup_id))
        row = conn.execute("SELECT * FROM task_followups WHERE id = ?", (followup_id,)).fetchone()
    return dict(row)
