"""LangGraph workflow: prepare -> work -> commit -> review -> approval -> merge/discard.

Each task is one graph thread (thread_id = task id). State is checkpointed to
SQLite, so a task paused at the approval step survives restarts and can be
resumed later from the CLI.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import agents, availability, config, gitops, store

MAX_ROUNDS = 3
MAX_DIFF_CHARS = 60_000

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

Diff against {base}:
```diff
{diff}
```

Check correctness, scope (only what the task asked), obvious bugs and missing
pieces. Be concise. End your answer with exactly one line:
VERDICT: APPROVE
or
VERDICT: CHANGES
"""

VERDICT_RE = re.compile(r"VERDICT:\s*(APPROVE|CHANGES)", re.IGNORECASE)


class TaskState(TypedDict, total=False):
    task_id: str
    task: str
    repo: str
    base: str
    branch: str
    worktree: str
    agent: str
    reviewer: str | None
    round: int
    feedback: str
    worker_exit: int
    changed: bool
    diff_stat: str
    review: str
    verdict: str | None
    decision: dict


def _log(state: TaskState, name: str) -> Path:
    return config.logs_dir(state["task_id"]) / name


def prepare(state: TaskState) -> TaskState:
    gitops.create_worktree(
        Path(state["repo"]), Path(state["worktree"]), state["branch"], state["base"]
    )
    store.update(state["task_id"], status="working")
    return {"round": 0, "feedback": ""}


def work(state: TaskState) -> TaskState:
    round_ = state.get("round", 0) + 1
    prompt = f"Task:\n{state['task']}\n\n{WORKER_RULES}"
    if state.get("feedback"):
        prompt += f"\nReviewer/owner feedback on your previous attempt (address it):\n{state['feedback']}\n"
    store.update(state["task_id"], status=f"working (round {round_})")
    result = agents.run(
        agents.get(state["agent"]),
        "worker",
        prompt,
        Path(state["worktree"]),
        _log(state, f"worker-{round_}.log"),
    )
    availability.note_run(state["agent"], result.exit_code, result.output)
    return {"round": round_, "worker_exit": result.exit_code}


def commit(state: TaskState) -> TaskState:
    wt = Path(state["worktree"])
    title = state["task"].strip().splitlines()[0][:60]
    gitops.commit_all(wt, f"orch({state['task_id']}) round {state['round']}: {title}")
    changed = gitops.has_commits_since(wt, state["base"])
    stat = gitops.diff_stat(wt, state["base"]) if changed else ""
    return {"changed": changed, "diff_stat": stat}


def after_commit(state: TaskState) -> Literal["review", "finish_empty"]:
    return "review" if state["changed"] else "finish_empty"


def review(state: TaskState) -> TaskState:
    reviewer = state.get("reviewer")
    if not reviewer:
        return {"review": "", "verdict": None}
    store.update(state["task_id"], status="reviewing")
    diff = gitops.diff(Path(state["worktree"]), state["base"])
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n... [diff truncated]"
    prompt = REVIEW_TEMPLATE.format(task=state["task"], base=state["base"], diff=diff)
    result = agents.run(
        agents.get(reviewer),
        "reviewer",
        prompt,
        Path(state["worktree"]),
        _log(state, f"review-{state['round']}.log"),
    )
    availability.note_run(reviewer, result.exit_code, result.output)
    matches = VERDICT_RE.findall(result.output)
    verdict = matches[-1].upper() if matches else "UNKNOWN"
    store.update(state["task_id"], verdict=verdict)
    return {"review": result.output, "verdict": verdict}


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
    return {"decision": decision}


def after_approval(state: TaskState) -> Literal["merge", "discard", "work"]:
    action = state["decision"].get("action")
    if action == "approve":
        return "merge"
    if action == "revise" and state["round"] < MAX_ROUNDS:
        return "work"
    return "discard"


def set_feedback(state: TaskState) -> TaskState:
    return {"feedback": state["decision"].get("feedback", "")}


def _archive_diff(state: TaskState) -> None:
    """Keep the final diff after the worktree is removed (shown by the dashboard)."""
    wt = Path(state["worktree"])
    if wt.exists():
        text = gitops.diff_stat(wt, state["base"]) + "\n" + gitops.diff(wt, state["base"])
        (config.logs_dir(state["task_id"]) / "final.diff").write_text(text, encoding="utf-8")


def merge(state: TaskState) -> TaskState:
    repo = Path(state["repo"])
    _archive_diff(state)
    title = state["task"].strip().splitlines()[0][:60]
    try:
        gitops.merge(repo, state["branch"], f"Merge orch task {state['task_id']}: {title}")
    except gitops.GitError as exc:
        store.update(state["task_id"], status="merge_failed", note=str(exc))
        return {}
    gitops.remove_worktree(repo, Path(state["worktree"]))
    gitops.delete_branch(repo, state["branch"])
    store.update(state["task_id"], status="merged")
    return {}


def discard(state: TaskState) -> TaskState:
    repo = Path(state["repo"])
    _archive_diff(state)
    gitops.remove_worktree(repo, Path(state["worktree"]))
    gitops.delete_branch(repo, state["branch"])
    store.update(state["task_id"], status="rejected")
    return {}


def finish_empty(state: TaskState) -> TaskState:
    repo = Path(state["repo"])
    gitops.remove_worktree(repo, Path(state["worktree"]))
    gitops.delete_branch(repo, state["branch"])
    status = "no_changes" if state.get("worker_exit", 0) == 0 else "failed"
    store.update(state["task_id"], status=status, note=f"worker exit {state.get('worker_exit')}")
    return {}


def build(checkpointer):
    g = StateGraph(TaskState)
    g.add_node("prepare", prepare)
    g.add_node("work", work)
    g.add_node("commit", commit)
    g.add_node("review", review)
    g.add_node("approval", approval)
    g.add_node("set_feedback", set_feedback)
    g.add_node("merge", merge)
    g.add_node("discard", discard)
    g.add_node("finish_empty", finish_empty)

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "work")
    g.add_edge("work", "commit")
    g.add_conditional_edges("commit", after_commit)
    g.add_edge("review", "approval")
    g.add_conditional_edges(
        "approval", after_approval, {"merge": "merge", "discard": "discard", "work": "set_feedback"}
    )
    g.add_edge("set_feedback", "work")
    g.add_edge("merge", END)
    g.add_edge("discard", END)
    g.add_edge("finish_empty", END)
    return g.compile(checkpointer=checkpointer)


def _saver() -> SqliteSaver:
    return SqliteSaver(sqlite3.connect(config.checkpoint_path(), check_same_thread=False))


def _thread(task_id: str) -> dict:
    return {"configurable": {"thread_id": task_id}}


def create(task: str, repo: Path, agent: str, reviewer: str | None, base: str | None = None) -> str:
    """Validate inputs and register a queued task. Returns its id."""
    if not task.strip():
        raise ValueError("Task text is empty")
    agents.get(agent)
    if reviewer:
        agents.get(reviewer)
    repo = gitops.repo_root(Path(repo))
    base = base or gitops.current_branch(repo)
    task_id = store.new_id()
    store.create(
        id=task_id, task=task, repo=str(repo), base=base, branch=f"orch/{task_id}",
        worktree=str(config.worktrees_dir() / f"{repo.name}-{task_id}"),
        agent=agent, reviewer=reviewer,
    )
    return task_id


def start(task: str, repo: Path, agent: str, reviewer: str | None, base: str | None = None) -> str:
    """Create a task and run it until it pauses for approval or finishes."""
    task_id = create(task, repo, agent, reviewer, base)
    execute(task_id)
    return task_id


def execute(task_id: str) -> None:
    """Run a queued task until it pauses for approval or finishes."""
    row = store.get(task_id)
    initial: TaskState = {
        key: row[key] for key in ("task", "repo", "base", "branch", "worktree", "agent", "reviewer")
    }
    initial["task_id"] = task_id
    saver = _saver()
    try:
        build(saver).invoke(initial, _thread(task_id))
    except Exception as exc:
        store.update(task_id, status="error", note=str(exc))
        raise
    finally:
        saver.conn.close()


def check_decision(task_id: str, action: str) -> sqlite3.Row:
    """Validate that a task can take this decision now. Raises ValueError if not."""
    if action not in ("approve", "reject", "revise"):
        raise ValueError(f"Unknown action '{action}'")
    row = store.get(task_id)
    if row is None:
        raise ValueError(f"No task matching '{task_id}'")
    if row["status"] != "awaiting_approval":
        raise ValueError(f"Task {row['id']} is '{row['status']}', not awaiting approval")
    if action == "approve":
        blocker = gitops.merge_blockers(Path(row["repo"]), row["base"])
        if blocker:
            raise ValueError(f"Cannot merge yet: {blocker}")
    return row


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
            store.update(task_id, status="error", note=str(exc))
        raise
    finally:
        saver.conn.close()
