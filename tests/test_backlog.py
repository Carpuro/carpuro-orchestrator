"""Backlog and queue checks with a fake executor; no agent processes or tokens."""

import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from nexo import config, graph, server, store


@pytest.fixture
def backlog_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: tmp_path / "tasks.db")
    monkeypatch.setattr(config, "worktrees_dir", lambda: tmp_path / "worktrees")
    monkeypatch.setattr(graph.agents, "get", lambda name: object())
    monkeypatch.setattr(graph.gitops, "repo_root", lambda path: path)
    monkeypatch.setattr(graph.gitops, "current_branch", lambda path: "main")
    monkeypatch.setattr(graph.gitops, "git", lambda *args, **kwargs: "")
    monkeypatch.setattr(graph.trail, "safe_add", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    monkeypatch.setattr(server, "_active", set())
    monkeypatch.setattr(server, "_restart_pending", False)
    project = {"id": "12345678", "name": "Test", "repos": [str(tmp_path / "repo")], "check_cmd": ""}
    monkeypatch.setattr(server.projects, "for_repo", lambda repo: project if str(repo) in project["repos"] else None)
    monkeypatch.setattr(server.projects, "get", lambda pid: project if pid == project["id"] else None)
    monkeypatch.setattr(server.projects, "all_projects", lambda: [project])
    return project


def item(project, title, priority=None, dependencies=None, repo=None):
    return graph.create(title, repo or project["repos"][0], "fake", None, title=title,
                        backlog=True, priority=priority, depends_on=dependencies)


@pytest.fixture
def fake_runner(backlog_env, monkeypatch):
    calls = []

    def start(task_id, fn, *args):
        assert fn is graph.execute and args == (task_id,)
        assert task_id not in server._active
        server._active.add(task_id)
        calls.append(task_id)

    monkeypatch.setattr(server, "_in_background", start)
    return calls


def test_dependency_order_and_duplicate_ticks(backlog_env, fake_runner):
    a = item(backlog_env, "A", 1)
    b = item(backlog_env, "B", 2, [a])
    c = item(backlog_env, "C", 3)
    for task_id in (a, b, c):
        server._backlog_action(task_id, "ready", {})
    assert server._queue_tick() == [a]
    assert server._queue_tick() == []
    assert fake_runner == [a]
    store.update(a, status="merged")
    server._active.remove(a)
    assert server._queue_tick() == [b]
    assert server._queue_tick() == []
    store.update(b, status="merged")
    server._active.remove(b)
    assert server._queue_tick() == [c]
    assert fake_runner == [a, b, c]


def test_pause_persists_and_backlog_is_not_running(backlog_env, fake_runner):
    a = item(backlog_env, "Backlog")
    assert server._row(store.get(a))["running"] is False
    assert server._queue_tick() == []
    server._backlog_action(a, "ready", {})
    store.queue_enabled(backlog_env["id"], False)
    assert not store.queue_enabled(backlog_env["id"])
    assert server._queue_tick() == []
    store.queue_enabled(backlog_env["id"], True)
    assert server._queue_tick() == [a]


@pytest.mark.parametrize("status", ["working", "checking", "reviewing", "auto-resolving", "awaiting_approval", "queued", "preparing"])
def test_persisted_busy_state_blocks_after_restart(backlog_env, fake_runner, status):
    busy = item(backlog_env, "Existing", 1)
    ready = item(backlog_env, "Next", 2)
    store.update(busy, status=status)
    store.update(ready, status="ready")
    assert not server._active
    assert server._queue_tick() == []


def test_one_per_repo_and_unmerged_dependencies(backlog_env, fake_runner):
    a = item(backlog_env, "A", 1)
    blocked = item(backlog_env, "Blocked", 0, [a])
    other = item(backlog_env, "Other repo", 3, repo=backlog_env["repos"][0] + "-other")
    for task_id in (a, blocked, other):
        store.update(task_id, status="ready")
    assert set(server._queue_tick()) == {a, other}
    assert server._row(store.get(blocked))["blocked_by"] == ["A"]
    assert server._queue_tick() == []


def test_priority_and_toggles(backlog_env):
    a = item(backlog_env, "A")
    b = item(backlog_env, "B")
    c = item(backlog_env, "C")
    assert [store.get(i)["priority"] for i in (a, b, c)] == [1, 2, 3]
    server._backlog_action(c, "priority", {"before": a})
    assert [store.get(i)["priority"] for i in (c, a, b)] == [1, 2, 3]
    server._backlog_action(b, "priority", {"priority": -1})
    for task_id in (a, b, c):
        server._backlog_action(task_id, "ready", {})
    assert server._queue_project(backlog_env)["queue_next"]["id"] == b
    server._backlog_action(b, "unready", {})
    assert server._queue_project(backlog_env)["queue_next"]["id"] == c
    other = item(backlog_env, "Other", repo=backlog_env["repos"][0] + "-other")
    with pytest.raises(ValueError, match="same project"):
        server._backlog_action(a, "priority", {"before": other})
    store.update(a, status="working")
    with pytest.raises(ValueError):
        server._backlog_action(a, "unready", {})


def test_project_priority_spans_repositories_and_pending_remains_visible(backlog_env):
    other_repo = backlog_env["repos"][0] + "-other"
    backlog_env["repos"].append(other_repo)
    a = item(backlog_env, "A")
    b = item(backlog_env, "B", repo=other_repo)
    assert store.get(b)["priority"] == 2
    store.update(b, status="merged")
    with store.connect() as conn:
        conn.execute("UPDATE tasks SET created_at='2000-01-01' WHERE id=?", (a,))
    assert [r["id"] for r in store.all_tasks(1)] == [b]
    assert {r["id"] for r in store.all_tasks(1, include_pending=True)} == {a, b}


def test_metadata_validation_and_execution_guard(backlog_env):
    task_id = graph.create("Task", backlog_env["repos"][0], "fake", None, backlog=True,
                           estimate="M", target_date="2027-01-02", acceptance=["Pass checks"])
    row = store.get(task_id)
    assert row["estimate"] == "M" and row["target_date"] == "2027-01-02"
    assert json.loads(row["acceptance"]) == ["Pass checks"]
    with pytest.raises(ValueError, match="queued"):
        graph.execute(task_id)
    for fields in ({"estimate": "XL"}, {"target_date": "tomorrow"}, {"priority": True},
                   {"depends_on": ["deadbeef"]}, {"acceptance": "text"}):
        with pytest.raises(ValueError):
            graph.create("Task", backlog_env["repos"][0], "fake", None, backlog=True, **fields)


def test_background_guard(backlog_env, monkeypatch):
    task_id = item(backlog_env, "A")
    entered, release = threading.Event(), threading.Event()
    threads = []
    real_thread = threading.Thread

    def capture(**kwargs):
        thread = real_thread(**kwargs)
        threads.append(thread)
        return thread

    monkeypatch.setattr(server.threading, "Thread", capture)

    def fake_execute(task_id):
        entered.set()
        release.wait(5)

    try:
        server._in_background(task_id, fake_execute, task_id)
        assert entered.wait(2)
        with pytest.raises(ValueError, match="already running"):
            server._in_background(task_id, fake_execute, task_id)
    finally:
        release.set()
        for thread in threads:
            thread.join(2)
    assert task_id not in server._active


def test_http_backlog_routes(backlog_env, fake_runner, monkeypatch):
    monkeypatch.setattr(server.projects, "create", lambda *args: dict(backlog_env))

    def update_project(project_id, body):
        assert project_id == backlog_env["id"]
        backlog_env.update(body)
        return dict(backlog_env)

    monkeypatch.setattr(server.projects, "update", update_project)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None):
        req = Request(f"http://127.0.0.1:{httpd.server_port}{path}",
                      data=json.dumps(body).encode() if body is not None else None,
                      headers={"X-Nexo-Token": server.TOKEN, "Content-Type": "application/json"})
        with urlopen(req, timeout=5) as response:
            return json.load(response)

    try:
        project_url = "/api/projects/12345678"
        created = request("/api/projects", {"name": "Test", "repos": backlog_env["repos"]})
        assert created == request(project_url) == request("/api/projects")[0]
        assert created["queue_enabled"] is True and created["queue_next"] is None
        task_id = request("/api/tasks", {"task": "Do work", "repo": backlog_env["repos"][0],
                                        "agent": "fake", "backlog": True, "estimate": "S", "priority": 0})["id"]
        assert not fake_runner
        assert store.get(task_id)["status"] == "backlog"
        assert store.get(task_id)["priority"] == 0
        assert request(f"/api/tasks/{task_id}")["priority"] == 0
        assert request(f"/api/tasks/{task_id}/ready", {})["status"] == "ready"
        updated = request(project_url, {"name": "Configured project", "check_cmd": "pytest -q"})
        assert updated == request(project_url) == request("/api/projects")[0]
        assert updated["queue_next"]["id"] == task_id
        assert request(f"/api/tasks/{task_id}/priority", {"priority": 7})["priority"] == 7
        assert request(f"/api/tasks/{task_id}/unready", {})["status"] == "backlog"
        assert not request("/api/projects/12345678/queue", {"queue_enabled": False})["queue_enabled"]
        assert not request("/api/projects")[0]["queue_enabled"]
        updated = request(project_url, {"check_cmd": "pytest -q"})
        assert updated == request(project_url)
        assert updated["queue_enabled"] is False
        assert request("/api/tasks")[0]["running"] is False
        with pytest.raises(HTTPError) as exc:
            request(f"/api/tasks/{task_id}/priority", {"priority": "bad"})
        assert exc.value.code == 400
        request("/api/tasks", {"task": "Run now", "repo": backlog_env["repos"][0], "agent": "fake"})
        assert len(fake_runner) == 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(2)
