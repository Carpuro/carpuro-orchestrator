"""Free queue planning and deferred Git maintenance for isolated task branches."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from . import coord, gitops, projects, store, trail, usage, work

BUSY = {"queued", "preparing", "working", "committing", "checking", "reviewing",
        "auto-resolving", "merging", "awaiting_approval"}
CLOSED = {"merged", "rejected", "discarded", "cancelled", "no_changes"}
_maintenance = threading.RLock()


def title(row) -> str:
    return row["title"] or row["task"].splitlines()[0]


def quota_wait(row) -> str:
    for name, model in ((row["agent"], row["model"]), (row["reviewer"], row["reviewer_model"])):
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


def plan(row, rows, *, active_ids=()) -> dict:
    files = predicted(row)
    unknown = files_unknown(row, files)
    overlaps = []
    for other in rows:
        if (other["id"] == row["id"] or (other["status"] not in BUSY and other["id"] not in active_ids)
                or projects.repo_key(other["repo"]) != projects.repo_key(row["repo"])):
            continue
        other_files = predicted(other)
        shared = sorted({a for a in files for b in other_files if coord._overlaps(a, b)})
        other_unknown = files_unknown(other, other_files)
        if shared or unknown or other_unknown:
            overlaps.append({"id": other["id"], "title": title(other), "files": shared,
                             "files_unknown": bool(unknown or other_unknown)})
    waiting = quota_wait(row) if row["status"] == "ready" else ""
    if row["status"] == "ready" and not waiting and overlaps:
        hit = overlaps[0]
        if hit["files_unknown"]:
            waiting = f"waiting: files unknown; run alone with {hit['title']}"
        else:
            names = ", ".join(Path(f).name for f in hit["files"])
            waiting = f"waiting: shares {names} with {hit['title']}"
    return {"predicted_files": files, "files_unknown": unknown, "may_conflict": overlaps,
            "queue_waiting": waiting}


def after_merge(repo: str, task_id: str = "") -> None:
    """Persist maintenance before attempting it; active workers finish first."""
    with _maintenance:
        for row in store.all_tasks(-1):
            if (row["id"] != task_id and row["status"] not in CLOSED | {"ready", "backlog"}
                    and projects.repo_key(row["repo"]) == projects.repo_key(repo)):
                store.update(row["id"], rebase_pending=1)
        try:
            rebase_pending(repo=repo)
        except (gitops.GitError, OSError) as exc:
            # The merge already succeeded. Keep the persisted request for retry.
            trail.safe_add(f"task:{task_id}" if task_id else str(repo), "orchestrator", "rebase",
                           "Rebase maintenance deferred", str(exc))


def rebase_pending(*, repo: str | None = None, task_id: str | None = None, idle: bool = False) -> None:
    """Rebase only idle worktrees. Never stash or rewrite a live worker's edits."""
    with _maintenance:
        for row in store.all_tasks(-1):
            if (not row["rebase_pending"] or row["status"] in CLOSED
                    or (task_id and row["id"] != task_id)
                    or (repo and projects.repo_key(row["repo"]) != projects.repo_key(repo))):
                continue
            if row["status"] not in {"awaiting_approval", "failed", "error", "merge_failed"} and not idle:
                continue
            wt = Path(row["worktree"])
            if not (wt / ".git").exists():
                continue
            with gitops._repo_lock(Path(row["repo"])):
                # Leave user/worker edits alone; retry at the next safe boundary.
                if gitops.git("status", "--porcelain", cwd=wt).strip():
                    continue
                if gitops.current_branch(wt) != row["branch"]:
                    continue
                try:
                    gitops.git("rebase", row["base"], cwd=wt)
                except gitops.GitError as exc:
                    files = gitops.git("diff", "--name-only", "--diff-filter=U", cwd=wt).splitlines()
                    # A failed preflight has no rebase to abort.
                    rebasing = any((wt / gitops.git("rev-parse", "--git-path", name, cwd=wt).strip()).exists()
                                   for name in ("rebase-merge", "rebase-apply"))
                    if rebasing:
                        gitops.git("rebase", "--abort", cwd=wt)
                    store.update(row["id"], rebase_pending=0, rebase_state="needs conflict resolution",
                                 status="merge_failed", merge_conflicts=json.dumps(files),
                                 note=f"needs conflict resolution: {', '.join(files) or str(exc)}")
                    trail.safe_add(f"task:{row['id']}", "orchestrator", "rebase", "needs conflict resolution", str(exc))
                else:
                    store.update(row["id"], rebase_pending=0, rebase_state="rebased", merge_conflicts="[]")
                    trail.safe_add(f"task:{row['id']}", "orchestrator", "rebase", f"Rebased onto {row['base']}")
