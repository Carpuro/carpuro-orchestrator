"""Persistent project settings, shared by repositories and objectives."""

from __future__ import annotations

import json
import ntpath

from . import store, work

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, repos TEXT NOT NULL,
    check_cmd TEXT NOT NULL DEFAULT '', roles TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
"""


def repo_key(repo: str) -> str:
    return ntpath.normcase(ntpath.normpath(repo))


def _decode(row) -> dict:
    data = dict(row)
    for key in ("repos", "roles"):
        data[key] = json.loads(data[key])
    return data


def _init(conn) -> None:
    conn.executescript(work.SCHEMA + SCHEMA)
    work._migrate(conn)


def _seed(conn) -> None:
    known = {repo_key(r) for row in conn.execute("SELECT repos FROM projects") for r in json.loads(row[0])}
    rows = conn.execute("SELECT repo, options FROM tasks ORDER BY created_at DESC").fetchall()
    rows = [(r["repo"], r["options"]) for r in rows]
    rows += [(r[0], None) for r in conn.execute("SELECT repo FROM work ORDER BY created_at DESC")]
    for repo, options in rows:
        if not repo or repo_key(repo) in known:
            continue
        try:
            check = json.loads(options or "{}").get("check_cmd", "")
        except (ValueError, AttributeError):
            check = ""
        conn.execute("INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?)",
                     (store.new_id(), ntpath.basename(repo.rstrip("/\\")), json.dumps([repo]),
                      check or "", "{}", store._now()))
        known.add(repo_key(repo))


def all_projects() -> list[dict]:
    with store.connect() as conn:
        _init(conn)
        conn.execute("BEGIN IMMEDIATE")
        _seed(conn)
        return [_decode(r) for r in conn.execute("SELECT * FROM projects ORDER BY name, id")]


def get(project_id: str) -> dict | None:
    return next((p for p in all_projects() if p["id"] == project_id), None)


def for_repo(repo: str) -> dict | None:
    return next((p for p in all_projects() if any(repo_key(r) == repo_key(repo) for r in p["repos"])), None)


def update(project_id: str, body: dict) -> dict:
    """Edit reusable settings without changing repository ownership or project identity."""
    unknown = set(body) - {"name", "check_cmd", "roles"}
    if unknown:
        raise ValueError(f"Unknown project settings: {sorted(unknown)}")
    with store.connect() as conn:
        _init(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            raise ValueError("Project not found")
        data = {**_decode(row), **body}
        if not isinstance(data["name"], str) or not data["name"].strip():
            raise ValueError("Project name is required")
        if not isinstance(data["check_cmd"], str) or not isinstance(data["roles"], dict):
            raise ValueError("Invalid project settings")
        conn.execute("UPDATE projects SET name=?, check_cmd=?, roles=? WHERE id=?",
                     (data["name"].strip(), data["check_cmd"], json.dumps(data["roles"]), project_id))
        return _decode(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())


def create(name: str, repos: list, check_cmd: str = "", roles: dict | None = None) -> dict:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Project name is required")
    if not isinstance(repos, list) or not repos or any(not isinstance(r, str) or not r.strip() for r in repos):
        raise ValueError("Project repos must be a nonempty list of paths")
    if not isinstance(check_cmd, str) or (roles is not None and not isinstance(roles, dict)):
        raise ValueError("Invalid project settings")
    repos = list({repo_key(r): r.strip() for r in repos}.values())
    project_id = store.new_id()
    with store.connect() as conn:
        _init(conn)
        conn.execute("BEGIN IMMEDIATE")
        known = {repo_key(r) for row in conn.execute("SELECT repos FROM projects") for r in json.loads(row[0])}
        if any(repo_key(r) in known for r in repos):
            raise ValueError("Repository already belongs to a project")
        conn.execute("INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?)",
                     (project_id, name.strip(), json.dumps(repos), check_cmd, json.dumps(roles or {}), store._now()))
    return get(project_id)
