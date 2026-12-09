"""Automatic routing: pure scoring with fake data (no tokens, no real agents)."""

import json

import pytest

from nexo import graph, roles, routing, store, trail


def board(worker=(), reviewer=(), by_kind=None):
    def rows(items):
        return [{"candidate": c, "n": n, "score": s} for c, n, s in items]
    return {"worker": rows(worker), "reviewer": rows(reviewer),
            "by_kind": {role: {kind: rows(items) for kind, items in kinds.items()}
                        for role, kinds in (by_kind or {}).items()}}


COSTS = {"claude:haiku": 1.0, "claude:opus": 3.0, "codex:default": 2.0, "kimi:default": 2.0}
PREF = {"agent": "claude", "model": "opus", "effort": "high"}
TEXT = "Fix the off-by-one in the API pagination endpoint"


def test_limited_agent_is_never_chosen():
    scores = board(worker=[("claude:haiku", 9, 99), ("claude:opus", 9, 99), ("codex:default", 9, 40)])
    usage = {"claude": "limited", "codex": "ok", "kimi": "unavailable"}
    pick = routing.route({"text": TEXT}, "worker", scores, usage, COSTS, preference=PREF)
    assert pick["agent"] == "codex"
    assert all(a["agent"] not in ("claude", "kimi") for a in pick["alternatives"])
    assert "limit reached" in pick["reason"]


def test_all_blocked_keeps_preference_and_says_so():
    pick = routing.route({"text": TEXT}, "worker", board(), {"claude": "limited", "codex": "limited",
                                                            "kimi": "limited"}, COSTS, preference=PREF)
    assert pick["available"] is False and pick["agent"] == "claude"
    assert "no candidate available" in pick["reason"]


def test_reserve_is_penalized():
    costs = {"codex:default": 2.0, "kimi:default": 2.0}
    scores = board(worker=[("codex:default", 5, 80), ("kimi:default", 5, 70)])
    pick = routing.route({"text": TEXT}, "worker", scores, {"codex": "reserve", "kimi": "ok"}, costs)
    assert pick["agent"] == "kimi"
    assert "quota ok" in pick["reason"]
    # Without the reserve, the better codex wins.
    assert routing.route({"text": TEXT}, "worker", scores, {"codex": "ok", "kimi": "ok"}, costs)["agent"] == "codex"


def test_reviewer_differs_from_worker():
    scores = board(reviewer=[("claude:opus", 9, 99), ("codex:default", 9, 60)])
    task = {"text": TEXT, "worker": {"agent": "claude", "model": "opus"}}
    pick = routing.route(task, "reviewer", scores, {}, COSTS, preference=PREF)
    assert (pick["agent"], pick["model"]) != ("claude", "opus")
    assert all((a["agent"], a["model"]) != ("claude", "opus") for a in pick["alternatives"])


def test_small_task_picks_cheaper_of_equal_quality():
    scores = board(worker=[("claude:haiku", 5, 80), ("claude:opus", 5, 80)])
    costs = {"claude:haiku": 1.0, "claude:opus": 3.0}
    pick = routing.route({"text": TEXT, "estimate": "S"}, "worker", scores, {"claude": "ok"}, costs)
    assert (pick["agent"], pick["model"]) == ("claude", "haiku")
    assert "cheapest" in pick["reason"]


def test_git_work_prefers_the_stronger_model():
    scores = board(worker=[("claude:haiku", 5, 80), ("claude:opus", 5, 80)])
    costs = {"claude:haiku": 1.0, "claude:opus": 3.0}
    pick = routing.route({"text": "Resolve merge conflicts in the queue tick", "estimate": "S"}, "worker",
                         scores, {"claude": "ok"}, costs)
    assert pick["model"] == "opus" and pick["kind"] == "git"


def test_escalation_after_failed_round_picks_stronger():
    scores = board(worker=[("claude:haiku", 5, 80), ("claude:opus", 5, 80)])
    costs = {"claude:haiku": {"cost": 1.0, "efforts": ["low", "medium", "high"]},
             "claude:opus": {"cost": 3.0, "efforts": ["low", "medium", "high"]}}
    first = routing.route({"text": TEXT, "estimate": "S"}, "worker", scores, {}, costs)
    assert first["model"] == "haiku"
    again = routing.route({"text": TEXT, "estimate": "S", "escalate": 1,
                           "current": {"agent": "claude", "model": "haiku"}}, "worker", scores, {}, costs)
    assert again["model"] == "opus"
    assert "escalated after 1 failed round" in again["reason"]
    assert again["effort"] == "medium"  # one step above the S default


def test_low_data_uses_the_role_preference():
    scores = board(worker=[("claude:haiku", 2, 99), ("codex:default", 1, 99)])
    pick = routing.route({"text": TEXT, "estimate": "S"}, "worker", scores, {}, COSTS, preference=PREF)
    assert (pick["agent"], pick["model"], pick["effort"]) == ("claude", "opus", "high")
    assert "too little history" in pick["reason"] and "preference" in pick["reason"]


def test_reason_text_and_alternatives_present():
    scores = board(by_kind={"worker": {"ui": [("codex:default", 4, 90)]}},
                   worker=[("codex:default", 8, 60), ("kimi:default", 8, 70)])
    pick = routing.route({"text": "Add a button to the dashboard header (css + js)"}, "worker",
                         scores, {"codex": "ok", "kimi": "conserve"}, {"codex:default": 2.0, "kimi:default": 2.0})
    assert pick["agent"] == "codex" and pick["kind"] == "ui"
    assert "90% on ui (n=4)" in pick["reason"] and "quota ok" in pick["reason"]
    assert pick["alternatives"] and pick["alternatives"][0]["agent"] == "kimi"


def test_advisor_picks_fastest_and_think_harder_escalates():
    usage = {"claude": "ok", "codex": "ok", "kimi": "reserve"}
    cheap = routing.route({"text": ""}, "advisor", board(), usage, COSTS, preference=PREF)
    assert (cheap["agent"], cheap["model"]) == ("claude", "haiku")
    harder = routing.route({"text": "", "escalate": 2}, "advisor", board(), usage, COSTS, preference=PREF)
    assert harder["model"] == "opus"


@pytest.mark.parametrize("text,kind", [
    ("Fix the dashboard CSS for the header", "ui"),
    ("Add pytest coverage for the fixtures", "tests"),
    ("Refactor and rename the helpers", "refactor"),
    ("Rebase the branch and resolve merge conflicts", "git"),
    ("Add an API endpoint in server.py", "backend"),
])
def test_classify(text, kind):
    assert routing.classify(text) == kind


def test_roles_mode_defaults_and_save():
    assert roles.modes() == {"advisor": "auto", "planner": "fixed", "worker": "auto", "reviewer": "auto"}
    saved = roles.save("worker", "claude", "opus", "high", mode="fixed")
    assert saved["worker"]["mode"] == "fixed" and roles.mode("worker") == "fixed"
    roles.save("worker", "codex")  # keeps the saved mode
    assert roles.mode("worker") == "fixed"
    with pytest.raises(ValueError):
        roles.save("worker", "claude", mode="sometimes")


def test_scoreboard_keeps_per_kind_stats(repo):
    from nexo import insights

    for i in range(3):
        tid = graph.create(f"Fix dashboard css button {i}", repo, "fake", None)
        store.update(tid, status="merged", rounds=1, worker_seconds=10)
    tid = graph.create("Add pytest coverage", repo, "fake", None)
    store.update(tid, status="failed", rounds=1)
    data = insights.scoreboard()
    ui = data["by_kind"]["worker"]["ui"][0]
    assert ui["candidate"] == "fake:default" and ui["n"] == 3 and ui["success"] == 1.0
    assert data["by_kind"]["worker"]["tests"][0]["n"] == 1


def test_route_on_start_stores_choice_reason_and_trail(repo, monkeypatch):
    tid = graph.create("Fix pagination", repo, "claude", "codex",
                       options={"auto_worker": True, "auto_reviewer": True})
    calls = []

    def fake_live(role, task, exclude=()):
        calls.append((role, task))
        if role == "worker":
            return {"agent": "kimi", "model": "", "effort": "", "reason": "S backend task; quota ok",
                    "alternatives": [], "kind": "backend", "size": "S", "available": True}
        return {"agent": "claude", "model": "haiku", "effort": "low", "reason": "reviewer reason",
                "alternatives": [], "kind": "backend", "size": "S", "available": True}

    monkeypatch.setattr(routing, "live", fake_live)
    graph.route_on_start(tid)
    row = store.get(tid)
    opts = store.options(row)
    assert (row["agent"], row["reviewer"], row["reviewer_model"]) == ("kimi", "claude", "haiku")
    assert opts["route_reason"] == "S backend task; quota ok" and opts["reviewer_effort"] == "low"
    assert opts["routed"] is True
    assert calls[1][1]["worker"] == {"agent": "kimi", "model": ""}
    with store.connect() as conn:
        summaries = [r["summary"] for r in conn.execute(
            "SELECT summary FROM task_events WHERE task_id=? AND kind='routed'", (tid,))]
    assert any(s.startswith("Worker routed to Kimi") and "because S backend task" in s for s in summaries)
    graph.route_on_start(tid)  # resolved once
    assert len(calls) == 2


def test_fixed_tasks_are_not_routed(repo, monkeypatch):
    tid = graph.create("Fix pagination", repo, "fake", None)
    monkeypatch.setattr(routing, "live", lambda *a, **k: pytest.fail("must not route"))
    graph.route_on_start(tid)
    assert store.get(tid)["agent"] == "fake"


def test_create_without_workers_or_reviewer_fills_both_from_roles(repo, monkeypatch):
    from nexo import server

    roles.save("worker", "claude", "sonnet", "medium")
    roles.save("reviewer", "codex", "gpt-x", "high")
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    [tid] = server._create_tasks({"task": "Do it", "repo": str(repo), "backlog": True})
    row = store.get(tid)
    opts = store.options(row)
    assert (row["agent"], row["model"], opts["effort"]) == ("claude", "sonnet", "medium")
    assert (row["reviewer"], row["reviewer_model"], opts["reviewer_effort"]) == ("codex", "gpt-x", "high")
    assert opts["auto_worker"] is True and opts["auto_reviewer"] is True
    [tid] = server._create_tasks({"task": "Do it", "repo": str(repo), "reviewer": None, "backlog": True})
    assert store.get(tid)["reviewer"] == "codex"

    # Explicit choices stay fixed; an explicit empty reviewer means no review.
    [tid] = server._create_tasks({"task": "Do it", "repo": str(repo), "agent": "fake", "reviewer": "",
                                  "backlog": True})
    row = store.get(tid)
    assert row["reviewer"] is None and not store.options(row).get("auto_worker")

    roles.save("worker", "claude", "sonnet", "medium", mode="fixed")
    roles.save("reviewer", "codex", "gpt-x", "high", mode="fixed")
    [tid] = server._create_tasks({"task": "Do it", "repo": str(repo), "backlog": True})
    opts = store.options(store.get(tid))
    assert store.get(tid)["reviewer"] == "codex" and "auto_worker" not in opts and "auto_reviewer" not in opts


def test_preview_fixed_role_reports_saved_choice():
    roles.save("worker", "claude", "opus", "high", mode="fixed")
    got = routing.preview("worker")
    assert (got["agent"], got["model"], got["mode"]) == ("claude", "opus", "fixed")
    assert got["reason"]
