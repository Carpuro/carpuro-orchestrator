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

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import config, gitops, store
from . import runtime, settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS work (
    id          TEXT PRIMARY KEY,
    agent       TEXT NOT NULL,
    repo        TEXT NOT NULL,
    base        TEXT NOT NULL,
    branch      TEXT NOT NULL,
    worktree    TEXT NOT NULL,
    intent      TEXT NOT NULL,
    status      TEXT NOT NULL,          -- active | submitted | paused | merged | abandoned | archived | superseded | reassigned
    note        TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""
OPEN = ("active", "submitted", "paused")
CLOSED = ("merged", "abandoned", "archived", "superseded", "reassigned")
EXTRA_COLUMNS = {"objective_id": "TEXT"}
AGENT_RE = re.compile(r"^[a-z][a-z0-9-]{1,24}$")
_reassign_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:40].rstrip("-") or "work"


def _rows(sql: str, args=()) -> list[dict]:
    with store.connect() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _exec(sql: str, args=()) -> None:
    with store.connect() as conn:
        conn.execute(sql, args)


def _migrate(conn) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(work)")}
    for name, kind in EXTRA_COLUMNS.items():
        if name not in existing:
            try:
                conn.execute(f"ALTER TABLE work ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError as exc:
                # Concurrent dashboard requests can both observe the old schema.
                if "duplicate column name" not in str(exc):
                    raise


def get(work_id: str) -> dict | None:
    rows = _rows("SELECT * FROM work WHERE id = ? OR id LIKE ?", (work_id, f"{work_id}%"))
    return rows[0] if rows else None


def for_path(path: str | Path) -> dict | None:
    """The open work item whose worktree contains `path` (lets agents omit the id)."""
    target = str(Path(path).resolve()).lower()
    for item in _rows("SELECT * FROM work WHERE status IN ('active', 'submitted', 'paused')"):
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
    except (gitops.GitError, OSError):
        pass
    return sorted(f for f in files if "__pycache__" not in f and not f.endswith(".pyc"))


def classify(last: datetime, now: datetime, *, handoff_pending: bool = False, missing: bool = False) -> dict:
    """Pure classification with an explicit clock for predictable owner settings."""
    minutes = max(0, int((now - last).total_seconds() // 60))
    limits = settings.load()
    if missing or handoff_pending or minutes >= limits["orphaned_minutes"]:
        state = "orphaned"
        reason = ("Worktree is missing" if missing else "Handoff has not been picked up" if handoff_pending
                  else f"No activity for {minutes} min")
    elif minutes >= limits["stalled_minutes"]:
        state, reason = "stalled", f"No activity for {minutes} min"
    elif minutes >= limits["idle_minutes"]:
        state, reason = "idle", f"No activity for {minutes} min"
    else:
        state, reason = "editing", f"Activity {minutes} min ago"
    return {"classification": state, "reason": reason, "idle_minutes": minutes}


def activity(item: dict, now: datetime | None = None) -> dict:
    """What a worker is doing right now, read from its worktree.

    Commits on its branch, per-file +/- lines (committed and uncommitted), the
    number of uncommitted files, and when it last changed something, which gives
    a live state and reason using the owner's idle/stalled/orphaned thresholds.
    """
    wt = Path(item["worktree"])
    out = {"commits": [], "numstat": [], "uncommitted": 0, "last_change": None, "state": item["status"]}
    try:
        log = gitops.git("log", f"{item['base']}..HEAD", "--format=%h%x09%cI%x09%s", "-n", "15", cwd=wt)
        out["commits"] = [dict(zip(("hash", "at", "subject"), line.split("\t", 2))) for line in log.splitlines() if line]
        stats: dict[str, list[int]] = {}
        for rev in (f"{item['base']}...HEAD", None):
            args = ["diff", "--numstat"] + ([rev] if rev else [])
            for line in gitops.git(*args, cwd=wt).splitlines():
                parts = line.split("\t")
                if len(parts) == 3 and "__pycache__" not in parts[2]:
                    added = int(parts[0]) if parts[0].isdigit() else 0
                    removed = int(parts[1]) if parts[1].isdigit() else 0
                    total = stats.setdefault(parts[2], [0, 0])
                    total[0] += added
                    total[1] += removed
        out["numstat"] = [{"file": f, "added": a, "removed": r} for f, (a, r) in sorted(stats.items())]
        status = gitops.git("status", "--porcelain", "--untracked-files=all", cwd=wt).splitlines()
        out["uncommitted"] = len([l for l in status if "__pycache__" not in l])
    except (gitops.GitError, OSError):
        pass
    # Last change: newest of the last commit and any modified file in the worktree.
    stamps = [datetime.fromisoformat(item[k]).astimezone(timezone.utc)
              for k in ("created_at", "updated_at") if item.get(k)]
    if out["commits"]:
        stamps.append(datetime.fromisoformat(out["commits"][0]["at"]).astimezone(timezone.utc))
    for f in item.get("files") or []:
        try:
            stamps.append(datetime.fromtimestamp((wt / f).stat().st_mtime, timezone.utc))
        except OSError:
            pass
    from . import coord
    messages = coord._rows("SELECT * FROM messages WHERE work_id = ? ORDER BY created_at DESC, rowid DESC", (item["id"],))
    for message in messages:
        stamps.append(datetime.fromisoformat(message["created_at"]).astimezone(timezone.utc))
    handoff = next((m for m in messages if m["kind"] == "handoff"), None)
    pending = bool(handoff and not any(a != handoff["sender"] for a in json.loads(handoff["read_by"]))
                   and not any(m["sender"] != handoff["sender"] and m["created_at"] >= handoff["created_at"] for m in messages)
                   and item.get("updated_at", "") <= handoff["created_at"])
    if stamps:
        last = max(stamps)
        if handoff and (last - datetime.fromisoformat(handoff["created_at"]).astimezone(timezone.utc)).total_seconds() >= 1:
            pending = False
        out["last_change"] = last.isoformat(timespec="seconds")
        out.update(classify(last, now or datetime.now(timezone.utc), handoff_pending=pending, missing=not (wt / ".git").exists()))
        if item["status"] == "active":
            out["state"] = out["classification"]
    elif item["status"] == "active":
        out["state"] = "starting"
    if item["status"] == "submitted":
        out["state"] = "ready to merge"
    if item["status"] == "paused":
        out["state"] = "paused"
    return out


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
    sql = "SELECT * FROM work" + ("" if include_closed else " WHERE status IN ('active', 'submitted', 'paused')")
    rows = _rows(sql + " ORDER BY updated_at DESC")
    if repo:
        rows = [r for r in rows if str(Path(r["repo"])).lower() == str(Path(repo)).lower()]
    result = []
    for r in rows:
        files = touched(r) if r["status"] in OPEN else []
        entry = {**r, "files": files, "exists": (Path(r["worktree"]) / ".git").exists(), "kind": "work"}
        if r["status"] in OPEN:
            entry["activity"] = activity(entry)
            entry["superseded_by"] = superseded_candidates(r)
        result.append(entry)
    _attach_conflicts(result, repo)
    return result


def workers(repo: str | None = None) -> dict:
    """Every worker in one list: agent worktrees plus running Nexo tasks, with a summary."""
    rows = items(repo)
    for t in _task_items(repo):
        t["files"] = touched(t)
        t["kind"] = "task"
        t["activity"] = {"state": t["status"].replace("task:", "").replace("_", " "), "commits": [], "numstat": [],
                         "uncommitted": 0, "last_change": None}
        rows.append(t)
    _attach_conflicts(rows, repo)
    states = [r["activity"]["state"] for r in rows]
    summary = {
        "total": len(rows),
        "working": sum(1 for s in states if s in ("editing", "starting") or s.startswith("working") or s in ("reviewing", "checking", "queued")),
        "idle": sum(1 for s in states if s.startswith("idle")),
        "stalled": sum(1 for s in states if s == "stalled"),
        "orphaned": sum(1 for s in states if s == "orphaned"),
        "ready": sum(1 for s in states if s in ("ready to merge", "awaiting approval")),
        "overlaps": sum(1 for r in rows if r["conflicts"]),
    }
    return {"summary": summary, "workers": rows}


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
    runtime.require_current()
    item = _require(work_id, ("submitted",))
    repo = Path(item["repo"])
    if not _already_merged(repo, item["branch"], item["base"]):
        blocker = gitops.merge_blockers(repo, item["base"])
        if blocker:
            raise ValueError(f"Cannot merge yet: {blocker}")
        gitops.merge(repo, item["branch"], f"Merge {item['agent']} work {item['id']}: {item['intent'][:60]}")
    left = gitops.cleanup_worktree(repo, Path(item["worktree"]), item["branch"])
    _set(item["id"], "merged", f"merged; {left}" if left else None)
    from . import queueing
    try:
        queueing.after_merge(str(repo))
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Post-merge maintenance notification failed for %s", work_id)
    _restack(item)
    _release_claims(item)
    return get(item["id"])


def abandon(work_id: str) -> dict:
    """Drop the worktree and branch (their changes are discarded)."""
    item = _require(work_id, OPEN)
    repo = Path(item["repo"])
    left = gitops.cleanup_worktree(repo, Path(item["worktree"]), item["branch"])
    _set(item["id"], "abandoned", f"abandoned; {left}" if left else None)
    _restack(item)
    _release_claims(item)
    return get(item["id"])


def _already_merged(repo: Path, branch: str, base: str) -> bool:
    """True when the branch is already part of base (e.g. a merge whose cleanup was interrupted)."""
    try:
        gitops.git("merge-base", "--is-ancestor", branch, base, cwd=repo)
        return True
    except gitops.GitError:
        return False


def _release_claims(item: dict) -> None:
    from . import coord  # coord imports work; import lazily

    coord.release(item["repo"], item["agent"], work_id=item["id"])


def retarget(work_id: str, base: str) -> dict:
    """Point open work at a different base branch (e.g. after its base was merged)."""
    item = _require(work_id, OPEN)
    gitops.git("rev-parse", "--verify", base, cwd=Path(item["repo"]))
    _exec("UPDATE work SET base = ?, updated_at = ? WHERE id = ?", (base, _now(), item["id"]))
    return get(item["id"])


def _restack(finished: dict) -> None:
    """Work stacked on a finished item's branch moves to that item's own base.

    Without this, stacked work keeps pointing at a branch that was just deleted:
    its diffs come out empty and its merge fails.
    """
    for other in _rows("SELECT * FROM work WHERE status IN ('active', 'submitted', 'paused') AND base = ? AND repo = ?",
                       (finished["branch"], finished["repo"])):
        _exec("UPDATE work SET base = ?, note = COALESCE(note, '') || ?, updated_at = ? WHERE id = ?",
              (finished["base"], f" [base moved to {finished['base']} after {finished['id']} landed]", _now(), other["id"]))


def base_missing(item: dict) -> bool:
    try:
        gitops.git("rev-parse", "--verify", item["base"], cwd=Path(item["repo"]))
        return False
    except gitops.GitError:
        return True


def reopen(work_id: str) -> dict:
    """Send submitted work back to active (the agent keeps working)."""
    item = _require(work_id, ("submitted", "paused"))
    _set(item["id"], "active")
    return get(item["id"])


def _require(work_id: str, statuses: tuple) -> dict:
    item = get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    if item["status"] not in statuses:
        raise ValueError(f"Work {item['id']} is '{item['status']}'")
    return item


def nudge(work_id: str, note: str = "") -> dict:
    from . import coord
    item = _require(work_id, OPEN)
    coord.post(item["repo"], "owner", note or "Please report progress, blockers and next steps for this work.",
               item["agent"], work_id=item["id"])
    return get(item["id"])


def pause(work_id: str) -> dict:
    from . import coord
    item = _require(work_id, OPEN)
    coord.post(item["repo"], "owner", "Pause this work and leave a handoff before continuing.", item["agent"], work_id=item["id"])
    _set(item["id"], "paused")
    _release_claims(item)
    return get(item["id"])


def reassign(work_id: str, agent: str, note: str = "") -> dict:
    """Retire an interactive work item and launch a task on its saved worktree.

    Interactive sessions run outside Nexo and cannot be terminated directly;
    the previous agent is notified via inbox, and any external terminal still
    editing the shared worktree must stop so it does not collide with the task.
    """
    from . import agents, coord, graph, server, trail

    # Serialize duplicate clicks before checking OPEN or creating a task.
    with _reassign_lock, server._active_lock:
        if server._restart_pending:
            raise ValueError("Nexo is restarting")
        item = _require(work_id, OPEN)
        agents.get(agent)
        if agent == item["agent"]:
            raise ValueError("Choose another agent")
        wt = Path(item["worktree"])
        if not (wt / ".git").exists():
            raise ValueError("Worktree is missing; restore it before reassigning")
        if gitops.current_branch(wt) != item["branch"]:
            raise ValueError("Worktree is no longer on the registered branch")
        handoff = (f"Reassigned from {item['agent']} ({item['id']}). Continue on {item['branch']}.\n\n"
                   f"Original intent:\n{item['intent']}\n\nHandoff:\n{item.get('note') or ''}\n{note}")
        task_id = graph.create(handoff, Path(item["repo"]), agent, None, item["base"],
                               title=item["intent"], objective_id=item["objective_id"], work_id=item["id"])
        stop_note = (f"Superseded by task {task_id} ({agent}). External {item['agent']} sessions are only "
                     "notified via inbox; stop any terminal still editing this worktree to avoid collisions.")
        _exec("UPDATE work SET status = 'superseded', objective_id = NULL, note = ?, updated_at = ? WHERE id = ?",
              (f"{stop_note}\n\n{handoff}", _now(), item["id"]))
        _release_claims(item)
        coord.post(item["repo"], "owner",
                   f"Stop this work: superseded by task {task_id} ({agent}) on this worktree; do not edit further.",
                   item["agent"], work_id=item["id"])
        coord.post(item["repo"], "owner", handoff, agent, "handoff", item["id"])
        data = {"work_id": item["id"], "task_id": task_id, "branch": item["branch"], "agent": agent}
        for subject in (f"work:{item['id']}", f"task:{task_id}"):
            trail.safe_add(subject, "owner", "reassigned", "Work reassigned", handoff, data)
        try:
            server._in_background(task_id, graph.execute, task_id)
        except Exception as exc:
            store.update(task_id, status="error", note=f"Could not start reassigned task: {exc}", finished_at=_now())
            trail.safe_add(f"task:{task_id}", "orchestrator", "error", "Reassigned task could not start", str(exc), data)
            raise
        return dict(store.get(task_id))


def archive(work_id: str, *, superseded_by: str | None = None) -> dict:
    item = _require(work_id, OPEN)
    wt, repo = Path(item["worktree"]), Path(item["repo"])
    if (wt / ".git").exists():
        gitops.commit_all(wt, f"Archive work {item['id']}: preserve pending changes")
        gitops.remove_worktree(repo, wt)
    _set(item["id"], "superseded" if superseded_by else "archived",
         f"Superseded by {superseded_by}" if superseded_by else "Archived; branch kept")
    _release_claims(item)
    return get(item["id"])


def superseded_candidates(item: dict) -> list[dict]:
    """Offer closure only for a task that explicitly references or includes this work."""
    candidates = []
    repo = Path(item["repo"])
    containing = set()
    try:
        # Query ancestry once per card, rather than spawning git for every task.
        ahead = gitops.git("rev-list", f"{item['base']}..{item['branch']}", cwd=repo).strip()
        if ahead:
            containing = set(gitops.git("branch", "--contains", item["branch"],
                                       "--format=%(refname:short)", cwd=repo).splitlines())
    except (gitops.GitError, OSError):
        pass
    for row in store.all_tasks(200):
        if row["repo"] != item["repo"] or row["status"] in ("rejected", "no_changes", "failed", "error"):
            continue
        explicit = item["branch"] in row["task"] or bool(re.search(rf"\b{re.escape(item['id'])}\b", row["task"]))
        included = row["branch"] in containing or item["id"] in json.loads(row["superseded_work"] or "[]")
        if explicit or included:
            candidates.append({"id": row["id"], "title": row["title"] or row["task"].splitlines()[0], "status": row["status"]})
    return candidates


def close_superseded(work_id: str, task_id: str) -> dict:
    item = _require(work_id, OPEN)
    if not any(t["id"] == task_id for t in superseded_candidates(item)):
        raise ValueError("Task does not supersede this work item")
    return archive(work_id, superseded_by=task_id)
