"""Owner-approved, Git-only batch integration. No worker or reviewer calls."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import uuid

from . import config, gitops, operations, queueing, store, trail
from .proc import check as run_check


def _event(row, state, body="", **fields):
    store.update(row["id"], train_state=state, **fields)
    trail.safe_add(f"task:{row['id']}", "orchestrator", "merge_train",
                   f"Merge train: {state}", body, {"train_id": fields.get("train_id", row.get("train_id")), "state": state})


def add(task_id):
    with operations.task(task_id):
        row = dict(store.get(task_id) or {})
        if row.get("train_state") == "queued":
            return row
        if row.get("status") not in ("awaiting_approval", "approved"):
            raise ValueError("Only approved or awaiting approval tasks can join the merge train")
        wt = Path(row["worktree"])
        if gitops.git("status", "--porcelain", cwd=wt).strip():
            raise ValueError("Commit or resolve the task worktree before adding it")
        if gitops.current_branch(wt) != row["branch"]:
            raise ValueError("Task worktree is on another branch")
        _event(row, "queued", "Approved by owner for batch integration", status="train_queued", train_id=None,
               train_head=gitops.git("rev-parse", "HEAD", cwd=wt).strip())
        return dict(store.get(task_id))


def _check_commands(rows):
    # Different task commands are distinct required checks; shared commands run once.
    commands = list(dict.fromkeys(command for row in rows
                                 if isinstance(command := store.options(row).get("check_cmd"), str)
                                 and command.strip()))
    if not commands:
        raise ValueError("Configure a full batch check command (check_cmd) before running the merge train")
    return commands


def _reset_integration(wt, head):
    # Only used on the train's disposable integration worktree. Task worktrees
    # and the owner's checkout must never have their generated files removed.
    gitops.git("reset", "--hard", head, cwd=wt)
    gitops.git("clean", "-ffd", "-x", cwd=wt)


def _check(wt, rows, train_id, *, commands=None):
    commands = _check_commands(rows) if commands is None else commands
    if not commands:
        raise ValueError("A full batch check command is required")
    for command in commands:
        before = gitops.git("rev-parse", "HEAD", cwd=wt).strip()
        try:
            result = run_check(command, cwd=str(wt), timeout=max(
                (store.options(r).get("timeout_min") or 30) * 60 for r in rows),
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                receipt_path=config.logs_dir(rows[0]["id"]) / f"train-{train_id}-{uuid.uuid4().hex[:8]}.process.json")
            output = (result.stdout or "") + (result.stderr or "")
            ok = result.returncode == 0
        except (OSError, subprocess.TimeoutExpired) as exc:
            ok, output = False, str(exc)
        ok = ok and before == gitops.git("rev-parse", "HEAD", cwd=wt).strip()
        ok = ok and not gitops.git("status", "--porcelain", "--untracked-files=no", cwd=wt).strip()
        # Both red and green checks can leave untracked/ignored output. Restore
        # the candidate before prefix checks or reintegration of later tasks.
        _reset_integration(wt, before)
        for row in rows:
            log = config.logs_dir(row["id"]) / f"train-{train_id}-{uuid.uuid4().hex[:8]}.log"
            log.write_text(f"$ {command}\n{output}\nPassed: {ok}\n", encoding="utf-8")
            trail.safe_add(f"task:{row['id']}", "checks", "check", "Merge train checks " + ("passed" if ok else "failed"),
                           output[-12000:], {"train_id": train_id, "log": log.name, "command": command, "ok": ok})
        if not ok:
            return False
    return True


def _integrate(wt, row):
    prior = gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    try:
        files = gitops.prepare_task_merge(wt, row["train_head"])
        gitops.resolve_additions(wt, files)
        files = gitops.unresolved_markers(wt)
        if files:
            raise gitops.MergeError("needs conflict resolution: " + ", ".join(files), files)
        gitops.commit_all(wt, f"Merge train task {row['id']}")
        return gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    except gitops.GitError:
        if gitops.merge_pending(wt):
            gitops.abort_merge(wt)
        _reset_integration(wt, prior)
        raise


def _eject_conflict(row, exc):
    _event(row, "ejected", str(exc), status="merge_failed", note=str(exc),
           rebase_state="needs conflict resolution", merge_conflicts=json.dumps(getattr(exc, "conflicts", [])))


def run(repo, base="main"):
    repo = Path(repo).resolve()
    with operations.lock(f"merge-train:{str(repo).casefold()}:{base}"), ExitStack() as stack:
        rows = [dict(r) for r in store.all_tasks(-1) if r["train_state"] in ("queued", "testing")
                and r["status"] in ("train_queued", "train_testing")
                and Path(r["repo"]).resolve() == repo and r["base"] == base]
        # Addition events retain FIFO order even when timestamps share a second.
        with store.connect() as conn:
            order = {r["task_id"]: r["position"] for r in conn.execute(
                "SELECT task_id, MAX(rowid) AS position FROM task_events WHERE kind='merge_train' GROUP BY task_id")}
        rows.sort(key=lambda r: order.get(r["id"], 0))
        for row in rows:
            stack.enter_context(operations.task(row["id"]))
        if not rows:
            return
        # Keep the batch's required commands even if their originating task is
        # ejected, so recovery can never pass without running the full checks.
        commands = _check_commands(rows)
        train_id = uuid.uuid4().hex[:12]
        branch = f"nexo/train/{train_id}"
        wt = config.home() / f"merge-train-{train_id}"
        with gitops._repo_lock(repo):
            blocker = gitops.merge_blockers(repo, base)
            if blocker:
                raise ValueError(blocker)
            origin = gitops.git("rev-parse", base, cwd=repo).strip()
            gitops.create_worktree(repo, wt, branch, origin)
        accepted = []
        try:
            for row in rows:
                row["train_id"] = train_id
                if gitops.git("rev-parse", row["branch"], cwd=repo).strip() != row["train_head"]:
                    _event(row, "ejected", "Task changed after approval; add it again to approve the new commits.",
                           status="awaiting_approval", note="Task changed after merge train approval", train_id=train_id)
                    continue
                _event(row, "testing", status="train_testing", train_id=train_id)
                try:
                    accepted.append((row, _integrate(wt, row)))
                except gitops.GitError as exc:
                    _eject_conflict(row, exc)
            # Remove the last addition and retest prefixes until the first bad
            # addition is isolated. Restore later additions and continue.
            while accepted:
                removed = []
                while accepted and not _check(wt, [r for r, _ in accepted], train_id, commands=commands):
                    removed.append(accepted.pop())
                    _reset_integration(wt, accepted[-1][1] if accepted else origin)
                if not removed:
                    break
                culprit, _ = removed.pop()
                _event(culprit, "ejected", "Batch checks failed when this task was added; see train check logs.",
                       status="awaiting_approval", check_status="failed", note="Merge train checks failed; see train logs")
                for row, _ in reversed(removed):
                    try:
                        accepted.append((row, _integrate(wt, row)))
                    except gitops.GitError as exc:
                        _eject_conflict(row, exc)
                if not removed:
                    break  # the surviving prefix has already passed
            if accepted:
                with gitops._repo_lock(repo):
                    blocker = gitops.merge_blockers(repo, base)
                    if blocker or gitops.git("rev-parse", base, cwd=repo).strip() != origin:
                        raise ValueError(blocker or "Base advanced during train checks; run the train again")
                    gitops.git("merge", "--ff-only", branch, cwd=repo)
                    for row, _ in accepted:
                        _event(row, "merged", status="merged", check_status="passed", note=None,
                               finished_at=store._now(), rebase_pending=0, merge_conflicts="[]")
                queueing.after_merge(str(repo))
        except Exception as exc:
            for row in rows:
                if store.get(row["id"])["train_state"] == "testing":
                    _event(row, "queued", str(exc), status="train_queued", note=str(exc))
            raise
        finally:
            gitops.cleanup_worktree(repo, wt, branch)
