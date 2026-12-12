"""Backlog and queue checks with a fake executor; no agent processes or tokens."""

import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from nexo import config, graph, server, store, queueing, gitops, coord

REAL_GIT = gitops.git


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
    monkeypatch.setattr(server.projects, "all_projects", lambda **kwargs: [project])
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
    store.max_parallel(backlog_env["id"], 1)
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
    store.max_parallel(backlog_env["id"], 1)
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
        setting = request("/api/projects/12345678/queue", {"max_parallel": 4})
        assert setting["max_parallel"] == 4 and setting["queue_enabled"] is False
        with pytest.raises(HTTPError) as invalid:
            request("/api/projects/12345678/queue", {"queue_enabled": True, "max_parallel": 5})
        assert invalid.value.code == 400
        assert not store.queue_enabled(backlog_env["id"])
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


def test_parallel_disjoint_manifests_and_limit(backlog_env, fake_runner):
    ids = [graph.create(f"CONTEXT MANIFEST: src/file{i}.py\nDO\nFix it",
                        backlog_env["repos"][0], "fake", None, title=f"Task {i}", backlog=True, priority=i)
           for i in range(3)]
    for task_id in ids:
        store.update(task_id, status="ready")
    assert store.max_parallel(backlog_env["id"]) == 2
    assert server._queue_tick() == ids[:2]
    assert server._queue_tick() == []
    assert not server._row(store.get(ids[1]))["may_conflict"]
    project = server._queue_project(backlog_env)
    assert project["queue_running"] == 2 and project["queue_next"]["id"] == ids[2]
    store.max_parallel(backlog_env["id"], 3)
    assert server._queue_tick() == ids[2:]


@pytest.mark.parametrize("role", ["worker", "reviewer"])
@pytest.mark.parametrize("level", ["reserve", "limited"])
def test_quota_skips_candidate_without_blocking_others(backlog_env, fake_runner, monkeypatch, role, level):
    a = graph.create("A", backlog_env["repos"][0], "codex" if role == "worker" else "fake",
                     "codex" if role == "reviewer" else None, backlog=True, priority=0)
    b = item(backlog_env, "B", 1)
    for task_id in (a, b):
        store.update(task_id, status="ready")
    monkeypatch.setattr(server.usage, "status", lambda name: {"level": level if name == "codex" else "ok"})
    waiting = "waiting: Codex quota" if role == "worker" else ""
    assert server._row(store.get(a))["queue_waiting"] == waiting
    assert server._queue_tick() == ([b] if role == "worker" else [a, b])
    assert store.get(a)["status"] == ("ready" if role == "worker" else "queued")


@pytest.mark.parametrize("role", ["worker", "reviewer"])
def test_queue_uses_each_model_pool(backlog_env, fake_runner, monkeypatch, role):
    from datetime import datetime, timezone
    from nexo import usage

    monkeypatch.setattr(usage, "_now", lambda: datetime(2026, 12, 8, 18, tzinfo=timezone.utc))
    monkeypatch.setattr(usage, "_local_hhmm", lambda iso: "20:18")
    monkeypatch.setitem(usage.READERS, "antigravity", lambda: {"windows": [
        {"name": "Gemini 5-hour", "used": 3, "resets_at": "2026-12-08T23:00:00+00:00"},
        {"name": "Claude/GPT 5-hour", "used": 82, "resets_at": "2026-12-09T02:18:00+00:00"},
    ]})
    ids = []
    for model in ("claude-sonnet-5-5-medium", "gemini-4-neon-low"):
        task_id = graph.create("Task", backlog_env["repos"][0], "antigravity", "antigravity",
                               model=model if role == "worker" else "gemini-4-neon-low",
                               reviewer_model=model if role == "reviewer" else "gemini-4-neon-low",
                               backlog=True, priority=len(ids))
        store.update(task_id, status="ready")
        ids.append(task_id)
    reason = "waiting: Antigravity Claude/GPT pool in reserve until 20:18" if role == "worker" else ""
    assert server._row(store.get(ids[0]))["queue_waiting"] == reason
    assert server._queue_project(backlog_env)["queue_next"]["queue_waiting"] == reason
    assert server._row(store.get(ids[1]))["queue_waiting"] == ""
    assert server._queue_tick() == ([ids[1]] if role == "worker" else ids)
    assert store.get(ids[0])["status"] == ("ready" if role == "worker" else "queued")


def test_queue_checks_only_worker_availability(backlog_env, fake_runner, monkeypatch):
    task_id = graph.create("Task", backlog_env["repos"][0], "fake", "codex", backlog=True)
    store.update(task_id, status="ready")

    def ensure_available(names):
        assert names == ["fake"]

    monkeypatch.setattr(server, "_ensure_available", ensure_available)
    assert server._queue_tick() == [task_id]


def test_manifest_claims_touched_and_unknown(backlog_env, monkeypatch):
    a = item(backlog_env, "No manifest")
    assert server._row(store.get(a))["files_unknown"]
    store.update(a, status="working")
    monkeypatch.setattr(coord, "active_claims", lambda repo: [
        {"work_id": a, "path": "src/claimed.py"}, {"work_id": "another", "path": "src/unrelated.py"}])
    monkeypatch.setattr(queueing.work, "touched", lambda row: ["tests/actual.py"])
    assert queueing.predicted(store.get(a)) == ["src/claimed.py", "tests/actual.py"]
    b = graph.create("Task\n## CONTEXT MANIFEST (read ONLY):\n- `src/app.py`, tests/test_app.py; *.js\n"
                     "## DO\nDo not predict other.css", backlog_env["repos"][0], "fake", None, backlog=True)
    assert queueing.predicted(store.get(b)) == ["*.js", "src/app.py", "tests/test_app.py"]


def test_parallel_setting_validation_and_persistence(backlog_env):
    store.queue_enabled(backlog_env["id"], False)
    store.max_parallel(backlog_env["id"], 4)
    assert store.max_parallel(backlog_env["id"]) == 4
    assert not store.queue_enabled(backlog_env["id"])
    store.queue_enabled(backlog_env["id"], True)
    assert store.max_parallel(backlog_env["id"]) == 4
    for bad in (0, 5, True, "2", 2.5):
        with pytest.raises(ValueError, match="max_parallel"):
            store.max_parallel(backlog_env["id"], bad)


def test_unknown_files_run_together_with_conserve_quota(backlog_env, fake_runner, monkeypatch):
    ids = [item(backlog_env, title) for title in ("Unknown A", "Unknown B")]
    monkeypatch.setattr(server.usage, "status", lambda name: {"level": "conserve"})
    for task_id in ids:
        store.update(task_id, status="ready")
        assert server._row(store.get(task_id))["files_unknown"]
    assert server._queue_tick() == ids
    assert server._queue_tick() == []
    assert server._row(store.get(ids[1]))["queue_waiting"] == ""


def test_overlapping_tasks_start_together(backlog_env, fake_runner):
    store.max_parallel(backlog_env["id"], 3)
    ids = [graph.create("CONTEXT MANIFEST: src/nexo/server.py\nDO\nFix it",
                        backlog_env["repos"][0], "fake", None, title=f"Task {i}", backlog=True, priority=i)
           for i in range(3)]
    store.update(ids[0], status="working")
    for task_id in ids[1:]:
        store.update(task_id, status="ready")
    assert server._row(store.get(ids[1]))["queue_waiting"] == ""
    assert server._queue_tick() == ids[1:]
    project = server._queue_project(backlog_env)
    assert project["queue_running"] == 3
    assert project["queue_next"] is None
    plan = server._row(store.get(ids[1]))
    assert plan["queue_waiting"] == ""
    assert {hit["id"] for hit in plan["may_conflict"]} == {ids[0], ids[2]}
    assert all(hit["files"] == ["src/nexo/server.py"] for hit in plan["may_conflict"])
    assert server._queue_tick() == []


@pytest.mark.parametrize("unknown_first", [False, True])
def test_missing_manifest_is_informational_even_with_claims(backlog_env, fake_runner, monkeypatch, unknown_first):
    ids = []
    for i, unknown in enumerate((unknown_first, not unknown_first)):
        text = "No manifest" if unknown else "CONTEXT MANIFEST: src/known.py\nDO\nFix it"
        task_id = graph.create(text, backlog_env["repos"][0], "fake", None, backlog=True, priority=i)
        store.update(task_id, status="ready")
        ids.append(task_id)
    monkeypatch.setattr(coord, "active_claims", lambda repo: [{"work_id": ids[int(not unknown_first)], "path": "src/other.py"}])
    assert server._queue_tick() == ids
    assert server._queue_tick() == []
    plan = server._row(store.get(ids[1]))
    assert plan["queue_waiting"] == ""
    assert plan["may_conflict"][0]["files_unknown"]


@pytest.mark.parametrize("source", ["claim", "touched"])
def test_running_actual_files_only_flag_candidate(backlog_env, fake_runner, monkeypatch, source):
    ids = [graph.create(f"CONTEXT MANIFEST: src/file{i}.py\nDO\nFix it",
                        backlog_env["repos"][0], "fake", None, backlog=True, priority=i)
           for i in range(2)]
    store.update(ids[0], status="working")
    store.update(ids[1], status="ready")
    if source == "claim":
        monkeypatch.setattr(coord, "active_claims", lambda repo: [{"work_id": f"task:{ids[0]}", "path": "src/file1.py"}])
    else:
        monkeypatch.setattr(queueing.work, "touched", lambda row: ["src/file1.py"])
    plan = server._row(store.get(ids[1]))
    assert plan["queue_waiting"] == ""
    assert plan["may_conflict"][0]["files"] == ["src/file1.py"]
    assert server._queue_tick() == ids[1:]


def test_existing_queue_database_migrates(backlog_env):
    import sqlite3
    with sqlite3.connect(config.db_path()) as conn:
        conn.execute("CREATE TABLE project_queue (project_id TEXT PRIMARY KEY, queue_enabled INTEGER NOT NULL)")
        conn.execute("INSERT INTO project_queue VALUES (?, 0)", (backlog_env["id"],))
    assert store.max_parallel(backlog_env["id"]) == 2
    assert not store.queue_enabled(backlog_env["id"])
    store.max_parallel(backlog_env["id"], 3)
    assert store.max_parallel(backlog_env["id"]) == 3


@pytest.mark.parametrize("conflict", [False, True])
def test_merge_automatically_rebases_other_task(backlog_env, tmp_path, monkeypatch, conflict):
    """Real local Git branches, no worker or reviewer subprocesses."""
    from pathlib import Path
    monkeypatch.setattr(gitops, "git", REAL_GIT)
    monkeypatch.setattr(gitops, "current_branch", lambda path: REAL_GIT("rev-parse", "--abbrev-ref", "HEAD", cwd=path).strip())
    repo = Path(backlog_env["repos"][0])
    repo.mkdir()
    REAL_GIT("init", "-q", "-b", "main", cwd=repo)
    REAL_GIT("config", "user.email", "fake@example.test", cwd=repo)
    REAL_GIT("config", "user.name", "Fake", cwd=repo)
    (repo / "shared.py").write_text("original\n", encoding="utf-8")
    gitops.commit_all(repo, "Initial")
    ids = [item(backlog_env, title) for title in ("First", "Second")]
    for index, task_id in enumerate(ids):
        row = store.get(task_id)
        wt = Path(row["worktree"])
        gitops.create_worktree(repo, wt, row["branch"], "main")
        (wt / ("shared.py" if conflict else f"file{index}.py")).write_text(f"change {index}\n", encoding="utf-8")
        gitops.commit_all(wt, f"Change {index}")
        store.update(task_id, status="awaiting_approval")
    second = store.get(ids[1])
    wt = Path(second["worktree"])
    before = REAL_GIT("rev-parse", "HEAD", cwd=wt)
    first = dict(store.get(ids[0]))
    # Exercise the production merge hook as well as the real rebase.
    monkeypatch.setattr(graph, "_archive_diff", lambda state: None)
    monkeypatch.setattr(graph.context, "record_outcome", lambda row: None)
    graph.merge({**first, "task_id": first["id"], "round": 1})
    assert store.get(ids[1])["rebase_pending"]
    queueing.rebase_pending(repo=str(repo))
    second = store.get(ids[1])
    assert not second["rebase_pending"]
    if conflict:
        assert second["status"] == "merge_failed"
        assert second["rebase_state"] == "needs conflict resolution"
        assert json.loads(second["merge_conflicts"]) == ["shared.py"]
        assert REAL_GIT("rev-parse", "HEAD", cwd=wt) == before
        assert REAL_GIT("diff", "--name-only", "--diff-filter=U", cwd=wt).strip() == "shared.py"
        assert gitops.current_branch(wt) == second["branch"]
    else:
        assert second["status"] == "awaiting_approval" and second["rebase_state"] == "rebased"
        assert REAL_GIT("merge-base", "main", "HEAD", cwd=wt) == REAL_GIT("rev-parse", "main", cwd=wt)
        assert (wt / "file0.py").exists() and (wt / "file1.py").exists()


def test_running_task_rebase_is_deferred_to_safe_boundary(backlog_env, monkeypatch, tmp_path):
    task_id = item(backlog_env, "Running")
    row = store.get(task_id)
    from pathlib import Path
    wt = Path(row["worktree"])
    wt.mkdir(parents=True)
    (wt / ".git").write_text("fake", encoding="utf-8")
    store.update(task_id, status="working")
    calls = []
    monkeypatch.setattr(gitops, "current_branch", lambda path: row["branch"])
    monkeypatch.setattr(gitops, "git", lambda *args, **kwargs: calls.append(args) or "")
    queueing.after_merge(row["repo"])
    assert store.get(task_id)["rebase_pending"]
    assert all(call[0] == "rev-parse" for call in calls)  # reads only; never rewrite the worker
    calls.clear()
    store.update(task_id, status="reviewing")
    queueing.rebase_pending(task_id=task_id, idle=True)
    assert not calls  # still inside a running graph node
    store.update(task_id, status="awaiting_approval")
    monkeypatch.setattr(gitops, "has_commits_since", lambda *a: True)
    def recover(task_id, action, **kwargs):
        calls.append((action, "main"))
        store.update(task_id, rebase_pending=0, rebase_state="rebased", status="awaiting_approval")
    monkeypatch.setattr(graph, "recover", recover)
    queueing.rebase_pending(task_id=task_id)
    assert ("rebase", "main") in calls
    assert store.get(task_id)["rebase_state"] == "rebased"
