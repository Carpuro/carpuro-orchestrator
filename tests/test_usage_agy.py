from datetime import datetime, timezone

import pytest

from nexo import agents, availability, graph, roles, store, usage

SAMPLE = (
    "Gemini Models\tWeekly Limit Remaining\t92%\t2026-12-14T19:46:54Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t71%\t2026-12-09T01:31:02Z\n"
    "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
    "Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
)


def test_parse_agy_usage_converts_remaining_to_used_and_skips_unused_pools():
    windows = usage.parse_agy_usage(SAMPLE)
    assert windows == [
        {"name": "Gemini weekly", "used": 8.0, "resets_at": "2026-12-14T19:46:54+00:00"},
        {"name": "Gemini 5-hour", "used": 29.0, "resets_at": "2026-12-09T01:31:02+00:00"},
    ]


def test_read_antigravity_is_cached(monkeypatch):
    calls = []

    class Done:
        stdout = SAMPLE

    monkeypatch.setattr(usage.shutil, "which", lambda name: "agy")
    monkeypatch.setattr(usage.subprocess, "run", lambda *a, **k: calls.append(a) or Done())
    usage._agy_cache.update(at=0.0, data=None)
    first = usage.read_antigravity()
    second = usage.read_antigravity()
    assert first == second and first["source"] == "agy usage" and len(calls) == 1
    usage._agy_cache.update(at=0.0, data=None)


@pytest.fixture
def split_pools(monkeypatch):
    monkeypatch.setattr(usage, "_now", lambda: datetime(2026, 12, 8, 18, tzinfo=timezone.utc))
    windows = usage.parse_agy_usage(
        "Gemini Models\tFive Hour Limit Remaining\t97%\t2026-12-08T23:00:00Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\t18%\t2026-12-09T02:18:00Z\n")
    monkeypatch.setitem(usage.READERS, "antigravity", lambda: {"windows": windows})
    return windows


@pytest.mark.parametrize("model,level", [
    ("gemini-4-neon-low", "ok"), ("claude-sonnet-5-5-medium", "reserve"),
    ("gpt-5", "reserve"), (None, "reserve"), ("unknown", "reserve"),
])
def test_status_selects_model_pool(split_pools, model, level):
    st = usage.status("antigravity", model=model)
    assert st["level"] == level
    assert len(st["windows"]) == (2 if model in (None, "unknown") else 1)
    assert st["used"] == (3 if level == "ok" else 82)


def test_other_agents_ignore_model(split_pools, monkeypatch):
    monkeypatch.setitem(usage.READERS, "codex", lambda: {"windows": split_pools})
    assert usage.status("codex", "gemini-4-neon-low")["level"] == "reserve"


def test_fallback_selects_model_pool(split_pools, monkeypatch):
    monkeypatch.setattr(availability, "snapshot", lambda: {
        "antigravity": {"installed": True, "signed_in": True}})
    assert usage.pick_fallback("codex", ["antigravity"], "gemini-4-neon-low") == "antigravity"
    assert usage.pick_fallback("codex", ["antigravity"], "claude-sonnet-5-5-medium") is None
    assert usage.pick_fallback("codex", ["antigravity"]) is None


def test_worker_fallback_runs_the_model_checked(split_pools, monkeypatch, tmp_path):
    roles.save("worker", "antigravity", "gemini-4-neon-low")
    monkeypatch.setattr(availability, "snapshot", lambda: {
        "antigravity": {"installed": True, "signed_in": True}})
    monkeypatch.setattr(availability, "note_run", lambda *args: None)
    monkeypatch.setattr(graph.gitops, "git", lambda *args, **kwargs: "head")
    monkeypatch.setattr(graph.connections, "resolve", lambda *args: None)
    monkeypatch.setattr(graph.trail, "safe_add", lambda *args, **kwargs: None)
    updates, calls = [], []
    monkeypatch.setattr(store, "update", lambda task_id, **fields: updates.append(fields))

    def run(agent, role, prompt, cwd, log, **kwargs):
        calls.append((agent.name, kwargs["opts"]))
        return agents.RunResult(1 if agent.name == "codex" else 0, "usage limit", log)

    monkeypatch.setattr(agents, "run", run)
    result = graph.work({"task_id": "test", "task": "Fix", "agent": "codex", "model": "gpt-5",
                         "repo": str(tmp_path), "worktree": str(tmp_path), "opts": {"context": False}})
    assert calls[-1][0] == "antigravity"
    assert calls[-1][1]["model"] == result["model"] == "gemini-4-neon-low"
    assert any(u.get("model") == "gemini-4-neon-low" for u in updates)
