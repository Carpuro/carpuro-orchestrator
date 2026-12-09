"""Reviewer quota recovery uses fake agents only, never paid model calls."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from nexo import agents, availability, graph, roles, store, trail, usage


@pytest.fixture
def reviewers(monkeypatch):
    names = ["fake", "review-primary", "review-first", "review-second"]
    for name in names[1:]:
        monkeypatch.setitem(agents.AGENTS, name, replace(agents.get("fake"), name=name))
    monkeypatch.setattr(agents, "names", lambda: names)
    available = {name: {"installed": True, "signed_in": True} for name in names}
    monkeypatch.setattr(availability, "snapshot", lambda: available)
    monkeypatch.setattr(usage, "READERS", {})
    calls, events = [], []
    original_run = agents.run
    failures = set()

    def run(agent, role, prompt, *args, **kwargs):
        if role == "reviewer":
            calls.append((agent.name, kwargs.get("opts")))
            if agent.name in failures:
                return SimpleNamespace(exit_code=1, output="Usage limit reached\nVERDICT: APPROVE")
        return original_run(agent, role, prompt, *args, **kwargs)

    monkeypatch.setattr(agents, "run", run)
    monkeypatch.setattr(trail, "safe_add", lambda *args, **kwargs: events.append((args, kwargs)))
    return SimpleNamespace(calls=calls, events=events, failures=failures, available=available)


def test_reviewer_limit_falls_back_and_preserves_verdict(repo, reviewers):
    reviewers.failures.add("review-primary")
    roles.save("reviewer", "review-primary", fallback=[{"agent": "review-first", "model": "chosen-model"}])
    task = graph.start("Create hello.txt", repo, "fake", "review-primary")
    row = store.get(task)
    assert row["status"] == "awaiting_approval"
    assert row["verdict"] == "APPROVE"
    assert "Reviewer review-primary hit its limit; reviewed by review-first" in row["note"]
    assert [name for name, _ in reviewers.calls] == ["review-primary", "review-first"]
    assert reviewers.calls[-1][1]["model"] == "chosen-model"
    assert any("reviewed by review-first" in str(event) for event in reviewers.events)
    assert any(args[1:3] == ("reviewer", "verdict") and args[-1] == "review-first"
               for args, _ in reviewers.events)


@pytest.mark.parametrize("level", ["limited", "reserve"])
def test_preflight_limit_skips_primary(repo, reviewers, monkeypatch, level):
    original = usage.status

    def status(name, model=None):
        if name == "review-primary":
            return {"level": level, "headroom": 0}
        return original(name, model)

    monkeypatch.setattr(usage, "status", status)
    task = graph.start("Create hello.txt", repo, "fake", "review-primary")
    assert store.get(task)["verdict"] == "APPROVE"
    assert [name for name, _ in reviewers.calls] == ["review-first"]


def test_worker_excluded_when_only_other_candidate(repo, reviewers):
    reviewers.failures.add("review-primary")
    reviewers.available.pop("review-first")
    reviewers.available.pop("review-second")
    # The worker also appears first in the explicit role chain.
    roles.save("reviewer", "review-primary", fallback=[{"agent": "fake", "model": ""}])
    task = graph.start("Create hello.txt", repo, "fake", "review-primary")
    row = store.get(task)
    assert row["status"] == "awaiting_approval" and row["verdict"] == "UNKNOWN"
    assert "no fallback reviewer available" in row["note"]
    assert "manual review required" in row["note"]
    assert [name for name, _ in reviewers.calls] == ["review-primary"]


def test_role_chain_order_before_headroom(reviewers, monkeypatch):
    roles.save("reviewer", "review-primary", fallback=[
        {"agent": "review-second", "model": "second-model"},
        {"agent": "review-first", "model": "first-model"},
    ])
    checked = []

    def status(name, model=None):
        checked.append((name, model))
        return {"level": "ok", "headroom": 10 if name == "review-second" else 90}

    monkeypatch.setattr(usage, "status", status)
    assert usage.pick_fallback("review-primary", agents.names(), role="reviewer", return_profile=True) == {
        "agent": "review-second", "model": "second-model"}
    assert checked == [("review-second", "second-model")]
    reviewers.available["review-second"]["signed_in"] = False
    assert usage.pick_fallback("review-primary", agents.names(), role="reviewer") == "review-first"
    assert usage.pick_fallback("review-primary", agents.names()) == "fake"


def test_fallback_reviewer_limit_tries_next_chain_entry(repo, reviewers):
    reviewers.failures.update({"review-primary", "review-first"})
    roles.save("reviewer", "review-primary", fallback=[
        {"agent": "review-first", "model": ""}, {"agent": "review-second", "model": ""},
    ])
    task = graph.start("Create hello.txt", repo, "fake", "review-primary")
    assert store.get(task)["verdict"] == "APPROVE"
    assert [name for name, _ in reviewers.calls] == ["review-primary", "review-first", "review-second"]


def test_fallback_disabled_keeps_unknown(repo, reviewers):
    reviewers.failures.add("review-primary")
    usage.save_policy(20, 70, False)
    task = graph.start("Create hello.txt", repo, "fake", "review-primary")
    row = store.get(task)
    assert row["status"] == "awaiting_approval" and row["verdict"] == "UNKNOWN"
    assert "fallback disabled" in row["note"]
    assert len(reviewers.calls) == 1


def test_role_fallback_storage_preserves_and_clears_chain(reviewers):
    assert all(profile.get("fallback", []) == [] for profile in roles.load().values())
    chain = [{"agent": "review-first", "model": "custom"}]
    roles.save("reviewer", "review-primary", fallback=chain)
    assert roles.save("reviewer", "review-second")["reviewer"]["fallback"] == chain
    assert roles.save("reviewer", "review-primary", fallback=[])["reviewer"].get("fallback", []) == []


def test_default_role_save_keeps_original_profile_shape(reviewers):
    assert roles.save("worker", "fake", "test-model", "high")["worker"] == {
        "agent": "fake", "model": "test-model", "effort": "high"}


def test_default_worker_fallback_keeps_two_argument_picker(repo, reviewers, monkeypatch):
    original_run = agents.run

    def run(agent, role, prompt, *args, **kwargs):
        if role == "worker" and agent.name == "fake":
            return SimpleNamespace(exit_code=1, output="Usage limit reached")
        return original_run(agent, role, prompt, *args, **kwargs)

    monkeypatch.setattr(agents, "run", run)
    monkeypatch.setattr(usage, "pick_fallback", lambda current, candidates: "review-first")
    task = graph.start("Create hello.txt", repo, "fake", None)
    row = store.get(task)
    assert row["status"] == "awaiting_approval"
    assert row["agent"] == "review-first"
    assert not row["model"]


def test_same_provider_different_model_chain(reviewers, monkeypatch):
    roles.save("reviewer", "review-primary", fallback=[{"agent": "review-primary", "model": "other-pool"}])
    monkeypatch.setattr(usage, "status", lambda name, model=None: {
        "level": "reserve" if model == "original-pool" else "ok", "headroom": 90})
    assert usage.pick_fallback("review-primary", agents.names(), role="reviewer",
                               current_model="original-pool", return_profile=True) == {
        "agent": "review-primary", "model": "other-pool"}
