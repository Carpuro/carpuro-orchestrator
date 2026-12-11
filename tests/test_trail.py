import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nexo import config, gitops, graph, store, trail


def test_review_changes_auto_fix_and_owner_decision(repo):
    task_id = graph.start("Create hello.txt REVIEW_ONCE", repo, "fake", "fake",
                          options={"check_cmd": f'"{sys.executable}" -c "print(123)"'})
    assert store.get(task_id)["rounds"] == 2
    graph.resume(task_id, "approve", "Ready to ship")
    events = trail.events(task_id)
    assert [(e["actor"], e["kind"], e["round"]) for e in events] == [
        ("owner", "created", 0),
        ("worker", "started", 1), ("worker", "process_started", 1),
        ("worker", "process_exited", 1), ("worker", "finished", 1),
        ("checks", "check_started", 1), ("checks", "check", 1), ("reviewer", "verdict", 1),
        ("orchestrator", "auto_fix", 1),
        ("worker", "started", 2), ("worker", "process_started", 2),
        ("worker", "process_exited", 2), ("worker", "finished", 2),
        ("checks", "check_started", 2), ("checks", "check", 2), ("reviewer", "verdict", 2),
        ("owner", "decision", 2), ("orchestrator", "merge", 2),
    ]
    reviews = [e for e in events if e["actor"] == "reviewer"]
    assert [e["data"]["verdict"] for e in reviews] == ["CHANGES", "APPROVE"]
    assert "Please revise hello.txt" in reviews[0]["body"]
    assert "Ready to ship" == events[-2]["body"]
    finished = [e for e in events if e["actor"] == "worker" and e["kind"] == "finished"]
    assert len(finished) == 2
    assert "hello.txt" in finished[0]["body"] and "1 insertion" in finished[0]["body"]
    assert "1 deletion" in finished[1]["body"]
    checks = [e for e in events if e["kind"] == "check"]
    starts = [e for e in events if e["kind"] == "check_started"]
    assert [e["data"]["identity"] for e in checks] == [e["data"]["identity"] for e in starts]


def test_full_review_and_recommendations_are_preserved(repo):
    advice = {"items": [{"field": "worker", "reason": "Recommended", "applied": True}]}
    task_id = graph.create("hello", repo, "fake", "fake", advice=advice,
                           plan={"original": "rough idea", "planner": "fake"})
    comments = "Beginning of review\n" + "Important detail\n" * 800 + "VERDICT: CHANGES"
    trail.add(f"task:{task_id}", "reviewer", "verdict", "CHANGES", comments,
              {"round": 1, "verdict": "CHANGES"}, "fake")
    events = trail.events(task_id)
    assert [e["actor"] for e in events] == ["owner", "advisor", "planner", "reviewer"]
    assert events[-1]["body"] == comments
    with store.connect() as conn:
        assert conn.execute("SELECT body FROM task_events WHERE actor='reviewer'").fetchone()[0] == comments


def test_backfill_from_logs_is_ordered_and_idempotent(repo):
    task_id = graph.create("old task", repo, "fake", "fake")
    with store.connect() as conn:
        conn.execute("DELETE FROM task_events WHERE task_id=?", (task_id,))
    store.update(task_id, status="merged", rounds=2, verdict="APPROVE", check_status="passed", note="Old outcome")
    logs = config.logs_dir(task_id)
    for round_, verdict in ((1, "CHANGES"), (2, "APPROVE")):
        (logs / f"worker-{round_}.log").write_text(f"worker {round_}", encoding="utf-8")
        (logs / f"check-{round_}.log").write_text("$ check\nexit 0", encoding="utf-8")
        (logs / f"review-{round_}.log").write_text(f"Full comments {round_}\nVERDICT: {verdict}", encoding="utf-8")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(trail.events, [task_id, task_id]))
    assert results[0] == results[1]
    assert [e["data"]["verdict"] for e in results[0] if e["actor"] == "reviewer"] == ["CHANGES", "APPROVE"]
    assert "Full comments 1" in results[0][3]["body"]
    assert all(e["data"]["backfilled"] for e in results[0])
    assert trail.events(task_id) == results[0]


def test_backfill_counts_immutable_check_runs_without_latest_alias_duplicate(repo):
    task_id = graph.create("old task", repo, "fake", None)
    with store.connect() as conn:
        conn.execute("DELETE FROM task_events WHERE task_id=?", (task_id,))
    logs = config.logs_dir(task_id)
    for name, body in (("check-1.log", "latest"),
                       ("check-1-012345abcdef-01234567.log", "first run"),
                       ("check-1-abcdef012345-76543210.log", "latest")):
        (logs / name).write_text(body)
    checks = [e for e in trail.events(task_id) if e["actor"] == "checks"]
    assert len(checks) == 2
    assert sorted(e["body"] for e in checks) == ["first run", "latest"]
    assert all(e["data"]["backfilled"] for e in checks)


def test_backfill_without_logs_uses_available_fields(repo):
    task_id = graph.create("old task", repo, "fake", "fake")
    with store.connect() as conn:
        conn.execute("DELETE FROM task_events WHERE task_id=?", (task_id,))
    store.update(task_id, status="merge_failed", verdict="CHANGES", check_status="failed", note="Conflict in hello.txt")
    events = trail.events(task_id)
    assert [e["actor"] for e in events] == ["owner", "checks", "reviewer", "orchestrator"]
    assert events[-1]["body"] == "Conflict in hello.txt"


@pytest.mark.parametrize("action", ["revise", "reject"])
def test_owner_feedback_is_recorded(repo, action):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    graph.resume(task_id, action, "Owner feedback")
    decisions = [e for e in trail.events(task_id) if e["actor"] == "owner" and e["kind"] == "decision"]
    assert len(decisions) == 1
    assert decisions[0]["data"]["action"] == action
    assert decisions[0]["body"] == "Owner feedback"


def test_failed_merge_records_conflicts(repo, monkeypatch):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    def fail(*args, **kwargs):
        raise gitops.GitError("CONFLICT: hello.txt")
    monkeypatch.setattr(gitops, "merge", fail)
    graph.resume(task_id, "approve")
    event = trail.events(task_id)[-1]
    assert event["kind"] == "merge" and "CONFLICT: hello.txt" in event["body"]
    assert store.get(task_id)["status"] == "merge_failed"


def test_resuming_old_task_backfills_before_new_decision(repo):
    task_id = graph.create("old task", repo, "fake", "fake")
    with store.connect() as conn:
        conn.execute("DELETE FROM task_events WHERE task_id=?", (task_id,))
    store.update(task_id, status="merge_failed", rounds=1, verdict="CHANGES", note="Old review")
    trail.add(task_id, "owner", "decision", "Owner: resolve", "Keep both changes",
              {"round": 1, "action": "resolve"})
    events = trail.events(task_id)
    assert events[0]["kind"] == "created" and events[0]["data"]["backfilled"]
    assert events[-2]["kind"] == "status"
    assert events[-1]["body"] == "Keep both changes"
    assert len([e for e in events if e["kind"] == "created"]) == 1


def test_conflict_resolution_is_recorded_in_order(repo):
    task_id = graph.start("Create hello.txt RESOLVE_REBASE", repo, "fake", "fake")
    (repo / "hello.txt").write_text("owner version\n", encoding="utf-8")
    gitops.commit_all(repo, "Owner adds hello")
    graph.resume(task_id, "approve")
    graph.recover(task_id, "resolve")
    events = trail.events(task_id)
    failed = next(i for i, e in enumerate(events) if e["summary"] == "Merge failed")
    assert events[failed]["data"]["conflicts"] == ["hello.txt"]
    assert "Conflicting files:\n- hello.txt" in events[failed]["body"]
    assert events[failed + 1]["kind"] == "rebase"
    assert events[failed + 1]["data"]["action"] == "resolve"
    assert not any(e["kind"] == "started" and e["round"] == 2 for e in events)
    assert store.get(task_id)["verdict"] is None
    assert store.get(task_id)["status"] == "awaiting_approval"


def test_advisor_recommended_values_are_readable(repo):
    values = {
        "workers": [{"agent": "fake", "model": "worker-model", "effort": "high"}],
        "reviewer": {"agent": "fake", "model": "review-model"},
        "check_cmd": "python -m pytest -q", "max_rounds": 4, "timeout_min": 45,
        "auto_merge": False,
    }
    advice = {"items": [{"field": field, "label": field, "value": value,
                         "reason": "Test recommendation", "applied": field == "workers"}
                        for field, value in values.items()]}
    task_id = graph.create("hello", repo, "fake", None, advice=advice)
    event = next(e for e in trail.events(task_id) if e["actor"] == "advisor")
    for expected in ("worker-model", "review-model", "high", "python -m pytest -q",
                     "max_rounds: 4", "timeout_min: 45", "auto_merge: false", "Applied", "Suggested"):
        assert expected in event["body"]


def test_zero_token_recovery_records_update_without_a_worker_round(repo, monkeypatch):
    from nexo import agents
    task_id = graph.start("Create hello.txt", repo, "fake", "fake")
    (repo / "hello.txt").write_text("owner version\n", encoding="utf-8")
    gitops.commit_all(repo, "Owner adds hello")
    graph.resume(task_id, "approve")
    monkeypatch.setattr(agents, "run", lambda *a, **k: pytest.fail("No worker round expected"))
    graph.recover(task_id, "resolve")
    events = trail.events(task_id)
    assert any(e["kind"] == "rebase" and e["summary"] == "Update from main" for e in events)
    assert not any(e["actor"] == "worker" and e["round"] == 2 for e in events)
    assert store.get(task_id)["status"] == "awaiting_approval"
