"""Project objectives and live progress across tasks and interactive work."""

from __future__ import annotations

import json
from datetime import date

from . import projects, store

SCHEMA = """
CREATE TABLE IF NOT EXISTS objectives (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '', criteria TEXT NOT NULL DEFAULT '[]',
    target_date TEXT, status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""
FIELDS = {"project_id", "title", "why", "criteria", "target_date", "status"}


def _init(conn) -> None:
    conn.executescript(SCHEMA)


def tick_criterion(task_id: str, *, conn=None) -> None:
    """Persist a merged task's criterion in the same transaction as its status."""
    if conn is None:
        with store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            tick_criterion(task_id, conn=conn)
        return
    task = conn.execute("SELECT objective_id, options FROM tasks WHERE id=? AND status='merged'", (task_id,)).fetchone()
    if not task or not task["objective_id"]:
        return
    index = json.loads(task["options"] or "{}").get("criterion_index")
    if type(index) is not int:
        return
    row = conn.execute("SELECT criteria FROM objectives WHERE id=?", (task["objective_id"],)).fetchone()
    if not row:
        return
    criteria = json.loads(row["criteria"])
    if 0 <= index < len(criteria) and not criteria[index]["met"]:
        criteria[index]["met"] = True
        conn.execute("UPDATE objectives SET criteria=?, updated_at=? WHERE id=?",
                     (json.dumps(criteria), store._now(), task["objective_id"]))


def _backfill(conn) -> None:
    """Repair criteria from older versions once when this database opens."""
    conn.execute("BEGIN IMMEDIATE")
    for row in conn.execute("SELECT id FROM tasks WHERE status='merged' AND objective_id IS NOT NULL").fetchall():
        tick_criterion(row["id"], conn=conn)


def _detail(conn, row) -> dict:
    data = dict(row)
    data["criteria"] = json.loads(data["criteria"])
    data["tasks"] = [dict(r) for r in conn.execute("SELECT * FROM tasks WHERE objective_id = ?", (data["id"],))]
    for task in data["tasks"]:
        options = json.loads(task["options"] or "{}")
        task["criterion_index"] = options.get("criterion_index")
    data["work"] = [dict(r) for r in conn.execute("SELECT id, intent, repo, status FROM work WHERE objective_id = ?", (data["id"],))]
    items = data["tasks"] + data["work"]
    done = sum(r["status"] in ("merged", "done", "no_changes") for r in items)
    met = sum(c["met"] for c in data["criteria"])
    data["progress"] = {"done": done, "total": len(items), "ratio": done / len(items) if items else 0,
                        "criteria_met": met, "criteria_total": len(data["criteria"])}
    return data


def all_objectives() -> list[dict]:
    with store.connect() as conn:
        return [_detail(conn, r) for r in conn.execute("SELECT * FROM objectives ORDER BY created_at, id")]


def get(objective_id: str) -> dict | None:
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM objectives WHERE id = ?", (objective_id,)).fetchone()
        return _detail(conn, row) if row else None


def validate_repo(objective_id: str, repo: str) -> None:
    objective = get(objective_id)
    if not objective:
        raise ValueError("Objective not found")
    project = projects.get(objective["project_id"])
    if not project or projects.repo_key(repo) not in {projects.repo_key(r) for r in project["repos"]}:
        raise ValueError("Item repository does not belong to the objective's project")


def save(body: dict, objective_id: str | None = None) -> dict:
    old = get(objective_id) if objective_id else None
    if objective_id and not old:
        raise ValueError("Objective not found")
    unknown = set(body) - FIELDS - {"link_tasks", "unlink_tasks", "link_work", "unlink_work"}
    if unknown:
        raise ValueError(f"Unknown objective fields: {sorted(unknown)}")
    data = {"project_id": "", "title": "", "why": "", "criteria": [], "target_date": None, "status": "active", **(old or {})}
    data.update({k: v for k, v in body.items() if k in FIELDS})
    project = projects.get(data["project_id"])
    if not project:
        raise ValueError("Project not found")
    if not isinstance(data["title"], str) or not data["title"].strip():
        raise ValueError("Objective title is required")
    if not isinstance(data["why"], str) or data["status"] not in ("active", "done", "dropped"):
        raise ValueError("Invalid objective why or status")
    criteria = data["criteria"]
    if not isinstance(criteria, list) or any(not isinstance(c, dict) or not isinstance(c.get("text"), str)
            or not c["text"].strip() or type(c.get("met")) is not bool for c in criteria):
        raise ValueError("Criteria must be a list of {text, met} objects")
    if data["target_date"]:
        try:
            date.fromisoformat(data["target_date"])
        except (ValueError, TypeError):
            raise ValueError("Target date must use YYYY-MM-DD") from None
    objective_id = objective_id or store.new_id()
    repos = {projects.repo_key(r) for r in project["repos"]}
    with store.connect() as conn:
        # Validate all links before changing anything; the entire edit is atomic.
        conn.execute("BEGIN IMMEDIATE")
        for table in ("tasks", "work"):
            for action in ("link", "unlink"):
                ids = body.get(f"{action}_{table}", [])
                if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
                    raise ValueError("Links must be lists of item ids")
                for item_id in ids:
                    item = conn.execute(f"SELECT repo FROM {table} WHERE id = ?", (item_id,)).fetchone()
                    if not item:
                        raise ValueError(f"Unknown {table} item: {item_id}")
                    if action == "link" and projects.repo_key(item["repo"]) not in repos:
                        raise ValueError("Item repository does not belong to the objective's project")
            for item in conn.execute(f"SELECT repo FROM {table} WHERE objective_id = ?", (objective_id,)):
                if projects.repo_key(item["repo"]) not in repos:
                    raise ValueError("Unlink existing items before changing project")
        now = store._now()
        values = (data["project_id"], data["title"].strip(), data["why"], json.dumps(criteria),
                  data["target_date"] or None, data["status"])
        if old:
            conn.execute("UPDATE objectives SET project_id=?, title=?, why=?, criteria=?, target_date=?, status=?, updated_at=? WHERE id=?",
                         (*values, now, objective_id))
        else:
            conn.execute("INSERT INTO objectives VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (objective_id, *values, now, now))
        for table in ("tasks", "work"):
            for item_id in body.get(f"link_{table}", []):
                conn.execute(f"UPDATE {table} SET objective_id=?, updated_at=? WHERE id=? AND objective_id IS NOT ?",
                             (objective_id, now, item_id, objective_id))
            for item_id in body.get(f"unlink_{table}", []):
                conn.execute(f"UPDATE {table} SET objective_id=NULL, updated_at=? WHERE id=? AND objective_id=?", (now, item_id, objective_id))
    return get(objective_id)
