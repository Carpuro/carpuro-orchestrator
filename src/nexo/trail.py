"""Persistent task timelines, including best-effort recovery of older task logs."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from . import config, connections, store

ROLES = ("advisor", "planner", "orchestrator", "worker", "checks", "reviewer", "owner")


def _insert(conn, task_id, actor, kind, summary, body="", data=None, agent=None, created_at=None):
    data = data or {}
    event_id = store.new_id()
    # Apply the same secret filtering used by live logs before persisting text.
    values = connections.known_values()
    conn.execute(
        "INSERT INTO task_events (id, task_id, round, actor, kind, summary, body, created_at, agent, data) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (event_id, task_id, int(data.get("round") or 0), actor, kind,
         connections.redact(summary, values), connections.redact(body or "", values),
         created_at or datetime.now(timezone.utc).isoformat(timespec="microseconds"), agent,
         connections.redact(json.dumps(data), values)),
    )
    return event_id


def add(subject, role, kind, title, body="", data=None, agent=None):
    """Keep the Phase 3 recording API while storing task events in the registry."""
    actor = "orchestrator" if role == "system" else role
    if actor not in ROLES:
        raise ValueError(f"Unknown actor '{actor}'")
    task_id = subject.removeprefix("task:")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # A resumed pre-trail task must retain its older evidence before its
        # first new event makes the timeline appear initialized.
        if kind != "created" and not conn.execute(
                "SELECT 1 FROM task_events WHERE task_id=?", (task_id,)).fetchone():
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row:
                _backfill(conn, row)
        return _insert(conn, task_id, actor, kind, title, body, data, agent)


def safe_add(*args, **kwargs):
    # A recording failure should surface rather than silently lose reviewer comments.
    return add(*args, **kwargs)


def _backfill(conn, row):
    """Recover only evidence still available; never invent missing decisions."""
    task_id = row["id"]
    stamp = row["created_at"]
    def record(actor, kind, summary, body="", data=None, agent=None):
        _insert(conn, task_id, actor, kind, summary, body,
                {"backfilled": True, **(data or {})}, agent, stamp)

    # Import the unfinished Phase 3 schema if this database used that branch.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trail'").fetchone():
        old = conn.execute("SELECT * FROM trail WHERE subject=? ORDER BY created_at, rowid", (f"task:{task_id}",)).fetchall()
        if old:
            for event in old:
                _insert(conn, task_id, "orchestrator" if event["role"] == "system" else event["role"],
                        event["kind"], event["title"], event["body"], json.loads(event["data"] or "{}"),
                        event["agent"], event["created_at"])
            return
    record("owner", "created", "Task created (recovered)", row["task"])
    opts = store.options(row)
    if opts.get("planner"):
        record("planner", "plan", f"Planned by {opts['planner']} (recovered)", row["task"])
    log_dir = config.home() / "logs" / task_id
    logs = {}
    if log_dir.exists():
        paths = list(log_dir.glob("*.log"))
        # Latest-round aliases point at an immutable run already present here.
        # Recover each actual run once, without inventing an extra check.
        immutable_rounds = {m[1] for path in paths
                            if (m := re.fullmatch(r"check-(\d+)-[0-9a-f]{12}-[0-9a-f]{8}\.log", path.name))}
        for path in paths:
            alias = re.fullmatch(r"check-(\d+)\.log", path.name)
            if alias and alias[1] in immutable_rounds:
                continue
            match = re.fullmatch(r"(worker|check|review)-(\d+)(?:-[\w-]+)?\.log", path.name)
            if match:
                try:
                    logs.setdefault(int(match[2]), []).append((match[1], path.read_text(encoding="utf-8", errors="replace")))
                except OSError:
                    pass
    for round_ in sorted(logs):
        for role in ("worker", "check", "review"):
            for name, text in logs[round_]:
                if name != role:
                    continue
                data = {"round": round_}
                if role == "review":
                    verdicts = re.findall(r"VERDICT:\s*(APPROVE_WITH_FOLLOWUPS|APPROVE|CHANGES)\b", text, re.I)
                    data["verdict"] = verdicts[-1].upper() if verdicts else "UNKNOWN"
                    record("reviewer", "verdict", f"Review: {data['verdict']} (recovered)", text, data, row["reviewer"])
                elif role == "check":
                    record("checks", "check", f"Checks, round {round_} (recovered)", text, data)
                else:
                    record("worker", "run", f"Worker round {round_} (recovered)", text, data, row["agent"])
    if row["check_status"] and not any(n == "check" for entries in logs.values() for n, _ in entries):
        record("checks", "check", f"Checks {row['check_status']} (recovered)", opts.get("check_cmd", ""), {"round": row["rounds"] or 0})
    if row["verdict"] and not any(n == "review" for entries in logs.values() for n, _ in entries):
        record("reviewer", "verdict", f"Review: {row['verdict']} (recovered)",
               row["note"] or "Full review comments are no longer available.",
               {"round": row["rounds"] or 0, "verdict": row["verdict"]}, row["reviewer"])
    record("orchestrator", "status", f"Status: {row['status']} (recovered)", row["note"] or "", {"round": row["rounds"] or 0})


def events(subject):
    row = store.get(subject.removeprefix("task:"))
    if row is None:
        raise ValueError("Task not found")
    with store.connect() as conn:
        # Serialize lazy backfills, including simultaneous detail/endpoint reads.
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM task_events WHERE task_id=?", (row["id"],)).fetchone():
            _backfill(conn, row)
        rows = conn.execute("SELECT * FROM task_events WHERE task_id=? ORDER BY rowid", (row["id"],)).fetchall()
    values = connections.known_values()
    result = []
    for event in rows:
        item = dict(event)
        item["data"] = json.loads(connections.redact(item["data"] or "{}", values))
        for key in ("summary", "body"):
            item[key] = connections.redact(item[key], values)
        result.append(item)
    return result


def latest(subject, role):
    matches = [e for e in events(subject) if e["actor"] == role]
    return matches[-1] if matches else None
