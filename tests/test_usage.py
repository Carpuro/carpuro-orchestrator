import json
from datetime import datetime, timedelta, timezone

import pytest

from nexo import agents, availability, graph, store, usage


def test_policy_validation_and_persistence():
    assert usage.policy() == usage.DEFAULT_POLICY
    assert usage.save_policy(30, 60, False) == usage.policy()
    with pytest.raises(ValueError):
        usage.save_policy(40, 70, True)
    assert usage.policy()["reserve_percent"] == 30


def test_claude_cache_reader(tmp_path):
    (tmp_path / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": {
        "fetchedAtMs": 1800000000000, "utilization": {"limits": [
            {"kind": "session", "percent_precise": 71.25, "resets_at": "2030-01-01T00:00:00Z"}
        ]}}}), encoding="utf-8")
    result = usage.read_claude(tmp_path)
    assert result["windows"][0]["name"] == "5-hour"
    assert result["windows"][0]["used"] == 71.25
    assert result["as_of"]


def test_codex_reader_skips_partial_lines(tmp_path):
    root = tmp_path / ".codex" / "sessions"
    root.mkdir(parents=True)
    event = {"timestamp": "2030-01-01T00:00:00Z", "payload": {"rate_limits": {
        "primary": {"used_percent": 12, "window_minutes": 300, "resets_at": 1900000000}}}}
    (root / "rollout-demo.jsonl").write_text(json.dumps(event) + '\n{"rate_limits":', encoding="utf-8")
    result = usage.read_codex(tmp_path)
    assert result["windows"][0]["used"] == 12
    assert result["windows"][0]["name"] == "5-hour"


def test_codex_large_transcript_reads_recent_tail_only(tmp_path, monkeypatch):
    from pathlib import Path

    root = tmp_path / ".codex" / "sessions"
    root.mkdir(parents=True)
    event = {"payload": {"rate_limits": {"primary": {"used_percent": 23, "window_minutes": 300}}}}
    (root / "rollout-large.jsonl").write_bytes(b"x" * 1_200_000 + b"\n" + json.dumps(event).encode())
    # Reading an entire growing transcript would reintroduce the startup cost.
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: pytest.fail("unbounded transcript read"))
    assert usage.read_codex(tmp_path)["windows"][0]["used"] == 23


@pytest.mark.parametrize("used,level", [(20, "ok"), (70, "conserve"), (80, "reserve")])
def test_usage_thresholds_and_expired_windows(monkeypatch, used, level):
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    monkeypatch.setitem(usage.READERS, "demo", lambda: {"windows": [
        {"name": "weekly", "used": used, "resets_at": future},
        {"name": "5-hour", "used": 100, "resets_at": "2000-01-01T00:00:00Z"}]})
    status = usage.status("demo")
    assert status["level"] == level
    assert status["windows"][1]["expired"]
    assert status["windows"][1]["used"] == 0
    assert usage.status("unknown")["level"] == "unknown"


def test_limit_cooldown_expires(monkeypatch):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(usage, "_now", lambda: now)
    assert not usage.note_limit("demo", "normal output")
    assert usage.note_limit("demo", "Usage limit reached. Try again in 2 minutes")
    assert usage.status("demo")["level"] == "limited"
    monkeypatch.setattr(usage, "_now", lambda: now + timedelta(minutes=3))
    assert usage.status("demo")["level"] == "unknown"


def test_fallback_excludes_unavailable_reserved_and_current(monkeypatch):
    monkeypatch.setattr(availability, "snapshot", lambda: {
        n: {"installed": n != "missing", "signed_in": n != "signed_out"}
        for n in ["current", "missing", "signed_out", "reserved", "ok"]})
    monkeypatch.setattr(usage, "status", lambda n: {
        "level": "reserve" if n == "reserved" else "ok", "headroom": 40 if n == "ok" else 99})
    assert usage.pick_fallback("current", ["current", "missing", "signed_out", "reserved", "ok"]) == "ok"
    assert usage.pick_fallback("current", ["missing", "signed_out", "reserved"]) is None


@pytest.mark.parametrize("fallback_enabled", [True, False])
def test_limit_fallback_preserves_work_and_resets_model_options(repo, monkeypatch, fallback_enabled):
    calls = []
    task_id = graph.create("Continue work", repo, "fake", None, model="old-model",
                           options={"effort": "max", "context": False})
    row = store.get(task_id)
    state = {**dict(row), "task_id": task_id, "opts": store.options(row)}
    state.update(graph.prepare(state))
    monkeypatch.setattr(usage, "policy", lambda: {**usage.DEFAULT_POLICY, "fallback": fallback_enabled})
    monkeypatch.setattr(usage, "pick_fallback", lambda current, candidates, model=None: "codex")
    monkeypatch.setattr(availability, "note_run", lambda *a: None)

    def run(agent, role, prompt, cwd, log_path, **kwargs):
        calls.append((agent.name, kwargs["opts"]))
        partial = cwd / "partial.txt"
        if agent.name == "fake":
            partial.write_text("keep this", encoding="utf-8")
            return agents.RunResult(1, "Usage limit reached", log_path)
        assert partial.read_text(encoding="utf-8") == "keep this"
        return agents.RunResult(0, "continued", log_path)

    monkeypatch.setattr(agents, "run", run)
    result = graph.work(state)
    assert len(calls) == (2 if fallback_enabled else 1)
    if fallback_enabled:
        assert result["agent"] == "codex" and result["model"] is None
        assert not calls[1][1].get("effort")
        saved = store.get(task_id)
        assert saved["agent"] == "codex" and saved["model"] is None
        assert store.options(saved).get("effort") is None
        assert result["worker_exit"] == 0
    else:
        assert result["worker_exit"] == 1
