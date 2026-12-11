"""Tasks that error after doing their work stay visible and can resume (fake agent, no tokens)."""
import time
from pathlib import Path

import pytest

from nexo import agents, graph, runtime, server, store


def crash_review(monkeypatch):
    """Make the reviewer fail once; returns the list of roles that ran."""
    roles = []
    real = agents.run
    state = {"fail": True}

    def run(agent, role, *args, **kwargs):
        roles.append(role)
        if role == "reviewer" and state["fail"]:
            raise RuntimeError("[WinError 206] The filename or extension is too long")
        return real(agent, role, *args, **kwargs)

    monkeypatch.setattr(agents, "run", run)
    return roles, state


def wait_status(task_id, status, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if store.get(task_id)["status"] == status:
            return
        time.sleep(0.1)
    raise AssertionError(f"{task_id} is {store.get(task_id)['status']}, wanted {status}")


def test_error_task_stays_in_current_with_reason(repo, monkeypatch):
    crash_review(monkeypatch)
    task_id = store.new_id()
    with pytest.raises(RuntimeError):
        task_id = graph.start("Create hello.txt", repo, "fake", "fake")
    row = store.all_tasks(10)[0]
    assert row["status"] == "error"
    data = server._row(row)
    assert data["attention"]["text"] == "The prompt was too long for the command line"
    assert "WinError 206" in data["attention"]["detail"]
    ui = (Path(server.__file__).parent / "ui" / "interface.js").read_text(encoding="utf-8")
    closed = ui.split("const CLOSED_TASK = new Set([", 1)[1].split("]", 1)[0]
    for status in ("error", "failed", "merge_failed", "no_changes"):
        assert f'"{status}"' not in closed
    assert graph.pending_node(row["id"]) == "review"


def test_resume_step_reruns_only_review(repo, monkeypatch):
    roles, state = crash_review(monkeypatch)
    with pytest.raises(RuntimeError):
        graph.start("Create hello.txt", repo, "fake", "fake")
    task_id = store.all_tasks(10)[0]["id"]
    assert roles.count("worker") == 1
    state["fail"] = False
    assert graph.check_decision(task_id, "resume_step")["id"] == task_id
    graph.resume_step(task_id)
    assert roles.count("worker") == 1  # worker never re-ran
    assert roles.count("reviewer") == 2
    assert store.get(task_id)["status"] == "awaiting_approval"


def test_resume_step_refused_without_pending_step(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)  # paused at approval
    with pytest.raises(ValueError):
        graph.check_decision(task_id, "resume_step")


def test_pending_approve_after_restart_merges_once(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    assert store.get(task_id)["status"] == "awaiting_approval"
    server.queue_approve(task_id)
    assert server.pending_approve_path().exists()
    assert server.run_pending_approve() == task_id
    assert not server.pending_approve_path().exists()
    wait_status(task_id, "merged")
    assert server.run_pending_approve() is None  # flag was cleared: nothing happens twice
    assert (repo / "hello.txt").exists()


def test_queue_approve_can_be_cancelled(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    server.queue_approve(task_id)
    server.queue_approve(task_id, cancel=True)
    assert server.run_pending_approve() is None
    assert store.get(task_id)["status"] == "awaiting_approval"


@pytest.mark.parametrize("raw,status,text,action", [
    ("[WinError 206] The filename or extension is too long", "error",
     "The prompt was too long for the command line", "Resume (fixed in Nexo)"),
    ("Command line is too long", "error", "The prompt was too long for the command line", "Resume (fixed in Nexo)"),
    ("You have hit your usage limit. Resets 5pm", "error", "Quota reached: resume after 5pm or retry with another agent", None),
    ("tool call was denied: permission denied", "failed", "The agent was not allowed to run a tool", None),
    ("Nexo's code changed since this window started: restart to load it", "merge_failed",
     "Nexo's code changed since this window started", "Restart & merge"),
    (runtime.STALE_MESSAGE, "merge_failed",
     "Nexo's code changed since this window started", "Restart & merge"),
    ("boom", "error", "The task stopped with an error", None),
    ("", "no_changes", "The worker made no changes", None),
])
def test_error_mapping(raw, status, text, action):
    info = graph.explain_error(raw, status)
    assert info["text"] == text and info["detail"] == raw
    if action:
        assert info["action"] == action
    assert info["action"]
