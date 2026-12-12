"""Free queue planning and deferred Git maintenance for isolated task branches."""

from __future__ import annotations

import re
import threading
from pathlib import Path

from . import coord, gitops, operations, projects, store, trail, usage, work

BUSY = {"queued", "preparing", "working", "committing", "checking", "reviewing",
        "auto-resolving", "merging", "awaiting_approval"}
CLOSED = {"merged", "rejected", "discarded", "cancelled", "no_changes"}
_maintenance = threading.RLock()


def title(row) -> str:
    return row["title"] or row["task"].splitlines()[0]


def quota_wait(row) -> str:
    # Review availability is resolved by review(), after the worker finishes.
    for name, model in ((row["agent"], row["model"]),):
        if not name:
            continue
        st = usage.status(name, model=model) if model else usage.status(name)
        if st["level"] in ("reserve", "limited"):
            if name == "antigravity":
                pool = usage.antigravity_pool(model)
                label = f"Antigravity {pool} pool" if pool else "Antigravity quota"
                if st["level"] == "limited":
                    reset = (st.get("limited") or {}).get("until")
                    reason = "limit reached"
                else:
                    # Every window in reserve must reset before the pool is usable.
                    threshold = 100 - usage.policy()["reserve_percent"]
                    reset = max((w["resets_at"] for w in st["windows"]
                                 if w["used"] >= threshold and w.get("resets_at")), default=None)
                    reason = "in reserve"
                until = f" until {usage._local_hhmm(reset)}" if reset else ""
                return f"waiting: {label} {reason}{until}"
            return f"waiting: {name.capitalize()} quota"
    return ""


def predicted(row) -> list[str]:
    """Read only the manifest, then add claims belonging to this task (not agent)."""
    text = row["task"]
    match = re.search(r"(?im)^\s*(?:#+\s*)?CONTEXT MANIFEST[^\n]*", text)
    files = set()
    if match:
        section = text[match.start():]
        section = re.split(r"(?im)\n\s*(?:#+\s+|(?:DO|RULES|TESTS|TASK|ACCEPTANCE|REQUIREMENTS)\b\s*:?(?:\s*\n|\s+\d))", section, maxsplit=1)[0]
        files.update(re.findall(r"(?<![\w./])(?:[\w*?.-]+[/\\])*[\w*?.-]+\.(?:py|js|html|css)\b", section))
        files.update(re.findall(r"\b(?:src|tests)[/\\][\w*?./\\-]+", section))
    for claim in coord.active_claims(row["repo"]):
        if claim["work_id"] in (row["id"], f"task:{row['id']}"):
            files.add(claim["path"])
    if row["status"] not in ("ready", "backlog"):
        files.update(work.touched(dict(row)))
    return sorted({f.replace("\\", "/").rstrip(".,;") for f in files})


def files_unknown(row, files) -> bool:
    # Claims and observed edits cannot establish the scope of an unmanifested task.
    return not files or not re.search(r"(?im)^\s*(?:#+\s*)?CONTEXT MANIFEST\b", row["task"])


def plan(row, rows, *, active_ids=(), predictions=None) -> dict:
    # A list response visits the same busy worktrees for every open task.
    # Share observations only within that response; the next poll reads fresh edits.
    if predictions is None:
        predictions = {}

    def files_for(item):
        if item["id"] not in predictions:
            predictions[item["id"]] = predicted(item)
        return predictions[item["id"]]

    files = files_for(row)
    unknown = files_unknown(row, files)
    overlaps = []
    for other in rows:
        if (other["id"] == row["id"] or (other["status"] not in BUSY and other["id"] not in active_ids)
                or projects.repo_key(other["repo"]) != projects.repo_key(row["repo"])):
            continue
        other_files = files_for(other)
        shared = sorted({a for a in files for b in other_files if coord._overlaps(a, b)})
        other_unknown = files_unknown(other, other_files)
        if shared or unknown or other_unknown:
            overlaps.append({"id": other["id"], "title": title(other), "files": shared,
                             "files_unknown": bool(unknown or other_unknown)})
    waiting = quota_wait(row) if row["status"] == "ready" else ""
    # Isolated worktrees can run together; overlaps only inform merge planning.
    return {"predicted_files": files, "files_unknown": unknown, "may_conflict": overlaps,
            "queue_waiting": waiting}


def after_merge(repo: str, task_id: str = "") -> None:
    """Coalesce requests only. A completed merge never runs another task's suite."""
    with gitops._repo_lock(Path(repo)):
        _mark_updates(repo, task_id)


def _mark_updates(repo: str, task_id: str) -> None:
    for row in store.all_tasks(-1):
        if (row["id"] == task_id or row["status"] in CLOSED | {"ready", "backlog"}
                or projects.repo_key(row["repo"]) != projects.repo_key(repo)):
            continue
        try:
            target = gitops.git("rev-parse", row["base"], cwd=Path(repo)).strip()
            with store.connect() as conn:
                changed = conn.execute(
                    "UPDATE tasks SET rebase_pending=1, rebase_target=?, updated_at=? "
                    "WHERE id=? AND (rebase_target IS NULL OR rebase_target != ?)",
                    (target, store._now(), row["id"], target)).rowcount
            if changed:
                trail.safe_add(f"task:{row['id']}", "orchestrator", "rebase",
                               "Update deferred until task is idle",
                               data={"reason": "base advanced after merge", "target": target, "merged_task": task_id})
        except (gitops.GitError, OSError) as exc:
            store.update(row["id"], rebase_pending=1)
            trail.safe_add(f"task:{row['id']}", "orchestrator", "rebase", "Update deferred", str(exc))


def rebase_pending(*, repo: str | None = None, task_id: str | None = None, idle: bool = False, schedule=None) -> None:
    """Rebase only idle worktrees. Never stash or rewrite a live worker's edits."""
    with _maintenance:
        for row in store.all_tasks(-1):
            if (row["train_state"] in ("queued", "testing") or not row["rebase_pending"] or row["status"] in CLOSED
                    or (task_id and row["id"] != task_id)
                    or (repo and projects.repo_key(row["repo"]) != projects.repo_key(repo))):
                continue
            if row["status"] not in {"awaiting_approval", "failed", "error", "merge_failed"}:
                continue
            wt = Path(row["worktree"])
            if not (wt / ".git").exists():
                continue
            # A pending merge belongs to a previous recovery. Preserve it for the owner.
            if gitops.git("status", "--porcelain", cwd=wt).strip():
                continue
            if gitops.current_branch(wt) != row["branch"]:
                continue
            if not gitops.has_commits_since(wt, row["base"]):
                continue
            from . import graph
            try:
                if schedule:
                    schedule(row["id"], _recover_pending, row["id"])
                else:
                    graph.recover(row["id"], "rebase", automatic=True)
            except operations.Busy:
                continue
            except (gitops.GitError, OSError, ValueError) as exc:
                trail.safe_add(f"task:{row['id']}", "orchestrator", "rebase",
                               "Update needs owner", str(exc))


def _recover_pending(task_id):
    from . import graph
    try:
        graph.recover(task_id, "rebase", automatic=True)
    except operations.Busy:
        pass  # persisted request remains for the next tick
