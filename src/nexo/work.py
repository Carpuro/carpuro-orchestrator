"""Agent work registry: every agent (Nexo tasks *and* interactive sessions such as
Claude Code or Codex in a terminal) works in its own git worktree, never in the
main checkout. The registry is the shared board of who is working on what.

- start(): create a worktree + branch nexo/<agent>/<slug> and record the intent.
- items(): active work with the files each worktree touches (read from git).
- conflicts(): files touched by more than one active worktree (incl. running tasks).
- submit() / merge() / abandon(): the single path back to the base branch, with
  the owner's approval in the dashboard.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from . import config, gitops, store

SCHEMA = """
CREATE TABLE IF NOT EXISTS work (
    id          TEXT PRIMARY KEY,
    agent       TEXT NOT NULL,
    repo        TEXT NOT NULL,
    base        TEXT NOT NULL,
    branch      TEXT NOT NULL,
    worktree    TEXT NOT NULL,
    intent      TEXT NOT NULL,
    status      TEXT NOT NULL,          -- active | submitted | merged | abandoned
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""
OPEN = ("active", "submitted")
AGENT_RE = re.compile(r"^[a-z][a-z0-9-]{1,24}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:40].rstrip("-") or "work"


def _rows(sql: str, args=()) -> list[dict]:
    with store.connect() as conn:
        conn.executescript(SCHEMA)
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _exec(sql: str, args=()) -> None:
    with store.connect() as conn:
        conn.executescript(SCHEMA)
        conn.execute(sql, args)


def get(work_id: str) -> dict | None:
    rows = _rows("SELECT * FROM work WHERE id = ? OR id LIKE ?", (work_id, f"{work_id}%"))
    return rows[0] if rows else None


def for_path(path: str | Path) -> dict | None:
    """The open work item whose worktree contains `path` (lets agents omit the id)."""
    target = str(Path(path).resolve()).lower()
    for item in _rows("SELECT * FROM work WHERE status IN ('active', 'submitted')"):
        root = str(Path(item["worktree"]).resolve()).lower()
        if target == root or target.startswith(root + "\\") or target.startswith(root + "/"):
            return item
    return None


def start(repo: str | Path, agent: str, intent: str, base: str | None = None) -> dict:
    agent = agent.strip().lower()
    if not AGENT_RE.match(agent):
        raise ValueError("Agent: lowercase letters, digits and - (e.g. claude, codex, kimi)")
    if not intent.strip():
        raise ValueError("Say what you are about to do (the intent)")
    repo = gitops.repo_root(Path(repo))
    base = base or gitops.current_branch(repo)
    gitops.git("rev-parse", "--verify", base, cwd=repo)
    work_id = store.new_id()
    branch = f"nexo/{agent}/{_slug(intent)}-{work_id[:4]}"
    worktree = config.worktrees_dir() / f"{repo.name}-{agent}-{work_id}"
    gitops.create_worktree(repo, worktree, branch, base)
    now = _now()
    _exec("INSERT INTO work (id, agent, repo, base, branch, worktree, intent, status, created_at, updated_at) "
          "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
          (work_id, agent, str(repo), base, branch, str(worktree), intent.strip()[:300], now, now))
    return get(work_id)


def touched(item: dict) -> list[str]:
    """Files changed in the worktree: committed on the branch plus uncommitted."""
    wt = Path(item["worktree"])
    if not wt.exists():
        return []
    files: set[str] = set()
    try:
        files.update(gitops.git("diff", "--name-only", f"{item['base']}...HEAD", cwd=wt).split())
        for line in gitops.git("status", "--porcelain", "--untracked-files=all", cwd=wt).splitlines():
            path = line[3:].strip()
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            if path:
                files.add(path.strip('"'))
    except gitops.GitError:
        pass
    return sorted(f for f in files if "__pycache__" not in f and not f.endswith(".pyc"))


def _task_items(repo: str | None) -> list[dict]:
    """Running Nexo tasks also hold worktrees; include them in conflict checks."""
    rows = store.all_tasks(200)
    out = []
    for t in rows:
        if t["status"] in ("merged", "rejected", "no_changes", "failed", "error"):
            continue
        if repo and str(Path(t["repo"])).lower() != str(Path(repo)).lower():
            continue
        out.append({"id": f"task:{t['id']}", "agent": t["agent"], "repo": t["repo"], "base": t["base"],
                    "branch": t["branch"], "worktree": t["worktree"], "intent": t["title"] or t["task"].strip().splitlines()[0],
                    "status": "task:" + t["status"]})
    return out


def items(repo: str | None = None, include_closed: bool = False) -> list[dict]:
    sql = "SELECT * FROM work" + ("" if include_closed else " WHERE status IN ('active', 'submitted')")
    rows = _rows(sql + " ORDER BY updated_at DESC")
    if repo:
        rows = [r for r in rows if str(Path(r["repo"])).lower() == str(Path(repo)).lower()]
    result = []
    for r in rows:
        files = touched(r) if r["status"] in OPEN else []
        result.append({**r, "files": files, "exists": Path(r["worktree"]).exists()})
    _attach_conflicts(result, repo)
    return result


def _attach_conflicts(rows: list[dict], repo: str | None) -> None:
    peers = [r for r in rows if r["status"] in OPEN] + [
        {**t, "files": touched(t)} for t in _task_items(repo)]
    for r in rows:
        r["conflicts"] = []
        if r["status"] not in OPEN:
            continue
        mine = set(r["files"])
        for other in peers:
            if other["id"] == r["id"] or str(Path(other["repo"])).lower() != str(Path(r["repo"])).lower():
                continue
            shared = sorted(mine & set(other["files"]))
            if shared:
                r["conflicts"].append({"with": other["id"], "agent": other["agent"], "intent": other["intent"], "files": shared})


def conflicts(repo: str | None = None) -> list[dict]:
    return [{"id": r["id"], "agent": r["agent"], "conflicts": r["conflicts"]} for r in items(repo) if r["conflicts"]]


def _set(work_id: str, status: str, note: str | None = None) -> None:
    _exec("UPDATE work SET status = ?, note = COALESCE(?, note), updated_at = ? WHERE id = ?", (status, note, _now(), work_id))


def touch(work_id: str) -> None:
    _exec("UPDATE work SET updated_at = ? WHERE id = ?", (_now(), work_id))


def submit(work_id: str, note: str = "") -> dict:
    """Mark work as ready for the owner's review. Everything must be committed."""
    item = _require(work_id, ("active",))
    wt = Path(item["worktree"])
    if gitops.git("status", "--porcelain", "--untracked-files=no", cwd=wt).strip():
        raise ValueError("Commit your changes in the worktree before submitting")
    if not gitops.has_commits_since(wt, item["base"]):
        raise ValueError("Nothing to submit: no commits on the branch yet")
    _set(item["id"], "submitted", note.strip()[:500] or None)
    return get(item["id"])


def merge(work_id: str) -> dict:
    """Merge submitted work into its base branch (owner action from the dashboard/CLI)."""
    item = _require(work_id, ("submitted",))
    repo = Path(item["repo"])
    blocker = gitops.merge_blockers(repo, item["base"])
    if blocker:
        raise ValueError(f"Cannot merge yet: {blocker}")
    gitops.merge(repo, item["branch"], f"Merge {item['agent']} work {item['id']}: {item['intent'][:60]}")
    gitops.remove_worktree(repo, Path(item["worktree"]))
    gitops.delete_branch(repo, item["branch"])
    _set(item["id"], "merged")
    return get(item["id"])


def abandon(work_id: str) -> dict:
    """Drop the worktree and branch (their changes are discarded)."""
    item = _require(work_id, OPEN)
    repo = Path(item["repo"])
    gitops.remove_worktree(repo, Path(item["worktree"]))
    try:
        gitops.delete_branch(repo, item["branch"])
    except gitops.GitError:
        pass
    _set(item["id"], "abandoned")
    return get(item["id"])


def reopen(work_id: str) -> dict:
    """Send submitted work back to active (the agent keeps working)."""
    item = _require(work_id, ("submitted",))
    _set(item["id"], "active")
    return get(item["id"])


def _require(work_id: str, statuses: tuple) -> dict:
    item = get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    if item["status"] not in statuses:
        raise ValueError(f"Work {item['id']} is '{item['status']}'")
    return item
