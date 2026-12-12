"""Tests for POST /api/tasks/<id>/start (overrides, trail, parallel limit & force)."""

import json
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from nexo import config, graph, server, store, trail


@pytest.fixture
def start_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: tmp_path / "tasks.db")
    monkeypatch.setattr(config, "worktrees_dir", lambda: tmp_path / "worktrees")
    fake_agents = {
        "claude": SimpleNamespace(name="claude", efforts=("low", "medium", "high")),
        "codex": SimpleNamespace(name="codex", efforts=("low", "medium", "high")),
        "kimi": SimpleNamespace(name="kimi", efforts=()),
        "fake": SimpleNamespace(name="fake", efforts=("low", "high")),
    }
    monkeypatch.setattr(graph.agents, "get", lambda name: fake_agents[name] if name in fake_agents else (_ for _ in ()).throw(ValueError(f"Unknown agent '{name}'")))
    monkeypatch.setattr(server.agents, "get", graph.agents.get)
    monkeypatch.setattr(graph.gitops, "repo_root", lambda path: path)
    monkeypatch.setattr(graph.gitops, "current_branch", lambda path: "main")
    monkeypatch.setattr(graph.gitops, "git", lambda *args, **kwargs: "")
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    monkeypatch.setattr(server, "_active", set())
    monkeypatch.setattr(server, "_restart_pending", False)
    project = {"id": "12345678", "name": "Test", "repos": [str(tmp_path / "repo")], "check_cmd": ""}
    monkeypatch.setattr(server.projects, "for_repo", lambda repo: project if str(repo) in project["repos"] else None)
    monkeypatch.setattr(server.projects, "get", lambda pid: project if pid == project["id"] else None)
    monkeypatch.setattr(server.projects, "all_projects", lambda **kwargs: [project])
    return project


@pytest.fixture
def captured_runs(start_env, monkeypatch):
    runs = []

    def fake_in_background(task_id, fn, *args):
        assert fn is graph.execute and args == (task_id,)
        row = store.get(task_id)
        runs.append({
            "task_id": task_id,
            "agent": row["agent"],
            "model": row["model"],
            "reviewer": row["reviewer"],
            "reviewer_model": row["reviewer_model"],
            "options": store.options(row),
            "status": row["status"],
        })
        server._active.add(task_id)

    monkeypatch.setattr(server, "_in_background", fake_in_background)
    return runs


def _http_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None):
        req = Request(
            f"http://127.0.0.1:{httpd.server_port}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Nexo-Token": server.TOKEN, "Content-Type": "application/json"},
        )
        with urlopen(req, timeout=5) as response:
            return response.status, json.load(response)

    return httpd, thread, request


def test_start_with_overrides_updates_task_and_records_trail(start_env, captured_runs):
    # Lower-priority backlog task should start immediately, skipping queue order.
    first = graph.create("First", start_env["repos"][0], "claude", "codex", title="First", backlog=True, priority=1)
    store.update(first, status="ready")
    target = graph.create(
        "Target task", start_env["repos"][0], "claude", "codex",
        title="Target", model="sonnet", reviewer_model="gpt-5.3-codex",
        options={"auto_worker": True, "auto_reviewer": True, "effort": "low"},
        backlog=True, priority=2,
    )

    httpd, thread, request = _http_server()
    try:
        status, data = request(f"/api/tasks/{target}/start", {
            "agent": "codex",
            "model": "gpt-5.4",
            "effort": "high",
            "reviewer": "claude",
            "reviewer_model": "opus",
        })
        assert status == 202
        assert data["id"] == target
        assert data["status"] == "queued"
        assert data["agent"] == "codex"
        assert data["model"] == "gpt-5.4"
        assert data["reviewer"] == "claude"
        assert data["reviewer_model"] == "opus"

        # Queue order was skipped: target ran while first stayed ready.
        assert store.get(first)["status"] == "ready"
        assert len(captured_runs) == 1
        run = captured_runs[0]
        assert run["task_id"] == target
        assert run["agent"] == "codex"
        assert run["model"] == "gpt-5.4"
        assert run["reviewer"] == "claude"
        assert run["reviewer_model"] == "opus"
        assert run["options"]["effort"] == "high"
        assert "auto_worker" not in run["options"]
        assert "auto_reviewer" not in run["options"]

        events = [e for e in trail.events(target) if e["actor"] == "owner" and e["kind"] == "started"]
        assert len(events) == 1
        assert events[0]["summary"] == "Started by owner with Codex (gpt-5.4), reviewed by Claude Code (opus)"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2)


def test_start_parallel_limit_refuses_without_force_and_allows_with_force(start_env, captured_runs):
    store.max_parallel(start_env["id"], 2)
    running_1 = graph.create("R1", start_env["repos"][0], "fake", None, backlog=True)
    running_2 = graph.create("R2", start_env["repos"][0], "fake", None, backlog=True)
    store.update(running_1, status="working")
    store.update(running_2, status="reviewing")
    waiting = graph.create("W", start_env["repos"][0], "claude", "codex", backlog=True)
    store.update(waiting, status="ready")

    httpd, thread, request = _http_server()
    try:
        with pytest.raises(HTTPError) as exc:
            request(f"/api/tasks/{waiting}/start", {"agent": "codex", "reviewer": ""})
        assert exc.value.code == 409
        payload = json.loads(exc.value.read().decode("utf-8"))
        assert payload["error"] == "2 running · start anyway?"
        assert payload["code"] == "parallel_limit"
        assert payload["running"] == 2
        assert payload["limit"] == 2
        assert store.get(waiting)["status"] == "ready"
        assert captured_runs == []

        status, data = request(f"/api/tasks/{waiting}/start", {"agent": "codex", "reviewer": "", "force": True})
        assert status == 202
        assert data["status"] == "queued"
        assert data["agent"] == "codex"
        assert data["reviewer"] is None
        assert len(captured_runs) == 1
        assert captured_runs[0]["task_id"] == waiting
        assert captured_runs[0]["agent"] == "codex"
        assert captured_runs[0]["reviewer"] is None
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2)


def test_start_rejects_unavailable_agent_and_non_idle_task(start_env, captured_runs, monkeypatch):
    tid = graph.create("T", start_env["repos"][0], "claude", "codex", backlog=True)

    def fail_signed_out(names):
        if "codex" in names:
            raise ValueError("codex is signed out: run codex login")

    monkeypatch.setattr(server, "_ensure_available", fail_signed_out)
    with pytest.raises(ValueError, match="signed out"):
        server._start_task(tid, {"agent": "codex"})
    assert store.get(tid)["status"] == "backlog"
    assert store.get(tid)["agent"] == "claude"
    assert captured_runs == []

    store.update(tid, status="working")
    with pytest.raises(ValueError, match="backlog or ready"):
        server._start_task(tid, {"agent": "claude"})
