"""Persistent project settings, shared by repositories and objectives."""

from __future__ import annotations

import json
import ntpath
import sqlite3

from . import store, work

SEVERITIES = ("P0", "P1", "P2", "P3")
DEFAULT_AUTO_FIX = ["P0", "P1"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, repos TEXT NOT NULL,
    check_cmd TEXT NOT NULL DEFAULT '', roles TEXT NOT NULL DEFAULT '{}',
    review_auto_fix TEXT NOT NULL DEFAULT '["P0","P1"]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_tombstones (
    repo TEXT PRIMARY KEY, project_id TEXT NOT NULL
);
"""


def _normalize_severities(value) -> list[str]:
    if value is None:
        return list(DEFAULT_AUTO_FIX)
    if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
        raise ValueError("review_auto_fix must be a list of severities (P0-P3)")
    normalized = []
    for item in value:
        sev = item.strip().upper()
        if sev not in SEVERITIES:
            raise ValueError(f"Unknown severity '{item}' (expected P0, P1, P2, or P3)")
        if sev not in normalized:
            normalized.append(sev)
    return sorted(normalized, key=SEVERITIES.index)


def repo_key(repo: str) -> str:
    return ntpath.normcase(ntpath.normpath(repo))


def _decode(row) -> dict:
    data = dict(row)
    for key in ("repos", "roles"):
        data[key] = json.loads(data[key])
    data["archived"] = bool(data["archived"])
    raw_fix = data.get("review_auto_fix")
    try:
        parsed = json.loads(raw_fix) if raw_fix else list(DEFAULT_AUTO_FIX)
        data["review_auto_fix"] = _normalize_severities(parsed)
    except (ValueError, TypeError):
        data["review_auto_fix"] = list(DEFAULT_AUTO_FIX)
    return data


def _init(conn) -> None:
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
    for name, col_def in (
        ("archived", "INTEGER NOT NULL DEFAULT 0"),
        ("review_auto_fix", "TEXT NOT NULL DEFAULT '[\"P0\",\"P1\"]'"),
    ):
        if name not in cols:
            try:
                conn.execute(f"ALTER TABLE projects ADD COLUMN {name} {col_def}")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc):
                    raise


def _seed_candidates(conn) -> list[tuple[str, str | None]]:
    """Find unregistered repositories without acquiring a write lock."""
    known = {repo_key(r) for row in conn.execute("SELECT repos FROM projects") for r in json.loads(row[0])}
    known.update(r[0] for r in conn.execute("SELECT repo FROM project_tombstones"))
    rows = conn.execute("SELECT repo, options FROM tasks ORDER BY created_at DESC").fetchall()
    rows = [(r["repo"], r["options"]) for r in rows]
    rows += [(r[0], None) for r in conn.execute("SELECT repo FROM work ORDER BY created_at DESC")]
    candidates = []
    for repo, options in rows:
        if not repo or repo_key(repo) in known:
            continue
        candidates.append((repo, options))
        known.add(repo_key(repo))
    return candidates


def _seed(conn) -> None:
    for repo, options in _seed_candidates(conn):
        try:
            check = json.loads(options or "{}").get("check_cmd", "")
        except (ValueError, AttributeError):
            check = ""
        conn.execute("INSERT INTO projects (id, name, repos, check_cmd, roles, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                     (store.new_id(), ntpath.basename(repo.rstrip("/\\")), json.dumps([repo]),
                      check or "", "{}", store._now()))


def all_projects(*, include_archived: bool = False) -> list[dict]:
    with store.connect() as conn:
        if _seed_candidates(conn):
            conn.execute("BEGIN IMMEDIATE")
            # Recheck ownership and tombstones after waiting for other writers.
            _seed(conn)
        return [_decode(r) for r in conn.execute("SELECT * FROM projects "
                + ("" if include_archived else "WHERE archived=0 ") + "ORDER BY name, id")]


def get(project_id: str) -> dict | None:
    return next((p for p in all_projects(include_archived=True) if p["id"] == project_id), None)


def for_repo(repo: str) -> dict | None:
    return next((p for p in all_projects(include_archived=True) if any(repo_key(r) == repo_key(repo) for r in p["repos"])), None)


def auto_fix_severities(repo: str) -> list[str]:
    project = for_repo(repo)
    return list(project["review_auto_fix"]) if project else list(DEFAULT_AUTO_FIX)


def update(project_id: str, body: dict) -> dict:
    """Edit reusable settings without changing repository ownership or project identity."""
    unknown = set(body) - {"name", "check_cmd", "roles", "review_auto_fix"}
    if unknown:
        raise ValueError(f"Unknown project settings: {sorted(unknown)}")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            raise ValueError("Project not found")
        data = {**_decode(row), **body}
        if not isinstance(data["name"], str) or not data["name"].strip():
            raise ValueError("Project name is required")
        if not isinstance(data["check_cmd"], str) or not isinstance(data["roles"], dict):
            raise ValueError("Invalid project settings")
        review_auto_fix = _normalize_severities(data.get("review_auto_fix"))
        conn.execute("UPDATE projects SET name=?, check_cmd=?, roles=?, review_auto_fix=? WHERE id=?",
                     (data["name"].strip(), data["check_cmd"], json.dumps(data["roles"]),
                      json.dumps(review_auto_fix), project_id))
        return _decode(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())


def create(name: str, repos: list, check_cmd: str = "", roles: dict | None = None,
           review_auto_fix: list[str] | None = None) -> dict:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Project name is required")
    if not isinstance(repos, list) or not repos or any(not isinstance(r, str) or not r.strip() for r in repos):
        raise ValueError("Project repos must be a nonempty list of paths")
    if not isinstance(check_cmd, str) or (roles is not None and not isinstance(roles, dict)):
        raise ValueError("Invalid project settings")
    auto_fix = _normalize_severities(review_auto_fix)
    repos = list({repo_key(r): r.strip() for r in repos}.values())
    project_id = store.new_id()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        known = {repo_key(r) for row in conn.execute("SELECT repos FROM projects") for r in json.loads(row[0])}
        if any(repo_key(r) in known for r in repos):
            raise ValueError("Repository already belongs to a project")
        conn.execute(
            "INSERT INTO projects (id, name, repos, check_cmd, roles, review_auto_fix, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (project_id, name.strip(), json.dumps(repos), check_cmd, json.dumps(roles or {}),
             json.dumps(auto_fix), store._now()),
        )
        conn.executemany("DELETE FROM project_tombstones WHERE repo=?", [(repo_key(r),) for r in repos])
    return get(project_id)


def lifecycle(project_id: str, action: str) -> dict:
    """Archive, restore or delete dashboard metadata; never touch files or task history."""
    if action not in ("archive", "restore", "delete"):
        raise ValueError("Unknown project action")
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            raise ValueError("Project not found")
        data = _decode(row)
        repos = {repo_key(r) for r in data["repos"]}
        if action == "delete":
            reasons = []
            for table, closed in (("tasks", {"merged", "rejected", "cancelled", "no_changes", "done", "discarded"}),
                                  ("work", set(work.CLOSED))):
                count = sum(repo_key(r["repo"]) in repos and r["status"] not in closed
                            for r in conn.execute(f"SELECT repo, status FROM {table}"))
                if count:
                    reasons.append(f"{count} open {table} items")
            count = conn.execute("SELECT COUNT(*) FROM objectives WHERE project_id=? AND status='active'", (project_id,)).fetchone()[0]
            if count:
                reasons.append(f"{count} active objectives")
            if reasons:
                raise ValueError("Cannot delete project: " + ", ".join(reasons) + ". Archive project instead.")
            for table in ("tasks", "work"):
                conn.execute(f"UPDATE {table} SET objective_id=NULL WHERE objective_id IN "
                             "(SELECT id FROM objectives WHERE project_id=?)", (project_id,))
            conn.execute("DELETE FROM objectives WHERE project_id=?", (project_id,))
            conn.execute("DELETE FROM project_queue WHERE project_id=?", (project_id,))
            conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
        else:
            conn.execute("UPDATE projects SET archived=? WHERE id=?", (int(action == "archive"), project_id))
        if action == "restore":
            conn.execute("DELETE FROM project_tombstones WHERE project_id=?", (project_id,))
        else:
            conn.executemany("INSERT OR REPLACE INTO project_tombstones VALUES (?, ?)",
                             [(r, project_id) for r in repos])
        return {**data, "archived": action == "archive", "deleted": action == "delete"}
