"""Merge readiness for agent work: a live checklist before the owner clicks Merge.

Like Conductor's Checks tab or Vibe Kanban's merge/rebase controls, Nexo shows
*before* merging whether the work can land:

- everything committed (uncommitted edits would be lost when the worktree goes)
- the main checkout is on the base branch and clean
- how far the branch is behind the base (suggest a rebase)
- predicted conflicts, from a dry-run merge (`git merge-tree --write-tree`)
  that touches no files
- already merged (then Merge only closes the item)

Actions: rebase the worktree onto the base (aborted cleanly on conflicts) and
ask the worker agent to fix a problem through a Nexo message.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import coord, gitops, work
from .proc import HIDDEN

_cache: dict[str, dict] = {}


def _git_ok(*args: str, cwd: Path) -> tuple[bool, str]:
    try:
        return True, gitops.git(*args, cwd=cwd)
    except gitops.GitError as exc:
        return False, str(exc)


def _head(ref: str, cwd: Path) -> str:
    return gitops.git("rev-parse", ref, cwd=cwd).strip()


def predict_conflicts(repo: Path, base: str, branch: str) -> list[str]:
    """Files that would conflict if `branch` were merged into `base` (no files touched).

    `git merge-tree --write-tree` exits 0 for a clean merge; on conflicts it exits 1
    and prints the resulting tree id followed by one conflicted path per line.
    """
    proc = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", base, branch],
                          cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", **HIDDEN)
    if proc.returncode == 0:
        return []
    if proc.returncode != 1:
        raise gitops.GitError(f"git merge-tree failed: {proc.stderr.strip()}")
    lines = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
    return sorted(set(lines[1:])) or ["(unknown files)"]


def readiness(work_id: str) -> dict:
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    return item_readiness(item)


def item_readiness(item: dict, *, task: bool = False) -> dict:
    """Use the same live Git checklist for agent work and Nexo tasks."""
    repo, wt = Path(item["repo"]), Path(item["worktree"])
    checks: list[dict] = []

    def add(key, state, label, detail="", action=None):
        checks.append({"key": key, "state": state, "label": label, "detail": detail, "action": action})

    if item["status"] not in (("awaiting_approval", "merge_failed", "error", "failed") if task else ("active", "submitted")):
        return {"id": item["id"], "status": item["status"], "ready": False, "already_merged": item["status"] == "merged",
                "checks": [], "summary": f"Work is {item['status']}"}

    if work.base_missing(item):
        # Stacked work whose base branch was merged and deleted: point it back at the repo's branch.
        target = gitops.current_branch(repo)
        add("base_missing", "fail", f"Base branch {item['base']} no longer exists",
            f"It was probably merged and deleted. Re-target this work to {target}.", "retarget")
        return {"id": item["id"], "status": item["status"], "ready": False, "already_merged": False, "checks": checks,
                "summary": "Base branch missing", "suggested_base": target}

    if task:
        add("base_exists", "ok", f"Base branch {item['base']} exists")

    merged = work._already_merged(repo, item["branch"], item["base"]) if hasattr(work, "_already_merged") else False
    if merged:
        add("merged", "ok", f"Already in {item['base']}", "Merge only closes this item and cleans up.")
        return {"id": item["id"], "status": item["status"], "ready": True, "already_merged": True, "checks": checks,
                "summary": f"Already in {item['base']}: Close it"}

    if not wt.exists():
        add("worktree", "fail", "Worktree folder is missing", item["worktree"])
    else:
        dirty = [l for l in gitops.git("status", "--porcelain", "--untracked-files=all", cwd=wt).splitlines()
                 if "__pycache__" not in l]
        if dirty:
            add("committed", "fail", f"{len(dirty)} uncommitted file{'s' if len(dirty) != 1 else ''}",
                "They would be lost when the worktree is removed. Ask the agent to commit them.", "ask_commit")
        else:
            add("committed", "ok", "Everything committed")
        commits = int(gitops.git("rev-list", "--count", f"{item['base']}..{item['branch']}", cwd=repo).strip() or 0)
        if commits:
            add("commits", "ok", f"{commits} commit{'s' if commits != 1 else ''} to merge")
        else:
            add("commits", "fail", "No commits on the branch yet", "Nothing to merge.")

    blocker = gitops.merge_blockers(repo, item["base"])
    if blocker:
        add("base", "fail", "Main checkout is not ready", blocker)
    else:
        add("base", "ok", f"{item['base']} checked out and clean")

    behind = int(gitops.git("rev-list", "--count", f"{item['branch']}..{item['base']}", cwd=repo).strip() or 0)
    conflicts = predict_conflicts(repo, item["base"], item["branch"])
    if conflicts:
        add("conflicts", "fail", f"Conflicts predicted in {len(conflicts)} file{'s' if len(conflicts) != 1 else ''}",
            ", ".join(conflicts), "rebase")
    else:
        add("conflicts", "ok", "No conflicts with " + item["base"])
    if behind:
        add("behind", "fail" if task or conflicts else "warn", f"Behind {item['base']} by {behind} commit{'s' if behind != 1 else ''}",
            "Rebase to test it against the latest code.", "rebase")
    elif task:
        add("behind", "ok", f"Up to date with {item['base']}")

    if not task and item["status"] != "submitted":
        add("submitted", "warn", "Not submitted yet", "The agent is still working; merge when it submits.")

    if task:
        status = item.get("check_status")
        add("checks", "fail" if status == "failed" else "ok" if status == "passed" else "warn",
            "Checks: " + (status or "not configured"))
    fails = [c for c in checks if c["state"] == "fail"]
    warns = [c for c in checks if c["state"] == "warn"]
    ready = not fails and (task or item["status"] == "submitted")
    summary = ("Ready to merge" if ready and not warns else "Ready (with warnings)" if ready
               else f"{len(fails)} blocker{'s' if len(fails) != 1 else ''}" if fails else "Waiting for submit")
    return {"id": item["id"], "status": item["status"], "ready": ready, "already_merged": False, "checks": checks,
            "summary": summary, "conflicts": conflicts, "behind": behind}


def cached_readiness(item: dict) -> dict:
    """Readiness for the board, recomputed only when the branch or base moves."""
    repo = Path(item["repo"])
    try:
        key = f"{_head(item['branch'], repo)}:{_head(item['base'], repo)}:{item['status']}:{len(item.get('files') or [])}"
    except gitops.GitError:
        return {"ready": False, "summary": "branch missing", "checks": []}
    hit = _cache.get(item["id"])
    if hit and hit["key"] == key:
        return hit["value"]
    value = readiness(item["id"])
    _cache[item["id"]] = {"key": key, "value": value}
    return value


def rebase(work_id: str) -> dict:
    """Rebase the worktree onto its base. On conflicts, abort and report the files."""
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    wt = Path(item["worktree"])
    if gitops.git("status", "--porcelain", "--untracked-files=no", cwd=wt).strip():
        raise ValueError("Commit the worktree's changes before rebasing")
    ok, out = _git_ok("rebase", item["base"], cwd=wt)
    if ok:
        _cache.pop(item["id"], None)
        return {"ok": True, "message": f"Rebased onto {item['base']}"}
    files = [l[3:].strip() for l in gitops.git("status", "--porcelain", cwd=wt).splitlines() if l[:2] in ("UU", "AA", "DU", "UD")]
    _git_ok("rebase", "--abort", cwd=wt)
    _cache.pop(item["id"], None)
    return {"ok": False, "conflicts": files, "message": "Rebase stopped on conflicts and was undone. Ask the agent to resolve them."}


ASK_TEMPLATES = {
    "rebase": "Your work '{intent}' conflicts with {base} ({detail}). Please rebase onto {base} in your worktree, resolve the conflicts, run the checks and submit again.",
    "ask_commit": "Your work '{intent}' has uncommitted changes. Please commit (or discard) them in your worktree and submit again.",
}


def retarget(work_id: str, base: str | None = None) -> dict:
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    target = base or gitops.current_branch(Path(item["repo"]))
    work.retarget(item["id"], target)
    _cache.pop(item["id"], None)
    return {"ok": True, "message": f"Base is now {target}"}


def ask_agent(work_id: str, problem: str, detail: str = "") -> dict:
    """Send the worker a Nexo message asking it to fix a merge blocker."""
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    template = ASK_TEMPLATES.get(problem)
    if not template:
        raise ValueError(f"Unknown problem '{problem}'")
    body = template.format(intent=item["intent"], base=item["base"], detail=detail or "see Nexo")
    if item["status"] == "submitted":
        work.reopen(item["id"])
    return coord.post(item["repo"], "owner", body, item["agent"], "note", item["id"])
