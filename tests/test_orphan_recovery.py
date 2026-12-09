"""Restart recovery uses real persisted graph checkpoints and fake agents only."""
import logging
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo import graph, server, store, trail
from nexo.proc import HIDDEN


@pytest.fixture
def startup(monkeypatch):
    monkeypatch.setattr(server, "_recovered_startup", False)
    monkeypatch.setattr(server, "_queue_thread", None)
    monkeypatch.setattr(server, "_queue_stop", None)
    monkeypatch.setattr(server, "_active", set())
    monkeypatch.setattr(server, "_queue_runner", lambda stop: stop.wait(10))
    yield SimpleNamespace()
    if server._queue_stop:
        server._queue_stop.set()
        server._queue_thread.join(5)
    # Do not let a background graph keep using the next test's fake home.
    for thread in threading.enumerate():
        if thread.name.startswith("nexo-"):
            thread.join(5)


def crash_at(monkeypatch, node):
    original = getattr(graph, node)

    def interrupted(state):
        if node == "work":
            store.update(state["task_id"], status="working (round 1)", rounds=1)
        raise SystemExit("simulated process exit")

    monkeypatch.setattr(graph, node, interrupted)
    return original


def join_task(task_id):
    for thread in threading.enumerate():
        if thread.name == f"nexo-{task_id}":
            thread.join(15)
            assert not thread.is_alive()
    assert task_id not in server._active


def test_startup_resumes_checks_once_without_repeating_worker(repo, monkeypatch, startup, caplog):
    checks = crash_at(monkeypatch, "checks")
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    with pytest.raises(SystemExit):
        graph.execute(task_id)
    store.update(task_id, status="checking")
    assert graph.pending_node(task_id) == "checks"
    monkeypatch.setattr(graph, "checks", checks)
    monkeypatch.setattr(graph, "work", lambda state: pytest.fail("Worker was repeated"))
    with caplog.at_level(logging.INFO):
        server.start_background(startup)
        join_task(task_id)
        server.start_background(startup)
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert sum("resuming task" in record.message for record in caplog.records) == 1
    events = trail.events(f"task:{task_id}")
    assert sum(event["kind"] == "note" for event in events) == 1


def test_interrupted_worker_needs_owner_and_resumes_in_new_round(repo, monkeypatch, startup):
    work = crash_at(monkeypatch, "work")
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    with pytest.raises(SystemExit):
        graph.execute(task_id)
    assert graph.pending_node(task_id) == "work"
    server.start_background(startup)
    row = store.get(task_id)
    assert row["status"] == "interrupted"
    assert server._row(row)["attention"]
    assert task_id not in server._active
    assert not (Path(row["worktree"]) / "hello.txt").exists()
    assert graph.check_decision(task_id, "discard")["id"] == task_id
    with pytest.raises(ValueError):
        graph.check_decision(task_id, "resume_step")
    monkeypatch.setattr(graph, "work", work)
    graph.check_decision(task_id, "retry")
    graph.retry(task_id)
    resumed = store.get(task_id)
    assert resumed["status"] == "awaiting_approval"
    assert resumed["rounds"] == 2
    assert resumed["worktree"] == row["worktree"]


def test_active_tasks_are_untouched_and_recovery_runs_once(repo, monkeypatch, startup):
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    server._active.add(task_id)
    server.start_background(startup)
    assert store.get(task_id)["status"] == "queued"
    server._active.remove(task_id)
    server.start_background(startup)
    assert store.get(task_id)["status"] == "queued"


def test_unstarted_queue_entry_is_left_for_queue_runner(repo, startup):
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    working_without_ckpt = graph.create("Create world.txt", repo, "fake", None)
    store.update(working_without_ckpt, status="working (round 1)")
    assert graph.pending_node(task_id) is None
    server.start_background(startup)
    assert store.get(task_id)["status"] == "queued"
    assert task_id not in server._active
    assert store.get(working_without_ckpt)["status"] == "interrupted"
    graph.discard_failed(working_without_ckpt)
    assert store.get(working_without_ckpt)["status"] == "rejected"
    graph.execute(task_id)
    assert store.get(task_id)["status"] == "awaiting_approval"


@pytest.mark.parametrize("node", ["auto_conflict", "check_feedback", "review_feedback", "set_feedback"])
def test_worker_bound_checkpoints_require_owner_resume(repo, monkeypatch, startup, node):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    saver = graph._saver()
    try:
        # Persist an actual checkpoint with the selected node pending.
        workflow = graph.build(saver)
        if node == "auto_conflict":
            workflow.update_state(graph._thread(task_id), {"decision": {"retry_conflicts": True}}, as_node="merge")
        elif node == "set_feedback":
            workflow.update_state(graph._thread(task_id), {"decision": {"action": "revise"}}, as_node="approval")
        else:
            predecessor = "checks" if node == "check_feedback" else "review"
            updates = {"check_ok": False} if predecessor == "checks" else {"verdict": "CHANGES"}
            workflow.update_state(graph._thread(task_id), updates, as_node=predecessor)
    finally:
        saver.conn.close()
    assert graph.pending_node(task_id) == node
    store.update(task_id, status="working")
    monkeypatch.setattr(graph, "work", lambda state: pytest.fail("Worker was repeated"))
    monkeypatch.setattr(graph, node, lambda state: pytest.fail("Worker-bound step was repeated"))
    server.start_background(startup)
    assert store.get(task_id)["status"] == "interrupted"
    assert task_id not in server._active


def test_approval_checkpoint_cannot_be_resumed_as_failed_step(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    store.update(task_id, status="error")
    assert graph.pending_node(task_id) is None
    with pytest.raises(ValueError, match="no pending step"):
        graph.check_decision(task_id, "resume_step")


@pytest.mark.parametrize("finish_recovery_first", [False, True])
def test_pending_approve_does_not_replay_recovered_merge(repo, monkeypatch, startup, finish_recovery_first):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    crash_at(monkeypatch, "merge")
    with pytest.raises(SystemExit):
        graph.resume(task_id, "approve")
    store.update(task_id, status="merging")
    assert graph.pending_node(task_id) == "merge"
    server.queue_approve(task_id)
    calls = []
    entered, release = threading.Event(), threading.Event()

    def recovered_merge(state):
        calls.append(state["task_id"])
        entered.set()
        assert release.wait(5)
        # Simulate recovery returning to owner review after merge recovery.
        # A stale pending approve must not approve this new decision.
        store.update(task_id, status="awaiting_approval")
        return {"decision": {}}

    monkeypatch.setattr(graph, "merge", recovered_merge)
    if finish_recovery_first:
        release.set()
        monkeypatch.setattr(server, "_in_background", lambda task_id, fn, *args: fn(*args))
    try:
        server.start_background(startup)
        assert entered.wait(5)
    finally:
        release.set()
        join_task(task_id)
    assert calls == [task_id]
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert not server.pending_approve_path().exists()


@pytest.mark.parametrize("status", [
    "queued", "preparing", "working", "working (round 2)", "committing",
    "checking", "reviewing", "auto-resolving conflicts (round 1)", "merging",
])
def test_running_states_are_recovered_but_idle_states_are_untouched(repo, monkeypatch, startup, status):
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    store.update(task_id, status=status)
    idle_id = graph.create("Create hello.txt", repo, "fake", None, backlog=True)
    monkeypatch.setattr(graph, "pending_node", lambda task_id: "work")
    server.start_background(startup)
    assert store.get(task_id)["status"] == "interrupted"
    assert store.get(idle_id)["status"] == "backlog"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_interrupted_ui_stays_in_current_and_offers_new_round_resume():
    ui = Path(server.__file__).parent / "ui"
    interface = (ui / "interface.js").read_text(encoding="utf-8")
    # After the index.html split, page code lives in ui/js/*.js; search the page and every script.
    page = "\n".join(f.read_text(encoding="utf-8") for f in [ui / "index.html", *sorted((ui / "js").glob("*.js"))])
    closed = "const CLOSED_TASK" + interface.split("const CLOSED_TASK", 1)[1].split(";", 1)[0] + ";"
    attention = "const ATTENTION_TASK" + interface.split("const ATTENTION_TASK", 1)[1].split(";", 1)[0] + ";"
    recovery = "function taskRecoveryBox" + page.split("function taskRecoveryBox", 1)[1].split("\nfunction ", 1)[0]
    script = closed + attention + recovery + r'''
const assert = require('node:assert/strict');
assert.equal(CLOSED_TASK.has('interrupted'), false);
assert.equal(ATTENTION_TASK.has('interrupted'), true);
const drafts = {};
function el(tag, cls, text) {
  return {tag, text, children: [], append(...items) {this.children.push(...items);}};
}
const box = taskRecoveryBox({id:'12345678',status:'interrupted',running:false});
const nodes = [];
function walk(node) {if (!node || typeof node !== 'object') return; nodes.push(node); (node.children || []).forEach(walk);}
walk(box);
assert(nodes.some(n => n.text === 'Resume (new round, same worktree)'));
assert(nodes.some(n => n.text === 'Discard'));
assert(!nodes.some(n => /re-runs only/.test(n.text || '')));
'''
    result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert result.returncode == 0, result.stderr
