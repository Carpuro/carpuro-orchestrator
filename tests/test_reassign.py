import json
from pathlib import Path

import pytest

from nexo import coord, gitops, graph, server, store, trail, work


def test_reassign_executes_one_task_on_preserved_branch(repo, monkeypatch):
    original = work.start(repo, "claude", "Create hello.txt and preserve prior work")
    wt = Path(original["worktree"])
    (wt / "prior.txt").write_text("pending progress\n", encoding="utf-8")
    coord.handoff(original["id"], "claude", "Prior work ready; finish hello.txt")
    coord.claim(str(repo), "claude", ["hello.txt"], work_id=original["id"])
    launched = []

    def launch(task_id, fn, *args):
        launched.append(task_id)
        assert work.get(original["id"])["status"] == "superseded"
        assert coord.active_claims(str(repo)) == []
        fn(*args)

    monkeypatch.setattr(server, "_in_background", launch)
    replacement = work.reassign(original["id"], "fake", "Finish and verify")
    assert launched == [replacement["id"]]
    assert len(store.all_tasks()) == 1
    assert replacement["status"] == "awaiting_approval"
    assert replacement["agent"] == "fake"
    assert replacement["branch"] == original["branch"]
    assert replacement["worktree"] == original["worktree"]
    assert replacement["base"] == original["base"]
    assert json.loads(replacement["superseded_work"]) == [original["id"]]
    assert original["intent"] in replacement["task"]
    assert "Prior work ready" in replacement["task"]
    assert "Finish and verify" in replacement["task"]
    assert (wt / "prior.txt").read_text(encoding="utf-8") == "pending progress\n"
    assert (wt / "hello.txt").exists()
    assert "prior.txt" in gitops.git("diff", "--name-only", f"{original['base']}...HEAD", cwd=wt)
    assert work.items(str(repo)) == []
    assert coord.inbox(str(repo), "claude")[0]["body"].startswith("Stop this work:")
    events = [event for event in trail.events(replacement["id"]) if event["kind"] == "reassigned"]
    assert len(events) == 1
    assert events[0]["data"]["work_id"] == original["id"]
    assert events[0]["data"]["task_id"] == replacement["id"]
    assert replacement["id"] in work.get(original["id"])["note"]
    with pytest.raises(ValueError, match="superseded"):
        work.reassign(original["id"], "fake")
    assert launched == [replacement["id"]]
    assert len(store.all_tasks()) == 1
    graph.resume(replacement["id"], "approve")
    assert store.get(replacement["id"])["status"] == "merged"
    assert json.loads(store.get(replacement["id"])["superseded_work"]) == [original["id"]]
    assert (repo / "prior.txt").exists()
    assert (repo / "hello.txt").exists()


def test_invalid_reassign_does_not_retire_original(repo):
    original = work.start(repo, "fake", "Keep working")
    coord.claim(str(repo), "fake", ["hello.txt"], work_id=original["id"])
    with pytest.raises(ValueError, match="another agent"):
        work.reassign(original["id"], "fake")
    assert work.get(original["id"])["status"] == "active"
    assert coord.active_claims(str(repo))
    assert store.all_tasks() == []


def test_reassign_launch_failure_is_visible_and_does_not_duplicate(repo, monkeypatch):
    original = work.start(repo, "claude", "Finish feature")

    def fail(*args):
        raise RuntimeError("thread failed")

    monkeypatch.setattr(server, "_in_background", fail)
    with pytest.raises(RuntimeError, match="thread failed"):
        work.reassign(original["id"], "fake")
    replacement, = store.all_tasks()
    assert replacement["status"] == "error"
    assert "thread failed" in replacement["note"]
    assert work.get(original["id"])["status"] == "superseded"
    with pytest.raises(ValueError, match="superseded"):
        work.reassign(original["id"], "fake")
    assert len(store.all_tasks()) == 1
