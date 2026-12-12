"""LangGraph workflow:

prepare -> work -> commit -> checks -> review -> gate -> approval -> merge/discard
                     ^          |                  |
                     |__________| (check failed,   |-> merge (auto-merge when the
                        auto-fix round)               review approves and checks pass)

Each task is one graph thread (thread_id = task id). State is checkpointed to
SQLite, so a task paused at the approval step survives restarts and can be
resumed later from the CLI or the dashboard.
"""

from __future__ import annotations

import json
import ast
import hashlib
import logging
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import agents, availability, config, connections, context, gitops, projects, store, trail, usage
from .proc import HIDDEN, check as run_check
from . import operations, roles, runtime, settings

DEFAULT_MAX_ROUNDS = 3
DEFAULT_TIMEOUT_MIN = 30
MAX_DIFF_CHARS = 60_000
MAX_CHECK_OUTPUT = 6_000
LOGIN_ERROR_NOTE = "login error (not counted in scores)"

WORKER_RULES = """\
Rules:
- Work only inside the current directory (an isolated git worktree).
- Do not commit, push, merge or switch branches; the orchestrator commits for you.
- Do not install global software or change credentials.
- Finish with a short summary: files changed, checks run, open issues.
"""

REVIEW_TEMPLATE = """\
You are reviewing another coding agent's change. Do NOT modify any files.

Task given to the worker:
{task}
{owner_scope}
Diff against {base}:
```diff
{diff}
```
{checks}
Check correctness, scope (only what the task and any owner Revise feedback asked), obvious bugs and missing
pieces. Judge the diff above: untracked caches or build/test artifacts in the
working tree are not part of the change. Everything you need is in the diff
above; do not run commands unless a fact cannot be checked from the diff, and
never modify files. Be concise.

Classify every finding with one of these severities:
- [P0] data loss, security vulnerability, or crash
- [P1] bug in requested behavior or missing requested requirement
- [P2] edge case or minor gap (follow-up, does not block approval)
- [P3] polish, style, or nice-to-have (follow-up, does not block approval)

Format each finding on its own line starting with `- [P0]`, `- [P1]`, `- [P2]`, or `- [P3]`.
Only P0/P1 findings should trigger CHANGES. If only P2/P3 findings remain, use APPROVE_WITH_FOLLOWUPS.

End your answer with exactly one line:
VERDICT: APPROVE
or
VERDICT: APPROVE_WITH_FOLLOWUPS
or
VERDICT: CHANGES
"""

FOLLOWUP_REVIEW_TEMPLATE = """\
You are reviewing round {round} of another coding agent's change. Do NOT modify any files.

Task given to the worker:
{task}
{owner_scope}
Previous findings to verify:
{previous_findings}

Changes since the last review round (delta only):
```diff
{diff}
```
{checks}
For each previous finding, report whether it is FIXED or NOT FIXED, e.g.:
- [P1] [FIXED] <finding>
- [P1] [NOT FIXED] <finding>: <reason>

Only report NEW findings if they are P0 (data loss/security) or P1 (bug in requested behavior).
Do not raise new P2/P3 issues in round 2+.
Everything you need is in the delta above; do not run commands unless a fact cannot be checked from the diff, and
never modify files. Be concise.

End your answer with exactly one line:
VERDICT: APPROVE
or
VERDICT: APPROVE_WITH_FOLLOWUPS
or
VERDICT: CHANGES
"""

VERDICT_RE = re.compile(r"VERDICT:\s*(APPROVE_WITH_FOLLOWUPS|APPROVE|CHANGES)\b", re.IGNORECASE)
FINDING_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+|\d+\.\s+)?(?:\*\*)?\[?(P[0-3])\]?(?:\*\*)?(?:[\s:—-]+|$)(.*)$",
    re.IGNORECASE,
)
STATUS_PREFIX_RE = re.compile(
    r"^(?:\*\*)?\[?(FIXED|NOT[_ ]FIXED)\]?(?:\*\*)?(?:[\s:—-]+|$)(.*)$",
    re.IGNORECASE,
)
STATUS_SUFFIX_RE = re.compile(
    r"^(.*?)[\s:—-]+(?:\*\*)?\[?(FIXED|NOT[_ ]FIXED)\]?(?:\*\*)?\s*$",
    re.IGNORECASE,
)


def parse_findings(text: str) -> list[dict]:
    """Extract structured P0-P3 findings and optional FIXED / NOT FIXED status from review text."""
    findings = []
    for line in (text or "").splitlines():
        m = FINDING_LINE_RE.match(line)
        if not m:
            continue
        severity = m.group(1).upper()
        rest = m.group(2).strip()
        status = "open"
        sm = STATUS_PREFIX_RE.match(rest)
        if sm:
            status = "fixed" if sm.group(1).upper() == "FIXED" else "not_fixed"
            rest = sm.group(2).strip()
        else:
            em = STATUS_SUFFIX_RE.match(rest)
            if em and em.group(1).strip():
                rest = em.group(1).strip()
                status = "fixed" if em.group(2).upper() == "FIXED" else "not_fixed"
        if rest or status != "open":
            findings.append({"severity": severity, "text": rest, "status": status})
    return findings


def parse_review(text: str) -> tuple[str, list[dict]]:
    """Parse verdict and structured findings from a reviewer response."""
    matches = VERDICT_RE.findall(text or "")
    verdict = matches[-1].upper() if matches else "UNKNOWN"
    return verdict, parse_findings(text)


class TaskState(TypedDict, total=False):
    task_id: str
    task: str
    title: str | None
    repo: str
    base: str
    branch: str
    worktree: str
    agent: str
    reviewer: str | None
    model: str | None
    reviewer_model: str | None
    opts: dict
    round: int
    feedback: str
    worker_exit: int
    worker_summary: str
    login_error: bool
    worker_seconds: float
    changed: bool
    diff_stat: str
    check_ok: bool | None
    check_output: str
    review: str
    verdict: str | None
    decision: dict
    auto_resolving: bool
    auto_resolve_attempts: int
    round_base: str
    last_review_head: str
    reviewed_patch: str
    owner_feedback: list[str]
    findings: list[dict]
    blocking_findings: list[dict]
    previous_findings: list[dict]
    merge_unresolved: list[str]
    validation_identity: dict


def _subject(state: TaskState) -> str:
    return f"task:{state['task_id']}"


def _who(name: str | None) -> str:
    return agents.DISPLAY_NAMES.get(name or "", name or "?")


def _title(state: TaskState) -> str:
    return (state.get("title") or state["task"].strip().splitlines()[0])[:60]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log(state: TaskState, name: str) -> Path:
    return config.logs_dir(state["task_id"]) / name


def _opt(state: TaskState, key: str, default=None):
    value = (state.get("opts") or {}).get(key)
    return default if value in (None, "") else value


def _max_rounds(state: TaskState) -> int:
    return max(1, min(10, int(_opt(state, "max_rounds", DEFAULT_MAX_ROUNDS))))


def _timeout(state: TaskState) -> int:
    return int(float(_opt(state, "timeout_min", DEFAULT_TIMEOUT_MIN)) * 60)


def _finish(state: TaskState, status: str, **extra) -> None:
    store.update(state["task_id"], status=status, finished_at=_now(),
                 rounds=state.get("round", 0), worker_seconds=state.get("worker_seconds", 0.0), **extra)
    if not (extra.get("note") or "").startswith("login error"):
        try:
            context.record_outcome(store.get(state["task_id"]))
        except Exception:  # notes are a convenience; never fail a task over them
            pass


def prepare(state: TaskState) -> TaskState:
    row = store.get(state["task_id"])
    if json.loads(row["superseded_work"] or "[]"):
        # Reassignment transfers the existing branch, including uncommitted work.
        # Do not recreate it from base and lose the previous worker's progress.
        wt = Path(state["worktree"])
        if not (wt / ".git").exists() or gitops.current_branch(wt) != state["branch"]:
            raise ValueError("Reassigned worktree is missing or on another branch")
    else:
        gitops.create_worktree(
            Path(state["repo"]), Path(state["worktree"]), state["branch"], state["base"]
        )
    store.update(state["task_id"], status="working")
    return {"round": 0, "feedback": "", "worker_seconds": 0.0}


def work(state: TaskState) -> TaskState:
    operations.assert_no_agent(state["task_id"])
    round_ = state.get("round", 0) + 1
    escalated = _escalate(state, round_)
    if escalated:
        state = {**state, **escalated}
    # Workers from older versions may commit during recovery. Capture HEAD
    # before launching either worker so those commits remain in the round diff.
    round_base = gitops.git("rev-parse", "HEAD", cwd=Path(state["worktree"])).strip()
    prompt = f"Task:\n{state['task']}\n\n{WORKER_RULES}"
    if _opt(state, "context", True):
        block = context.prompt_block(state["repo"], int(_opt(state, "context_budget", context.DEFAULT_BUDGET_TOKENS)))
        if block:
            prompt = f"{block}\n\n---\n\n{prompt}"
            if round_ == 1:
                _log(state, "context.md").write_text(block, encoding="utf-8")
    if _opt(state, "check_cmd"):
        prompt += f"- The orchestrator will verify your change with: {_opt(state, 'check_cmd')}\n"
    if state.get("feedback"):
        prompt += f"\nFeedback on your previous attempt (address it):\n{state['feedback']}\n"
    status = (f"auto-resolving conflicts (round {state['auto_resolve_attempts']})"
              if state.get("auto_resolving") else f"working (round {round_})")
    store.update(state["task_id"], status=status, rounds=round_)
    trail.safe_add(_subject(state), "worker", "started", f"Worker round {round_} started",
                   state.get("feedback", ""), {"round": round_}, state["agent"])
    started = time.monotonic()
    def process_event(event, data):
        trail.safe_add(_subject(state), "worker", "process_" + event,
                       f"Worker process {event}", data={**data, "round": round_}, agent=data.get("agent", state["agent"]))
        if event == "exited":
            store.update(state["task_id"], status="committing")
    result = agents.run(
        agents.get(state["agent"]),
        "worker",
        prompt,
        Path(state["worktree"]),
        _log(state, f"worker-{round_}.log"),
        timeout=_timeout(state),
        opts={"model": state.get("model"), "effort": _opt(state, "effort"),
              "permission": _opt(state, "permission", "edit")},
        # Tools and tokens for the worker only, and only what the task selected.
        access=connections.resolve(state["agent"], state["repo"], _opt(state, "mcp", []), _opt(state, "secrets", [])),
        on_event=process_event,
    )
    _note_worker_result(state, state["agent"], result)
    if result.exit_code != 0 and usage.LIMIT_ERROR.search(result.output) and usage.policy()["fallback"]:
        # Use an explicit Antigravity worker profile for both quota selection and
        # execution. Without one, its CLI default is unknown: check all pools.
        worker_profile = roles.load()["worker"]
        agy_model = worker_profile.get("model") if worker_profile["agent"] == "antigravity" else None
        candidates = [a for a in agents.names() if a != state["agent"]]
        if worker_profile.get("fallback") or agy_model:
            profile = usage.pick_fallback(state["agent"], candidates,
                                          model=agy_model, role="worker", return_profile=True,
                                          current_model=state.get("model"))
        else:
            # Keep the original two-argument picker contract for default routing.
            fallback = usage.pick_fallback(state["agent"], candidates)
            profile = {"agent": fallback, "model": None} if fallback else None
        if profile:
            fallback = profile["agent"]
            note = (f"{agents.DISPLAY_NAMES.get(state['agent'], state['agent'])} hit its usage limit in round {round_}; "
                    f"re-ran the round on {agents.DISPLAY_NAMES.get(fallback, fallback)}.")
            retry_opts = {"permission": _opt(state, "permission", "edit")}
            fallback_model = profile["model"]
            if fallback_model:
                retry_opts["model"] = fallback_model
            effort = _opt(state, "effort")
            if effort in agents.get(fallback).efforts:
                retry_opts["effort"] = effort
            fallback_opts = {**state.get("opts", {}), "effort": retry_opts.get("effort")}
            store.update(state["task_id"], agent=fallback, model=fallback_model, note=note,
                         options=json.dumps(fallback_opts))
            retry = agents.run(
                agents.get(fallback), "worker", prompt, Path(state["worktree"]),
                _log(state, f"worker-{round_}-{fallback}.log"), timeout=_timeout(state),
                opts=retry_opts,
                access=connections.resolve(fallback, state["repo"], _opt(state, "mcp", []), _opt(state, "secrets", [])),
                on_event=lambda event, data: process_event(event, {**data, "agent": fallback}),
            )
            _note_worker_result(state, fallback, retry)
            trail.safe_add(_subject(state), "system", "note", f"Usage limit: round {round_} moved to {_who(fallback)}", note,
                           {"round": round_, "from": state["agent"], "to": fallback}, fallback)
            seconds = state.get("worker_seconds", 0.0) + (time.monotonic() - started)
            store.update(state["task_id"], worker_seconds=round(seconds, 1))
            return {"round": round_, "worker_exit": retry.exit_code, "worker_seconds": seconds,
                    "worker_summary": retry.output.strip(),
                    "login_error": retry.exit_code != 0 and bool(availability.AUTH_ERROR.search(retry.output)),
                    "agent": fallback, "model": fallback_model,
                    "opts": fallback_opts, "round_base": round_base}
    login_error = result.exit_code != 0 and bool(availability.AUTH_ERROR.search(result.output))
    seconds = state.get("worker_seconds", 0.0) + (time.monotonic() - started)
    store.update(state["task_id"], worker_seconds=round(seconds, 1))
    return {**escalated, "round": round_, "worker_exit": result.exit_code, "worker_seconds": seconds,
            "worker_summary": result.output.strip(),
            "login_error": login_error, "round_base": round_base}


def _note_worker_result(state, name, result):
    try:
        availability.note_run(name, result.exit_code, result.output)
    except Exception as exc:
        # Account/cache bookkeeping is ancillary to committing an exited
        # worker's edits. Keep its failure visible without losing the result.
        trail.safe_add(_subject(state), "orchestrator", "note", "Availability update failed after worker exit",
                       str(exc), agent=name)


def commit(state: TaskState) -> TaskState:
    wt = Path(state["worktree"])
    before = state.get("round_base") or gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    unresolved = gitops.unresolved_markers(wt)
    if unresolved:
        trail.safe_add(_subject(state), "worker", "finished",
                       f"Worker round {state['round']} left unresolved conflicts",
                       "Conflicting files:\n" + "\n".join(f"- {name}" for name in unresolved),
                       {"round": state["round"], "conflicts": unresolved}, state["agent"])
        return {"changed": True, "merge_unresolved": unresolved}
    gitops.commit_all(wt, f"nexo({state['task_id']}) round {state['round']}: {_title(state)}")
    changed = gitops.has_commits_since(wt, state["base"])
    stat = gitops.diff_stat(wt, state["base"]) if changed else ""
    round_stat = gitops.git("diff", "--stat", before, "HEAD", cwd=wt)
    totals = round_stat.strip().splitlines()[-1].strip() if round_stat.strip() else "No files changed"
    trail.safe_add(_subject(state), "worker", "finished",
                   f"Worker round {state['round']} finished (exit {state.get('worker_exit', 0)}): {totals}",
                   f"{round_stat or 'No files changed.'}\n\n{state.get('worker_summary', '')}",
                   {"round": state["round"], "exit": state.get("worker_exit", 0), "diff_stat": round_stat}, state["agent"])
    return {"changed": changed, "diff_stat": stat, "merge_unresolved": []}


def after_commit(state: TaskState) -> Literal["checks", "finish_empty", "gate"]:
    if state.get("merge_unresolved"):
        return "gate"
    return "checks" if state["changed"] else "finish_empty"


def checks(state: TaskState, *, target=None, command=None) -> TaskState:
    """Run the optional check command (tests, lint, build) in the worktree."""
    cmd = command if command is not None else _opt(state, "check_cmd")
    operations.assert_no_agent(state["task_id"])
    if not cmd:
        trail.safe_add(_subject(state), "checks", "check", "Checks skipped: no command configured",
                       data={"round": state["round"]})
        return {"check_ok": None, "check_output": ""}
    identity = _validation_identity(state, target=target, command=cmd)
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    with store.connect() as conn:
        cached = conn.execute("SELECT result FROM validations WHERE task_id=? AND identity=?",
                              (state["task_id"], key)).fetchone()
    if cached and not identity["dirty"]:
        result = json.loads(cached["result"])
        store.update(state["task_id"], check_status="passed" if result["check_ok"] else "failed")
        trail.safe_add(_subject(state), "checks", "check_reused", "Checks reused: identical tested state",
                       data={"identity": identity, "validation": key, "ok": result["check_ok"], "round": state["round"]})
        return result
    store.update(state["task_id"], status=(f"auto-resolving conflicts (round {state['auto_resolve_attempts']})"
                 if state.get("auto_resolving") else "checking"))
    trail.safe_add(_subject(state), "checks", "check_started", "Checks started",
                   data={"identity": identity, "validation": key, "round": state["round"], "reason": "new tested state"})
    started = time.monotonic()
    try:
        # No bytecode: a __pycache__ left by the check would look like a stray change.
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = run_check(cmd, cwd=state["worktree"], timeout=_timeout(state), env=env,
                         receipt_path=_log(state, f"check-{state['round']}.process.json"))
        ok, output = proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")
        output += f"\n[nexo] exit {proc.returncode}\n"
    except subprocess.TimeoutExpired:
        ok, output = False, f"[nexo] check timed out after {_timeout(state)}s\n"
    except OSError as exc:
        ok, output = False, f"[nexo] check could not start: {exc}\n"
    # Base may advance independently, but the worktree being tested must stay
    # immutable. Retain results for the captured base, never relabel them.
    after = _validation_identity(state, target=identity["target"], command=cmd)
    stable = identity == after
    if not stable:
        ok = False
        output += "\n[nexo] Tested worktree changed during checks; update and revalidate.\n"
    import uuid
    log_name = f"check-{state['round']}-{key[:12]}-{uuid.uuid4().hex[:8]}.log"
    _log(state, log_name).write_text(f"$ {cmd}\n\n{output}", encoding="utf-8")
    # Keep the existing Checks view's latest-round log, plus immutable run logs.
    _log(state, f"check-{state['round']}.log").write_text(f"$ {cmd}\n\n{output}", encoding="utf-8")
    store.update(state["task_id"], check_status="passed" if ok else "failed")
    trail.safe_add(_subject(state), "checks", "check", f"Checks {'passed' if ok else 'failed'} (round {state['round']})",
                   f"$ {cmd}\n{output[-MAX_CHECK_OUTPUT:]}",
                   {"ok": ok, "command": cmd, "round": state["round"], "identity": identity,
                    "validation": key, "stable": stable, "seconds": round(time.monotonic() - started, 3), "log": log_name})
    result = {"check_ok": ok, "check_output": output[-MAX_CHECK_OUTPUT:], "validation_identity": identity}
    if stable and not identity["dirty"]:
        with store.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO validations VALUES (?, ?, ?)",
                         (state["task_id"], key, json.dumps(result)))
    return result


def _validation_identity(state, *, target=None, command=None):
    wt = Path(state["worktree"])
    dirty = gitops.git("diff", "--binary", "HEAD", cwd=wt)
    untracked = hashlib.sha256()
    for name in gitops.git("ls-files", "--others", "--exclude-standard", "-z", cwd=wt).split("\0"):
        if not name or "__pycache__" in Path(name).parts or name.endswith(".pyc"):
            continue
        path = wt / name
        untracked.update(json.dumps(name).encode())
        untracked.update(hashlib.sha256(path.read_bytes()).digest())
    return {"task": state["task_id"], "worktree": str(wt.resolve()),
            "head": gitops.git("rev-parse", "HEAD", cwd=wt).strip(),
            "tree": gitops.git("rev-parse", "HEAD^{tree}", cwd=wt).strip(),
            "target": target or gitops.git("rev-parse", state["base"], cwd=wt).strip(),
            "base": state["base"], "command": command if command is not None else _opt(state, "check_cmd"),
            "configured_command": _opt(state, "check_cmd"), "timeout": _timeout(state),
            "options": {"PYTHONDONTWRITEBYTECODE": "1"},
            "untracked": untracked.hexdigest(),
            "dirty": hashlib.sha256(dirty.encode()).hexdigest() if dirty else ""}


def after_checks(state: TaskState) -> Literal["check_feedback", "review"]:
    if (state.get("check_ok") is False and _opt(state, "auto_fix", True)
            and state["round"] < _max_rounds(state)):
        return "check_feedback"
    return "review"


def check_feedback(state: TaskState) -> TaskState:
    trail.safe_add(_subject(state), "orchestrator", "auto_fix", "Auto-fix triggered: checks failed",
                   state.get("check_output", ""), {"round": state["round"], "next_round": state["round"] + 1})
    return {"feedback": f"The check command `{_opt(state, 'check_cmd')}` failed. "
                        f"Fix the cause. Output:\n{state.get('check_output', '')}"}


def _owner_revise_feedback(state: TaskState) -> list[str]:
    """Return all owner Revise feedback in chronological order."""
    items = []
    try:
        for ev in trail.events(_subject(state)):
            if (ev["actor"] == "owner" and ev["kind"] == "decision"
                    and (ev.get("data") or {}).get("action") == "revise"):
                body = (ev.get("body") or "").strip()
                if body:
                    items.append(body)
    except Exception:
        pass
    for fb in state.get("owner_feedback") or []:
        text = (fb or "").strip()
        if text and text not in items:
            items.append(text)
    return items


def _owner_scope_block(state: TaskState) -> str:
    items = _owner_revise_feedback(state)
    if not items:
        return ""
    lines = [f"{i}. {text}" for i, text in enumerate(items, 1)]
    return (
        "\nAdditional scope requested by the owner (Revise feedback — treat as part of the task scope, not out of scope):\n"
        + "\n".join(lines)
        + "\n"
    )


def review(state: TaskState) -> TaskState:
    reviewer = state.get("reviewer")
    if not reviewer:
        return {"review": "", "verdict": None, "findings": [], "blocking_findings": []}
    store.update(state["task_id"], status=(f"auto-resolving conflicts (round {state['auto_resolve_attempts']})"
                 if state.get("auto_resolving") else "reviewing"))
    wt = Path(state["worktree"])
    current_head = gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    reviewed_patch = gitops.task_patch_id(wt, state["base"])
    is_followup = state.get("round", 1) >= 2 and bool(state.get("last_review_head") or state.get("round_base"))
    if is_followup:
        delta_base = state.get("last_review_head") or state.get("round_base")
        try:
            diff = gitops.git("diff", delta_base, "HEAD", cwd=wt)
        except gitops.GitError:
            diff = gitops.diff(wt, state["base"])
    else:
        diff = gitops.diff(wt, state["base"])
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n... [diff truncated]"
    checks_text = ""
    if state.get("check_ok") is not None:
        status = "PASSED" if state["check_ok"] else "FAILED"
        checks_text = (f"\nCheck command `{_opt(state, 'check_cmd')}` {status}. "
                       f"Output tail:\n```\n{state.get('check_output', '')[-2000:]}\n```\n")
    owner_scope = _owner_scope_block(state)
    if is_followup:
        prev = state.get("previous_findings") or []
        prev_text = "\n".join(f"- [{f['severity']}] {f['text']}" for f in prev) if prev else "None."
        prompt = FOLLOWUP_REVIEW_TEMPLATE.format(
            round=state["round"], task=state["task"], owner_scope=owner_scope,
            previous_findings=prev_text, diff=diff, checks=checks_text,
        )
    else:
        prompt = REVIEW_TEMPLATE.format(
            task=state["task"], owner_scope=owner_scope, base=state["base"], diff=diff, checks=checks_text,
        )
    model = state.get("reviewer_model")
    effort = _opt(state, "reviewer_effort")
    excluded = {(state["agent"], state.get("model") or "")}
    limited = []
    output, note = "", ""
    while True:
        level = usage.status(reviewer, model=model)["level"]
        hit_limit = level in ("limited", "reserve")
        if not hit_limit:
            suffix = f"-{len(limited)}-{reviewer}" if limited else ""
            result = agents.run(
                agents.get(reviewer), "reviewer", prompt, wt,
                _log(state, f"review-{state['round']}{suffix}.log"), timeout=_timeout(state),
                opts={"model": model, "effort": effort},
            )
            availability.note_run(reviewer, result.exit_code, result.output)
            output = result.output
            hit_limit = result.exit_code != 0 and bool(usage.LIMIT_ERROR.search(output))
        if not hit_limit:
            if limited:
                note = "; ".join(f"Reviewer {_who(name)} hit its limit; reviewed by {_who(reviewer)}"
                                 for name in limited)
            break
        limited.append(reviewer)
        excluded.add((reviewer, model or ""))
        profile = roles.load()["reviewer"]
        agy_model = profile.get("model") if profile["agent"] == "antigravity" else None
        fallback = usage.pick_fallback(
            reviewer, agents.names(), model=agy_model, role="reviewer", exclude=excluded,
            return_profile=True, current_model=model,
        ) if usage.policy()["fallback"] else None
        if not fallback:
            reason = "no fallback reviewer available" if usage.policy()["fallback"] else "reviewer fallback disabled"
            note = f"Reviewer {_who(reviewer)} hit its limit; {reason}. Review UNKNOWN; manual review required."
            break
        trail.safe_add(_subject(state), "system", "note", "Reviewer usage limit: trying fallback",
                       f"Reviewer {_who(reviewer)} hit its limit; retrying review with {_who(fallback['agent'])}",
                       {"round": state["round"], "from": reviewer, "to": fallback["agent"],
                        "model": fallback["model"]}, fallback["agent"])
        reviewer, model = fallback["agent"], fallback["model"]
        if effort not in agents.get(reviewer).efforts:
            effort = None
    if hit_limit:
        verdict, findings = "UNKNOWN", []
    else:
        verdict, findings = parse_review(output)
    blocking_sevs = set(projects.auto_fix_severities(state["repo"]))
    active_findings = [f for f in findings if f["status"] != "fixed"]
    blocking_findings = [f for f in active_findings if f["severity"] in blocking_sevs]
    followup_findings = [f for f in active_findings if f["severity"] in ("P2", "P3") and f["severity"] not in blocking_sevs]
    if findings and not hit_limit:
        if blocking_findings:
            verdict = "CHANGES"
        elif followup_findings:
            if verdict in ("CHANGES", "APPROVE", "APPROVE_WITH_FOLLOWUPS"):
                verdict = "APPROVE_WITH_FOLLOWUPS"
        elif verdict == "CHANGES":
            verdict = "APPROVE"
    if followup_findings:
        store.add_followups(state["task_id"], state["round"], followup_findings)
    elif active_findings and state["round"] >= _max_rounds(state):
        # If max rounds reached with open P2/P3 findings (e.g. project configured P2 as blocking), still offer follow-ups.
        p23 = [f for f in active_findings if f["severity"] in ("P2", "P3")]
        if p23:
            store.add_followups(state["task_id"], state["round"], p23)
    opts = {**state.get("opts", {}), "reviewer_effort": effort}
    updates = {"verdict": verdict}
    if note:
        updates["note"] = note
        trail.safe_add(_subject(state), "system", "note", "Reviewer fallback result", note,
                       {"round": state["round"], "verdict": verdict}, reviewer)
    store.update(state["task_id"], **updates)
    if hit_limit:
        output = note + ("\n\n" + output if output else "")
    verdict_label = {
        "APPROVE": "approve",
        "APPROVE_WITH_FOLLOWUPS": "approve with follow-ups",
        "CHANGES": "changes requested",
    }.get(verdict, "no clear verdict")
    trail.safe_add(_subject(state), "reviewer", "verdict",
                   f"{_who(reviewer)}: {verdict_label}",
                   output.strip(), {"verdict": verdict, "round": state["round"],
                   "model": model or "default", "findings": findings}, reviewer)
    return {"review": output, "verdict": verdict, "reviewer": reviewer,
            "reviewer_model": model, "opts": opts, "last_review_head": current_head,
            "reviewed_patch": reviewed_patch,
            "findings": findings, "blocking_findings": blocking_findings,
            "previous_findings": active_findings}


def after_review(state: TaskState) -> Literal["review_feedback", "gate"]:
    if not _opt(state, "auto_fix", True) or state["round"] >= _max_rounds(state):
        return "gate"
    if state.get("findings"):
        return "review_feedback" if state.get("blocking_findings") else "gate"
    if state.get("verdict") == "CHANGES":
        return "review_feedback"
    return "gate"


def review_feedback(state: TaskState) -> TaskState:
    trail.safe_add(_subject(state), "orchestrator", "auto_fix", "Auto-fix triggered: reviewer requested changes",
                   state.get("review", ""), {"round": state["round"], "next_round": state["round"] + 1})
    blocking = state.get("blocking_findings") or []
    if blocking:
        lines = [f"- [{f['severity']}] {f['text']}" for f in blocking]
        feedback = "Fix these blocking review findings:\n" + "\n".join(lines) + "\n\nFull review:\n" + state.get("review", "")
    else:
        feedback = state.get("review", "")
    return {"feedback": feedback}


def gate(state: TaskState) -> TaskState:
    """Decide auto-merge before pausing. Kept separate from `approval` so a
    resumed approval never re-evaluates (and overrides) the owner's decision."""
    row = store.get(state["task_id"])
    if row["rebase_pending"] and state.get("worker_exit", 0) == 0:
        # This node owns the live state. Never resume a second graph from here:
        # its checkpoint and check results would be overwritten by this run.
        updated = _update_from_main(dict(state), "rebase", automatic=True)
        return {**updated, "decision": {"stop_conflicts": True} if updated.get("merge_unresolved") else {}}
    if store.get(state["task_id"])["rebase_state"] == "needs conflict resolution":
        return {"decision": {"stop_conflicts": True}}
    if state.get("worker_exit", 0) != 0:
        _finish(state, "failed", note=state.get("worker_summary") or "Worker failed")
        return {"decision": {"stop_conflicts": True}}
    if state.get("auto_resolving"):
        from .mergeflow import predict_conflicts
        files = state.get("merge_unresolved") or predict_conflicts(Path(state["repo"]), state["base"], state["branch"])
        if files:
            _finish(state, "merge_failed", note="Needs owner: " + ", ".join(files),
                    merge_conflicts=json.dumps(files))
            return {"decision": {"stop_conflicts": True}, "auto_resolving": False}
        store.update(state["task_id"], merge_conflicts="[]", note=None)
        return {"decision": {}, "auto_resolving": False}
    if state.get("merge_unresolved"):
        _finish(state, "merge_failed", note="Worker left unresolved conflict markers.",
                merge_conflicts=json.dumps(state["merge_unresolved"]))
        return {"decision": {"stop_conflicts": True}}
    if not _opt(state, "auto_merge", False):
        return {"decision": {}}
    reviewed_ok = state.get("verdict") in ("APPROVE", "APPROVE_WITH_FOLLOWUPS") or (
        not state.get("reviewer") and state.get("check_ok") is True)
    checks_ok = state.get("check_ok") is not False
    blocker = gitops.merge_blockers(Path(state["repo"]), state["base"])
    if reviewed_ok and checks_ok and not blocker:
        trail.safe_add(_subject(state), "orchestrator", "decision", "Auto-merge approved",
                       "Review approved and checks passed.", {"round": state["round"]})
        return {"decision": {"action": "approve", "auto": True}}
    reason = blocker or ("review did not approve" if not reviewed_ok else "checks failed")
    trail.safe_add(_subject(state), "orchestrator", "decision", "Auto-merge skipped", reason, {"round": state["round"]})
    store.update(state["task_id"], note=f"auto-merge skipped: {reason}")
    return {"decision": {}}


def after_gate(state: TaskState) -> Literal["merge", "approval", "auto_conflict", "__end__"]:
    if state["decision"].get("retry_conflicts"):
        return "auto_conflict"
    if state["decision"].get("stop_conflicts"):
        return END
    return "merge" if state["decision"].get("auto") else "approval"


def approval(state: TaskState) -> TaskState:
    store.update(state["task_id"], status="awaiting_approval")
    decision = interrupt(
        {
            "task_id": state["task_id"],
            "round": state["round"],
            "diff_stat": state.get("diff_stat", ""),
            "verdict": state.get("verdict"),
        }
    )
    trail.safe_add(_subject(state), "owner", "decision", f"Owner: {decision.get('action')}",
                   decision.get("feedback", ""), {"round": state["round"], "action": decision.get("action")})
    return {"decision": decision}


def after_approval(state: TaskState) -> Literal["merge", "discard", "set_feedback"]:
    action = state["decision"].get("action")
    if action == "approve":
        return "merge"
    if action == "revise":
        return "set_feedback"
    if action == "reject":
        return "discard"
    raise ValueError(f"Unknown approval action '{action}'")


def set_feedback(state: TaskState) -> TaskState:
    fb = state["decision"].get("feedback", "")
    history = list(state.get("owner_feedback") or [])
    if fb.strip():
        history.append(fb.strip())
    return {"feedback": fb, "owner_feedback": history}


def create_followup_backlog(task_id: str, followup_id: str) -> dict:
    """Turn an open P2/P3 follow-up suggestion into a backlog task."""
    row = store.get(task_id)
    if row is None:
        raise ValueError(f"No task matching '{task_id}'")
    item = store.get_followup(followup_id)
    if item is None or item["task_id"] != row["id"]:
        raise ValueError(f"No follow-up matching '{followup_id}' on task {row['id']}")
    if item["status"] != "open":
        raise ValueError(f"Follow-up {item['id']} is already {item['status']}")
    summary_line = item["text"].splitlines()[0].strip()
    title = f"[{item['severity']}] {summary_line}"[:60]
    new_task_id = create(
        task=f"Follow-up ({item['severity']}) from task {row['id']}:\n{item['text']}",
        repo=Path(row["repo"]),
        agent=row["agent"],
        reviewer=row["reviewer"],
        base=row["base"],
        title=title,
        model=row["model"],
        reviewer_model=row["reviewer_model"],
        options=store.options(row),
        objective_id=row["objective_id"],
        backlog=True,
    )
    updated = store.update_followup(item["id"], status="created", backlog_task_id=new_task_id)
    trail.safe_add(
        f"task:{row['id']}", "owner", "followup",
        f"Created backlog item {new_task_id}", item["text"],
        {"followup_id": item["id"], "backlog_task_id": new_task_id, "severity": item["severity"]},
    )
    return {"followup": updated, "task_id": new_task_id}


def dismiss_followup(task_id: str, followup_id: str) -> dict:
    """Dismiss an open P2/P3 follow-up suggestion."""
    row = store.get(task_id)
    if row is None:
        raise ValueError(f"No task matching '{task_id}'")
    item = store.get_followup(followup_id)
    if item is None or item["task_id"] != row["id"]:
        raise ValueError(f"No follow-up matching '{followup_id}' on task {row['id']}")
    if item["status"] != "open":
        raise ValueError(f"Follow-up {item['id']} is already {item['status']}")
    updated = store.update_followup(item["id"], status="dismissed")
    trail.safe_add(
        f"task:{row['id']}", "owner", "followup",
        f"Dismissed {item['severity']} follow-up", item["text"],
        {"followup_id": item["id"], "severity": item["severity"]},
    )
    return {"followup": updated}


def _archive_diff(state: TaskState) -> None:
    """Keep the final diff after the worktree is removed (shown by the dashboard)."""
    wt = Path(state["worktree"])
    if wt.exists():
        text = gitops.diff_stat(wt, state["base"]) + "\n" + gitops.diff(wt, state["base"])
        (config.logs_dir(state["task_id"]) / "final.diff").write_text(text, encoding="utf-8")


def merge(state: TaskState) -> TaskState:
    repo = Path(state["repo"])
    # Update checks may cover only affected tests. Validate their receipt before
    # running the configured full suite once for this merge candidate.
    tested = state.get("validation_identity") or {}
    current = {**state, "opts": store.options(store.get(state["task_id"]))}
    if tested.get("command") != _opt(current, "check_cmd") and _opt(current, "check_cmd"):
        if tested != _validation_identity(current, command=tested.get("command")):
            _finish(state, "merge_failed", note="Tested state changed. Use Update from main to validate before merging.")
            return {"decision": {}}
        state.update(checks(current))
        if state.get("check_ok") is False:
            _finish(state, "merge_failed", note="Full checks failed before merge.")
            return {"decision": {}}
    from . import work as registry
    superseded = json.loads(store.get(state["task_id"])["superseded_work"] or "[]")
    for item in registry._rows("SELECT * FROM work WHERE status IN ('active', 'submitted', 'paused') AND repo = ?", (str(repo),)):
        try:
            if (gitops.git("rev-list", f"{state['base']}..{item['branch']}", cwd=repo).strip()
                    and registry._already_merged(repo, item["branch"], state["branch"])):
                superseded.append(item["id"])
        except gitops.GitError:
            pass
    _archive_diff(state)
    try:
        with gitops._repo_lock(repo):
            # Approval is for a concrete tested state, including the target.
            # Keep this comparison atomic with the base-branch mutation.
            current = {**state, "opts": store.options(store.get(state["task_id"]))}
            if _opt(current, "check_cmd") and state.get("validation_identity") != _validation_identity(current):
                _finish(state, "merge_failed", note="Tested state changed. Use Update from main to validate before merging.")
                trail.safe_add(_subject(state), "orchestrator", "merge", "Merge needs validation",
                               data={"reason": "tested state changed", "tested": state.get("validation_identity")})
                return {"decision": {}}
            gitops.merge(repo, state["branch"], f"Merge nexo task {state['task_id']}: {_title(state)}", base=state["base"])
    except gitops.GitError as exc:
        files = getattr(exc, "conflicts", [])
        body = str(exc) + ("\n\nConflicting files:\n" + "\n".join(f"- {name}" for name in files) if files else "")
        trail.safe_add(_subject(state), "orchestrator", "merge", "Merge failed", body,
                       {"round": state["round"], "conflicts": files})
        _finish(state, "merge_failed", note=("Resolve merge conflicts before retrying." if files else str(exc)),
                merge_conflicts=json.dumps(files))
        return {"decision": {}}
    gitops.cleanup_worktree(repo, Path(state["worktree"]), state["branch"])
    auto = state.get("decision", {}).get("auto")
    _finish(state, "merged", note="auto-merged (review approved, checks passed)" if auto else None,
            merge_conflicts="[]", superseded_work=json.dumps(superseded))
    from . import queueing
    trail.safe_add(_subject(state), "orchestrator", "merge",
                   f"Auto-merged into {state['base']} (review approved, checks passed)" if auto else f"Merged into {state['base']}",
                   data={"round": state["round"]})
    try:
        queueing.after_merge(str(repo), state["task_id"])
    except Exception:
        # The Git operation and merged status are already durable. Reporting
        # maintenance failure must never turn this successful merge into error.
        logging.getLogger(__name__).exception("Post-merge maintenance notification failed for %s", state["task_id"])
    return {}


def discard(state: TaskState) -> TaskState:
    repo = Path(state["repo"])
    _archive_diff(state)
    gitops.cleanup_worktree(repo, Path(state["worktree"]), state["branch"])
    _finish(state, "rejected")
    trail.safe_add(_subject(state), "orchestrator", "discard", "Rejected: branch and worktree removed", data={"round": state["round"]})
    return {}


def finish_empty(state: TaskState) -> TaskState:
    status = "no_changes" if state.get("worker_exit", 0) == 0 else "failed"
    note = f"worker exit {state.get('worker_exit')}"
    if state.get("login_error"):
        note = f"{LOGIN_ERROR_NOTE}: {state['agent']} is not signed in"
    elif state.get("worker_summary"):
        note += "\n" + state["worker_summary"]
    _finish(state, status, note=note)
    trail.safe_add(_subject(state), "system", "note", "No changes produced" if status == "no_changes" else "Worker failed",
                   note, {"round": state.get("round", 0)})
    return {}


def conflict_feedback(state: TaskState) -> str:
    row = store.get(state["task_id"])
    files = json.loads(row["merge_conflicts"] or "[]")
    return (f"Nexo merged {state['base']} into this task worktree and prepared the conflicts.\n"
            "Conflicting files:\n" + "\n".join(f"- {name}" for name in files) +
            "\nResolve the markers, do not run git. Preserve both changes. "
            "Nexo will stage the resolved files and complete the merge. "
            "Run checks and return for review and owner approval.")


def auto_conflict(state: TaskState) -> TaskState:
    """Compatibility for saved graphs: automatic recovery never invokes a worker."""
    wt = Path(state["worktree"])
    files = gitops.update_task(wt, state["base"])
    store.update(state["task_id"], merge_conflicts=json.dumps(files))
    if files:
        store.update(state["task_id"], rebase_state="needs conflict resolution")
        _finish(state, "merge_failed", note="Needs owner: " + ", ".join(files))
        return {"decision": {"stop_conflicts": True}, "merge_unresolved": files}
    changes = {}
    if gitops.merge_pending(wt):
        gitops.git("-c", "rerere.enabled=true", "rerere", cwd=wt)
        gitops.commit_all(wt, f"nexo({state['task_id']}): integrate {state['base']}")
        store.update(state["task_id"], verdict=None)
        changes = {"review": "", "verdict": None}
    store.update(state["task_id"], rebase_state=None, rebase_pending=0)
    return {**checks(state), **changes, "decision": {}, "auto_resolving": False,
            "merge_unresolved": [], "opts": {**state.get("opts", {}), "auto_merge": False}}


def after_merge(state: TaskState) -> Literal["auto_conflict", "__end__"]:
    return "auto_conflict" if state.get("decision", {}).get("retry_conflicts") else END


def build(checkpointer):
    g = StateGraph(TaskState)
    for name, fn in [
        ("prepare", prepare), ("work", work), ("commit", commit), ("checks", checks),
        ("check_feedback", check_feedback), ("review", review), ("review_feedback", review_feedback), ("gate", gate),
        ("approval", approval), ("set_feedback", set_feedback), ("merge", merge),
        ("discard", discard), ("finish_empty", finish_empty),
        ("auto_conflict", auto_conflict),
    ]:
        g.add_node(name, fn)

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "work")
    g.add_edge("work", "commit")
    g.add_conditional_edges("commit", after_commit)
    g.add_conditional_edges("checks", after_checks)
    g.add_edge("check_feedback", "work")
    g.add_edge("review_feedback", "work")
    g.add_conditional_edges("review", after_review)
    g.add_conditional_edges("gate", after_gate)
    g.add_conditional_edges("approval", after_approval)
    g.add_edge("set_feedback", "work")
    g.add_conditional_edges("merge", after_merge)
    g.add_edge("auto_conflict", "gate")
    g.add_edge("discard", END)
    g.add_edge("finish_empty", END)
    return g.compile(checkpointer=checkpointer)


def _saver() -> SqliteSaver:
    return SqliteSaver(sqlite3.connect(config.checkpoint_path(), check_same_thread=False, timeout=15))


def _thread(task_id: str) -> dict:
    return {"configurable": {"thread_id": task_id}, "recursion_limit": 150}


OPTION_KEYS = ("effort", "reviewer_effort", "permission", "check_cmd", "max_rounds",
               "timeout_min", "auto_merge", "auto_fix", "planner", "bench",
               "context", "context_budget", "mcp", "secrets",
               # Automatic routing: which roles Nexo picks when the task starts, and why.
               "auto_worker", "auto_reviewer", "routed", "kind", "route_reason", "reviewer_route_reason")


def create(
    task: str,
    repo: Path,
    agent: str,
    reviewer: str | None,
    base: str | None = None,
    *,
    title: str | None = None,
    model: str | None = None,
    reviewer_model: str | None = None,
    options: dict | None = None,
    group_id: str | None = None,
    advice: dict | None = None,
    plan: dict | None = None,
    objective_id: str | None = None,
    backlog: bool = False,
    priority: int | None = None,
    depends_on: list[str] | None = None,
    estimate: str | None = None,
    target_date: str | None = None,
    acceptance: list[str] | None = None,
    work_id: str | None = None,
) -> str:
    """Validate inputs and register a queued task. Returns its id.

    `advice` (what the advisor recommended and which items were applied) and
    `plan` (the planner's rewrite of the request) are recorded in the trail.
    `work_id` transfers a registry item's branch and worktree for reassignment.
    """
    if not task.strip():
        raise ValueError("Task text is empty")
    if priority is not None and type(priority) is not int:
        raise ValueError("Priority must be an integer")
    if estimate not in (None, "", "S", "M", "L"):
        raise ValueError("Estimate must be S, M or L")
    for name, value in (("depends_on", depends_on), ("acceptance", acceptance)):
        if value is not None and (not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value)):
            raise ValueError(f"{name} must be a list of nonempty strings")
    if target_date:
        from datetime import date
        try:
            date.fromisoformat(target_date)
        except (ValueError, TypeError):
            raise ValueError("Target date must use YYYY-MM-DD") from None
    dependencies = []
    for dependency in depends_on or []:
        row = store.get(dependency)
        if not row:
            raise ValueError(f"Unknown dependency: {dependency}")
        dependencies.append(row["id"])
    agents.get(agent)
    if reviewer:
        agents.get(reviewer)
    options = {k: v for k, v in (options or {}).items() if k in OPTION_KEYS and v not in (None, "")}
    if options.get("permission") and options["permission"] not in agents.PERMISSIONS:
        raise ValueError(f"Unknown permission '{options['permission']}'")
    repo = gitops.repo_root(Path(repo))
    continuation = None
    if work_id:
        from . import work as registry
        continuation = registry._require(work_id, registry.OPEN)
        if Path(continuation["repo"]).resolve() != repo.resolve():
            raise ValueError("Reassigned work belongs to another repository")
        base = continuation["base"]
    if objective_id:
        from . import objectives
        objectives.validate_repo(objective_id, str(repo))
    base = base or gitops.current_branch(repo)
    gitops.git("rev-parse", "--verify", base, cwd=repo)  # fail early on a bad branch
    task_id = store.new_id()
    store.create(
        id=task_id, task=task, repo=str(repo), base=base,
        branch=continuation["branch"] if continuation else f"nexo/{task_id}",
        worktree=continuation["worktree"] if continuation else str(config.worktrees_dir() / f"{repo.name}-{task_id}"),
        agent=agent, reviewer=reviewer, title=(title or "").strip() or None,
        model=model or None, reviewer_model=reviewer_model or None,
        options=json.dumps(options), group_id=group_id, objective_id=objective_id,
        status="backlog" if backlog else "queued", priority=priority,
        depends_on=json.dumps(dependencies), estimate=estimate or None,
        target_date=target_date or None, acceptance=json.dumps(acceptance or []),
    )
    if continuation:
        store.update(task_id, superseded_work=json.dumps([continuation["id"]]))
    _record_creation(task_id, task, agent, reviewer, model, options, advice, plan)
    return task_id


def _record_creation(task_id, task, agent, reviewer, model, options, advice, plan) -> None:
    subject = f"task:{task_id}"
    trail.safe_add(subject, "owner", "created", "Task created", task,
                   {"worker": agent, "reviewer": reviewer, "model": model, "options": options})
    if advice:
        lines = [f"{'Applied' if item.get('applied') else 'Suggested'}: {item.get('label') or item.get('field', '')}\n"
                 f"{item.get('field', 'value')}: {json.dumps(item.get('value'), ensure_ascii=False)}\n"
                 f"{item.get('reason', '')}" for item in advice.get("items", [])]
        lines += [f"Warning: {text}" for text in advice.get("warnings", [])]
        lines += [f"Question: {text}" for text in advice.get("questions", [])]
        trail.safe_add(subject, "advisor", "recommendation", "Advisor recommendations",
                       "\n\n".join(lines), {"recommendations": advice}, advice.get("agent"))
    if plan:
        trail.safe_add(subject, "planner", "plan", "Planner recommendations",
                       f"Original request:\n{plan.get('original', '')}\n\nInstructions:\n{plan.get('instructions') or task}",
                       {"plan": plan}, (plan.get("planner") or "").split(":")[0] or None)


def start(task: str, repo: Path, agent: str, reviewer: str | None, base: str | None = None, **kwargs) -> str:
    """Create a task and run it until it pauses for approval or finishes."""
    task_id = create(task, repo, agent, reviewer, base, **kwargs)
    execute(task_id)
    return task_id


def route_on_start(task_id: str) -> None:
    """Pick the worker/reviewer of an automatic task now that it starts (once)."""
    row = store.get(task_id)
    opts = store.options(row)
    if opts.get("routed") or not (opts.get("auto_worker") or opts.get("auto_reviewer")):
        return
    from . import routing

    subject = f"task:{task_id}"
    task = {"text": f"{row['title'] or ''}\n{row['task']}", "estimate": row["estimate"]}
    fields = {}
    worker = {"agent": row["agent"], "model": row["model"] or ""}
    try:
        for role in ("worker", "reviewer"):
            if not opts.get(f"auto_{role}"):
                continue
            pick = routing.live(role, {**task, "worker": worker} if role == "reviewer" else task)
            opts["kind"] = pick["kind"]
            opts["route_reason" if role == "worker" else "reviewer_route_reason"] = pick["reason"]
            effort_key = "effort" if role == "worker" else "reviewer_effort"
            if pick["available"]:
                if role == "worker":
                    worker = {"agent": pick["agent"], "model": pick["model"] or ""}
                    fields.update(agent=pick["agent"], model=pick["model"] or None)
                else:
                    fields.update(reviewer=pick["agent"], reviewer_model=pick["model"] or None)
                if pick["effort"]:
                    opts[effort_key] = pick["effort"]
                else:
                    opts.pop(effort_key, None)
            label = f"{_who(pick['agent'])} · {pick['model'] or 'default'}"
            trail.safe_add(subject, "orchestrator", "routed",
                           f"{role.capitalize()} routed to {label} because {pick['reason']}", pick["reason"],
                           {"role": role, "agent": pick["agent"], "model": pick["model"], "effort": pick["effort"],
                            "kind": pick["kind"], "size": pick["size"], "alternatives": pick["alternatives"]},
                           pick["agent"])
    except Exception as exc:  # routing is an optimisation; never block a task over it
        trail.safe_add(subject, "orchestrator", "note", "Automatic routing failed; using the role preferences", str(exc))
    opts["routed"] = True
    store.update(task_id, options=json.dumps(opts), **fields)


def _escalate(state: TaskState, round_: int) -> dict:
    """After a failed or CHANGES round, an automatic worker may move to a stronger model."""
    if (round_ < 2 or not _opt(state, "auto_worker") or state.get("auto_resolving")
            or not (state.get("verdict") == "CHANGES" or state.get("check_ok") is False or state.get("worker_exit"))):
        return {}
    from . import routing

    current = {"agent": state["agent"], "model": state.get("model") or ""}
    try:
        pick = routing.live("worker", {"text": f"{state.get('title') or ''}\n{state['task']}",
                                       "kind": _opt(state, "kind"), "escalate": round_ - 1, "current": current},
                            exclude=[(state["reviewer"], state.get("reviewer_model") or "")] if state.get("reviewer") else ())
    except Exception:
        return {}
    if not pick["available"] or (pick["agent"], pick["model"] or "") == (current["agent"], current["model"]):
        return {}
    opts = {**state.get("opts", {}), "route_reason": pick["reason"]}
    if pick["effort"]:
        opts["effort"] = pick["effort"]
    else:
        opts.pop("effort", None)
    store.update(state["task_id"], agent=pick["agent"], model=pick["model"] or None, options=json.dumps(opts))
    trail.safe_add(_subject(state), "orchestrator", "routed",
                   f"Round {round_} routed to {_who(pick['agent'])} · {pick['model'] or 'default'} because {pick['reason']}",
                   pick["reason"], {"round": round_, "role": "worker", "from": current, "agent": pick["agent"],
                                    "model": pick["model"], "alternatives": pick["alternatives"]}, pick["agent"])
    return {"agent": pick["agent"], "model": pick["model"] or None, "opts": opts}


@operations.exclusive
def execute(task_id: str) -> None:
    """Run a queued task until it pauses for approval or finishes."""
    row = store.get(task_id)
    if row["status"] in ("backlog", "ready"):
        raise ValueError("Task must be queued before execution")
    if row["status"] != "queued" or row["rounds"]:
        raise ValueError("Task was already executed; use an explicit recovery action")
    if not row["rounds"]:
        route_on_start(task_id)
        row = store.get(task_id)
    initial: TaskState = {
        key: row[key]
        for key in ("task", "title", "repo", "base", "branch", "worktree", "agent", "reviewer", "model", "reviewer_model")
    }
    initial["task_id"] = task_id
    initial["opts"] = store.options(row)
    saver = _saver()
    try:
        build(saver).invoke(initial, _thread(task_id))
    except Exception as exc:
        store.update(task_id, status="error", note=str(exc), finished_at=_now())
        trail.safe_add(f"task:{task_id}", "orchestrator", "error", "Task execution failed", str(exc),
                       {"round": store.get(task_id)["rounds"] or 0})
        raise
    finally:
        saver.conn.close()


# Status shown while a resumed node runs, keyed by the pending graph node.
STEP_STATUS = {"prepare": "preparing", "work": "working", "commit": "committing", "checks": "checking",
               "review": "reviewing", "gate": "reviewing", "merge": "merging", "finish_empty": "checking",
               "auto_conflict": "working", "check_feedback": "working", "review_feedback": "working",
               "set_feedback": "working"}

# These nodes either run the worker or lead directly into a new worker round.
# Startup must leave their continuation to an explicit owner decision.
WORKER_STEPS = frozenset({"work", "auto_conflict", "check_feedback", "review_feedback", "set_feedback"})


def pending_node(task_id: str) -> str | None:
    """The graph node a crashed task stopped at (None when nothing can be resumed)."""
    if not config.checkpoint_path().exists():
        return None
    saver = _saver()
    try:
        nxt = build(saver).get_state(_thread(task_id)).next
    except Exception:
        return None
    finally:
        saver.conn.close()
    node = nxt[0] if nxt else None
    return node if node in STEP_STATUS else None


def explain_error(note: str | None, status: str = "error") -> dict:
    """Map a raw error to {text, action, detail}: plain language plus a suggested action."""
    raw = (note or "").strip()
    low = raw.lower()
    if status == "interrupted" and ("process state is unknown" in low or "process is still live" in low):
        text, action = "The previous task process needs inspection", raw
    elif status == "interrupted":
        text, action = "Nexo restarted while this task was running", "Resume a new round in the same worktree, or discard"
    elif "winerror 206" in low or "too long" in low:
        text, action = "The prompt was too long for the command line", "Resume (fixed in Nexo)"
    elif "usage limit" in low or "rate limit" in low or "quota" in low or "limit reached" in low:
        found = re.search(r"(?:reset[s]?|until|retry)(?: at| in| after|:)?\s+([^\n.;]{1,40})", raw, re.I)
        when = found.group(1).strip() if found else "the limit resets"
        text, action = f"Quota reached: resume after {when} or retry with another agent", "Resume later or retry with another agent"
    elif "permission denied" in low or "not allowed" in low or "requires approval" in low or "was denied" in low:
        text, action = "The agent was not allowed to run a tool", "Retry with a more permissive mode"
    elif runtime.STALE_MESSAGE in raw or "Nexo's code changed since this window started" in raw:
        # Saved task notes may contain the blocking message from older versions.
        text, action = "Nexo's code changed since this window started", "Restart & merge"
    elif status == "merge_failed":
        text, action = "The merge did not go through", "Rebase & retry merge"
    elif status == "no_changes":
        text, action = "The worker made no changes", "Retry with instructions"
    elif status == "failed":
        text, action = "The worker failed", "Retry"
    elif raw:
        text, action = "The task stopped with an error", "Resume or retry"
    else:
        text, action = "The task stopped without a message", "Resume or retry"
    return {"text": text, "action": action, "detail": raw}


def check_decision(task_id: str, action: str) -> sqlite3.Row:
    """Validate that a task can take this decision now. Raises ValueError if not."""
    if action not in ("approve", "reject", "revise", "rebase", "resolve", "retry", "discard", "resume_step", "queue_approve"):
        raise ValueError(f"Unknown action '{action}'")
    row = store.get(task_id)
    if row is None:
        raise ValueError(f"No task matching '{task_id}'")
    if action == "resume_step":
        if row["status"] not in ("failed", "error"):
            raise ValueError("Resume requires a failed or error task")
        if not pending_node(task_id):
            raise ValueError("Nothing to resume: the checkpoint has no pending step")
        return row
    if action in ("retry", "discard"):
        if row["status"] not in ("failed", "error", "no_changes", "interrupted"):
            raise ValueError("Retry/discard requires a failed, error, no_changes or interrupted task")
        return row
    if action in ("rebase", "resolve"):
        if row["status"] not in ("awaiting_approval", "merge_failed", "failed", "error"):
            raise ValueError("Task is not available for recovery")
        if not gitops.has_commits_since(Path(row["worktree"]), row["base"]):
            raise ValueError("Recovery requires task commits")
        return row
    if row["status"] != "awaiting_approval":
        raise ValueError(f"Task {row['id']} is '{row['status']}', not awaiting approval")
    if action == "approve":
        from .mergeflow import predict_conflicts
        repo = Path(row["repo"])
        try:
            behind = int(gitops.git("rev-list", "--count", f"{row['branch']}..{row['base']}", cwd=repo).strip())
            files = predict_conflicts(repo, row["base"], row["branch"])
            blocker = gitops.merge_blockers(repo, row["base"])
        except gitops.GitError as exc:
            raise ValueError(f"Cannot merge yet: {exc}") from exc
        if behind or files:
            raise ValueError(f"Behind {row['base']} by {behind} commits" +
                             (" · conflicts in " + ", ".join(files) if files else "") +
                             ". Use Update from main or Resolve conflicts.")
        if blocker:
            raise ValueError(f"Cannot merge yet: {blocker}")
    return row


@operations.exclusive
def retry(task_id: str, feedback: str = "", agent: str | None = None, model: str | None = None) -> None:
    """Continue the saved branch and checkpoint, including pre-checkpoint failures."""
    row = store.get(task_id)
    if not row or row["status"] not in ("failed", "error", "no_changes", "interrupted", "retrying"):
        raise ValueError("Task is not available for retry")
    agent = agent or row["agent"]
    agents.get(agent)
    if row["status"] == "no_changes" and not feedback.strip():
        raise ValueError("Retry with instructions requires instructions")
    trail.safe_add(f"task:{task_id}", "owner", "decision", "Owner: retry", feedback,
                   {"round": row["rounds"] or 0, "action": "retry", "agent": agent})
    logs = sorted(config.logs_dir(task_id).glob("*.log"), key=lambda p: p.stat().st_mtime)
    tail = "\n".join(p.read_text(encoding="utf-8", errors="replace")[-2000:] for p in logs[-3:])
    feedback = f"Previous error/outcome: {row['note'] or row['status']}\nLog tail:\n{tail}\nOwner instructions:\n{feedback}"
    wt, repo = Path(row["worktree"]), Path(row["repo"])
    if not (wt / ".git").exists():
        try:
            gitops.git("rev-parse", "--verify", row["branch"], cwd=repo)
        except gitops.GitError:
            gitops.create_worktree(repo, wt, row["branch"], row["base"])
        else:
            gitops.git("worktree", "add", str(wt), row["branch"], cwd=repo)
    saver = _saver()
    try:
        workflow = build(saver)
        state = dict(workflow.get_state(_thread(task_id)).values)
        state.update({k: row[k] for k in ("task", "title", "repo", "base", "branch", "worktree", "reviewer", "reviewer_model")})
        opts = {**store.options(row), "auto_merge": False}
        if agent != row["agent"] and opts.get("effort") not in agents.get(agent).efforts:
            opts.pop("effort", None)
        state["round"] = max(state.get("round", 0), row["rounds"] or 0)
        opts["max_rounds"] = max(int(opts.get("max_rounds", DEFAULT_MAX_ROUNDS)), state.get("round", 0) + 1)
        selected_model = model if model is not None else (row["model"] if agent == row["agent"] else None)
        state.update(task_id=task_id, agent=agent, model=selected_model, opts=opts,
                     feedback=feedback, decision={}, auto_resolving=False, worker_exit=0)
        store.update(task_id, status="retrying", agent=agent, model=selected_model, options=json.dumps(opts),
                     finished_at=None, note=None, verdict=None, check_status=None)
        workflow.update_state(_thread(task_id), state, as_node="set_feedback")
        workflow.invoke(None, _thread(task_id))
    except Exception as exc:
        store.update(task_id, status="error", note=str(exc), finished_at=_now())
        raise
    finally:
        saver.conn.close()


@operations.exclusive
def resume_step(task_id: str, startup: bool = False) -> None:
    """Re-run only the node a crashed task stopped at, then continue the graph."""
    saver = _saver()
    try:
        graph = build(saver)
        state = graph.get_state(_thread(task_id))
        nxt = state.next
        node = nxt[0] if nxt else None
        if node not in STEP_STATUS:
            raise ValueError("Nothing to resume: the checkpoint has no pending step")
        if node in WORKER_STEPS:
            raise ValueError("Worker state is uncertain; use Retry for an explicit new round in the retained worktree")
        store.update(task_id, status=STEP_STATUS[node], finished_at=None, note=None)
        if startup:
            logging.getLogger(__name__).info("Startup recovery: resuming task %s at %s", task_id, node)
        trail.safe_add(f"task:{task_id}", "orchestrator" if startup else "owner", "note" if startup else "decision",
                       f"Resumed after restart ({node})" if startup else f"Owner: resume ({node})",
                       data={"action": "resume_step", "node": node, "round": state.values.get("round", 0)})
        graph.invoke(None, _thread(task_id))
    except Exception as exc:
        store.update(task_id, status="error", note=str(exc), finished_at=_now())
        trail.safe_add(f"task:{task_id}", "orchestrator", "error", "Resume failed", str(exc))
        raise
    finally:
        saver.conn.close()


@operations.exclusive
def discard_failed(task_id: str) -> None:
    row = check_decision(task_id, "discard")
    trail.safe_add(f"task:{task_id}", "owner", "decision", "Owner: discard",
                   data={"round": row["rounds"] or 0, "action": "discard"})
    wt = Path(row["worktree"])
    if (wt / ".git").exists():
        _archive_diff({**dict(row), "task_id": task_id})
    left = gitops.cleanup_worktree(Path(row["repo"]), wt, row["branch"])
    store.update(task_id, status="rejected", note=left or "Discarded by owner", finished_at=_now())


def _resolve_once(state: TaskState, files: list[str]) -> bool:
    """One cheap, isolated attempt; no task prompt, tools, secrets or retry loop."""
    import tempfile
    wt = Path(state["worktree"])
    snippets = []
    with tempfile.TemporaryDirectory(prefix="nexo-conflicts-") as folder:
        isolated = Path(folder)
        for name in files:
            source = wt / name
            if not source.is_file() or source.is_symlink() or b"\0" in source.read_bytes():
                continue
            target = isolated / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            lines = source.read_text(encoding="utf-8").splitlines()
            text = "\n".join(lines)
            spans = []
            for match in re.finditer(r"(?ms)^<{7} [^\n]*\n.*?^>{7} [^\n]*(?:\n|$)", text):
                start = text[:match.start()].count("\n")
                end = start + len(match.group().splitlines())
                spans.append((max(0, start - 20), min(len(lines), end + 20)))
            snippets.append(name + "\n" + "\n".join(
                f"{i + 1}: {lines[i]}" for i in sorted({i for a, b in spans for i in range(a, b)})))
        if not snippets:
            return False
        prompt = ("Resolve only the conflicted hunks below. Preserve both intentions. "
                  "Read access is limited to the copied conflicted files in this directory. "
                  "Edit those files only. Do not run git, checks, or inspect other directories.\n\n"
                  + "\n\n".join(snippets))
        model = {"claude": "haiku", "codex": "gpt-5.1-codex-mini",
                 "antigravity": "neon-low"}.get(state["agent"])
        result = agents.run(agents.get(state["agent"]), "worker", prompt, isolated,
                            _log(state, "conflict-resolution.log"), timeout=_timeout(state),
                            opts={"model": model, "permission": "edit"})
        if result.exit_code != 0:
            return False
        for name in files:
            target = isolated / name
            if target.is_file() and not target.is_symlink() and target.resolve().is_relative_to(isolated.resolve()):
                (wt / name).write_bytes(target.read_bytes())
    return True


def _affected_tests(worktree: Path, files: set[str]) -> list[str] | None:
    """Conservative Python import closure; None means the full suite is needed."""
    def imports(path):
        found = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                found.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level:
                    module = "nexo" + ("." + module if module else "")
                found.add(module)
                found.update(module + "." + a.name for a in node.names)
        return found

    selected, modules = set(), set()
    try:
        tests = list((worktree / "tests").rglob("test_*.py"))
        for name in files:
            path = Path(name)
            if name.startswith("src/nexo/") and path.suffix == ".py" and path.stem != "__init__":
                modules.add(".".join(path.with_suffix("").parts[1:]))
            elif name.startswith("tests/") and path.name.startswith("test_") and path.suffix == ".py" and (worktree / path).is_file():
                selected.add(name)
            else:
                return None
        # Include tests of modules which depend on the changed modules too.
        changed_modules = set(modules)
        sources = {".".join(p.relative_to(worktree / "src").with_suffix("").parts): imports(p)
                   for p in (worktree / "src/nexo").rglob("*.py")}
        while True:
            expanded = modules | {name for name, deps in sources.items() if deps & modules}
            if expanded == modules:
                break
            modules = expanded
        # Shared fixtures (including autouse fixtures and hooks) can affect tests
        # without those tests importing the changed module. Their consumers are
        # not tracked here, so keep the full suite if a conftest depends on any
        # affected module, directly or through the source import closure.
        conftests = list((worktree / "tests").rglob("conftest.py"))
        if (worktree / "conftest.py").is_file():
            conftests.append(worktree / "conftest.py")
        if any(imports(path) & modules for path in conftests):
            return None
        mapped = set()
        for test in tests:
            deps = imports(test)
            matches = {m for m in modules if m in deps or test.match(f"test_{m.rsplit('.', 1)[-1]}*.py")}
            if matches:
                mapped.update(matches)
                selected.add(test.relative_to(worktree).as_posix())
        if not changed_modules <= mapped or not selected:
            return None
        return sorted(selected)
    except (OSError, SyntaxError, UnicodeError):
        return None


def _update_check_command(state, files):
    command = _opt(state, "check_cmd")
    if not command or files is None:
        return command
    # Only narrow a plain whole-suite pytest invocation. Preserve wrappers,
    # environment setup and flags verbatim; compound/custom commands stay full.
    if not re.search(r"(?:\bpytest|\bpytest\.exe|\b-m\s+pytest)(?:\s+(?:-[qvx]+|--disable-warnings|--tb=short))*\s*$", command):
        return command
    selected = _affected_tests(Path(state["worktree"]), files)
    if selected is None or any(not re.fullmatch(r"[\w./-]+", p) for p in selected):
        return command
    return command.rstrip() + " " + " ".join('"' + p + '"' for p in selected)


def _update_from_main(state: TaskState, action: str, *, automatic: bool = False) -> TaskState:
    """Update a branch for either a live gate or an owner recovery checkpoint."""
    task_id = state["task_id"]
    operations.assert_no_agent(task_id)
    row = store.get(task_id)
    state.update(opts={**state.get("opts", {}), "auto_merge": False, "auto_fix": False},
                 auto_resolving=False, decision={}, merge_unresolved=[])
    repo, wt = Path(row["repo"]), Path(row["worktree"])
    with gitops._repo_lock(repo):
        target = gitops.git("rev-parse", row["base"], cwd=repo).strip()
        trail.safe_add(_subject(state), "orchestrator", "rebase", "Update started",
                       data={"reason": "automatic base update" if automatic else "owner update", "target": target,
                             "action": action, "automatic": automatic, "round": state.get("round", 0)})
        gitops.recover_task_merge(repo, row["branch"])
        previous_patch = gitops.task_patch_id(wt, target)
        previous_base = gitops.git("merge-base", "HEAD", target, cwd=wt).strip()
        changed_files = set(gitops.git("diff", "--name-only", "-z", previous_base, target, cwd=wt).split("\0"))
        changed_files.update(gitops.git("diff", "--name-only", "-z", f"{target}...HEAD", cwd=wt).split("\0"))
        changed_files.discard("")
        files = gitops.update_task(wt, target)
    # Only the short Git integration uses the repository lock. A scoped agent
    # or a check suite must not hold up unrelated owner merges.
    with store.connect() as conn:
        conn.execute("UPDATE tasks SET rebase_pending=0 WHERE id=? AND (rebase_target IS NULL OR rebase_target=? OR rebase_target=?)",
                     (task_id, row["rebase_target"], target))
    store.update(task_id, merge_conflicts=json.dumps(files))
    trail.safe_add(f"task:{task_id}", "orchestrator" if automatic else "owner", "rebase",
                   "Update from main", data={"action": action, "automatic": automatic, "conflicts": files, "target": target})
    if files and action == "resolve" and not automatic:
        store.update(task_id, status="resolving conflicts", auto_resolve_attempts=1)
        try:
            if _resolve_once(state, files):
                files = gitops.unresolved_markers(wt)
        except Exception as exc:
            trail.safe_add(f"task:{task_id}", "orchestrator", "error",
                           "Conflict attempt stopped; needs owner", str(exc))
    if files:
        store.update(task_id, status="merge_failed", rebase_state="needs conflict resolution",
                     note="Needs owner: " + ", ".join(files), merge_conflicts=json.dumps(files))
        state["merge_unresolved"] = files
        return state
    integrated = gitops.merge_pending(wt)
    if integrated:
        gitops.git("-c", "rerere.enabled=true", "rerere", cwd=wt)
        gitops.commit_all(wt, f"nexo({task_id}): integrate {row['base']}")
    current_patch = gitops.task_patch_id(wt, target)
    reviewed_patch = state.get("reviewed_patch")
    if reviewed_patch != current_patch and state.get("last_review_head"):
        # Migrate receipts written before context-free patch IDs. Verify the
        # saved hash against the historical reviewed commit before normalizing.
        try:
            head = state["last_review_head"]
            if reviewed_patch == gitops.task_patch_id(wt, target, head=head, context=None):
                reviewed_patch = gitops.task_patch_id(wt, target, head=head)
                state["reviewed_patch"] = reviewed_patch
        except gitops.GitError:
            pass  # Missing history cannot establish a valid review receipt.
    if reviewed_patch is None:
        # Old checkpoints have no review receipt; the pre-update patch alone
        # cannot prove what the reviewer saw.
        reviewed_patch = previous_patch if not state.get("reviewer") else None
    if reviewed_patch != current_patch:
        # Conflict resolutions change the reviewed patch; invalidate that verdict.
        state.update(review="", verdict=None, findings=[], blocking_findings=[], previous_findings=[])
        store.update(task_id, verdict=None)
        trail.safe_add(_subject(state), "orchestrator", "review_invalidated",
                       "Review needed again (change modified by conflict resolution)")
    elif state.get("verdict") is not None:
        trail.safe_add(_subject(state), "orchestrator", "review_kept", "Review kept (same change)")
    changed_files.update(gitops.git("diff", "--name-only", "-z", f"{target}...HEAD", cwd=wt).split("\0"))
    changed_files.discard("")
    state.update(checks(state, target=target, command=_update_check_command(state, changed_files)))
    state["diff_stat"] = gitops.diff_stat(wt, row["base"])
    store.update(task_id, merge_conflicts="[]", rebase_state="rebased", finished_at=None,
                 note=None if state.get("check_ok") is not False else "Checks failed after update")
    trail.safe_add(_subject(state), "orchestrator", "rebase", "Update finished",
                   data={"target": target, "identity": state.get("validation_identity"), "ok": state.get("check_ok")})
    return state


@operations.exclusive
def recover(task_id: str, action: str, *, automatic: bool = False) -> None:
    """Update from base without spending tokens unless the owner requests resolve."""
    row = store.get(task_id)
    if not row or action not in ("rebase", "resolve"):
        raise ValueError("Invalid recovery action")
    if row["status"] not in ("awaiting_approval", "merge_failed", "failed", "error", "rebase…", "resolve…"):
        raise ValueError("Task is not available for recovery")
    if automatic and not row["rebase_pending"]:
        return
    saver = _saver()
    try:
        graph = build(saver)
        thread = _thread(task_id)
        state = dict(graph.get_state(thread).values)
        store.update(task_id, status="rebase…" if action == "rebase" else "resolve…")
        state.update({k: row[k] for k in ("repo", "base", "branch", "worktree", "agent", "reviewer", "task")})
        state.update(task_id=task_id, round=state.get("round", row["rounds"] or 0),
                     opts={**store.options(row), "auto_merge": False, "auto_fix": False},
                     auto_resolving=False, decision={}, merge_unresolved=[])
        state = _update_from_main(state, action, automatic=automatic)
        if state.get("merge_unresolved"):
            return
        # Resume directly at approval: no worker/reviewer or automatic merge rounds.
        graph.update_state(thread, state, as_node="gate")
        graph.invoke(None, thread)
    except Exception as exc:
        store.update(task_id, status="merge_failed", note=str(exc))
        raise
    finally:
        saver.conn.close()


@operations.exclusive
def resume(task_id: str, action: str, feedback: str = "") -> None:
    """Resume a task paused at approval with approve, reject or revise."""
    saver = _saver()
    try:
        graph = build(saver)
        if not graph.get_state(_thread(task_id)).next:
            raise RuntimeError(f"Task {task_id} is not waiting for approval")
        graph.invoke(Command(resume={"action": action, "feedback": feedback}), _thread(task_id))
    except Exception as exc:
        if not isinstance(exc, RuntimeError):
            store.update(task_id, status="error", note=str(exc), finished_at=_now())
        raise
    finally:
        saver.conn.close()
