"""Recovery uses only isolated repos, fixed clocks and the fake agent."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from nexo import agents, app, coord, gitops, graph, runtime, server, settings, store, work
from test_server import base_url, call, wait_for


def conflict(repo, task="Create hello.txt RESOLVE_REBASE", options=None):
    task_id = graph.start(task, repo, "fake", "fake", options=options)
    (repo / "hello.txt").write_text("owner version\n", encoding="utf-8")
    gitops.commit_all(repo, "Owner adds hello")
    return task_id


def test_fingerprint_tracks_head_and_source_mtimes_but_not_caches(repo):
    source = repo / "src" / "nexo"
    source.mkdir(parents=True)
    file = source / "example.py"
    file.write_text("example", encoding="utf-8")
    first = runtime.fingerprint(source)
    cache = source / "__pycache__"
    cache.mkdir()
    (cache / "ignored.pyc").write_bytes(b"ignored")
    assert runtime.fingerprint(source) == first
    os.utime(file, ns=(file.stat().st_atime_ns, file.stat().st_mtime_ns + 1000000000))
    second = runtime.fingerprint(source)
    assert second["mtimes"] != first["mtimes"] and second["head"] == first["head"]
    gitops.commit_all(repo, "Source update")
    assert runtime.fingerprint(source)["head"] != second["head"]


@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_approve_uses_fresh_process_only_when_stale(base_url, repo, monkeypatch, stale, fails):
    from nexo import cli
    from nexo.proc import HIDDEN
    import subprocess

    task_id = graph.start("Create hello.txt", repo, "fake", None)
    wt = Path(store.get(task_id)["worktree"])
    monkeypatch.setattr(runtime, "health", lambda: {"stale": stale})
    assert runtime.require_current() == (runtime.STALE_MESSAGE if stale else None)
    if fails:
        def fail_merge(*args, **kwargs):
            raise gitops.MergeError("Test merge failure", ["hello.txt"])
        monkeypatch.setattr(gitops, "merge", fail_merge)
    original_run = subprocess.run
    calls = []
    def run(args, **kwargs):
        if args[1:4] != ["-m", "nexo.cli", "merge"]:
            return original_run(args, **kwargs)
        calls.append((args, kwargs))
        try:
            cli.main(["merge", args[-1]])
            code = 0
        except SystemExit as exc:
            code = exc.code
        return subprocess.CompletedProcess(args, code, "CLI output", "")
    monkeypatch.setattr(subprocess, "run", run)
    assert call(base_url + f"/api/tasks/{task_id}/approve", "POST", {})[0] == 202
    row = wait_for(task_id, "merge_failed" if fails else "merged")
    assert len(calls) == int(stale)
    if stale:
        args, kwargs = calls[0]
        assert args[-1] == task_id and kwargs["timeout"] == 120
        assert kwargs["capture_output"] and kwargs["text"]
        assert kwargs["env"]["PYTHONPATH"].split(os.pathsep)[0] == str(Path(server.__file__).resolve().parent.parent)
        assert all(kwargs[key] == value for key, value in HIDDEN.items())
    events = call(base_url + f"/api/tasks/{task_id}/trail")[1]
    if fails:
        assert row["note"] == "Resolve merge conflicts before retrying."
        assert json.loads(row["merge_conflicts"]) == ["hello.txt"]
        assert wt.exists()
        assert events[-1]["kind"] == "merge"
        assert events[-1]["data"]["conflicts"] == ["hello.txt"]
    else:
        assert (repo / "hello.txt").exists() and not wt.exists()
        assert events[-1]["kind"] == "merge"


@pytest.mark.parametrize("failure", ["exit", "timeout", "launch"])
def test_merge_subprocess_errors_surface_as_merge_failed(repo, monkeypatch, failure):
    import subprocess
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    def run(args, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if failure == "launch":
            raise OSError("Cannot launch Python")
        return subprocess.CompletedProcess(args, 1, "", "Cannot merge yet: blocked")
    monkeypatch.setattr(subprocess, "run", run)
    server._merge_on_disk(task_id)
    row = store.get(task_id)
    assert row["status"] == "merge_failed" and row["note"]


def test_merge_cli_checks_blockers_before_resuming(repo):
    from nexo import cli
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    head = gitops.git("rev-parse", "HEAD", cwd=repo)
    (repo / "README.md").write_text("Uncommitted owner edits", encoding="utf-8")
    with pytest.raises(SystemExit, match="uncommitted changes"):
        cli.main(["merge", task_id])
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert gitops.git("rev-parse", "HEAD", cwd=repo) == head


def test_zero_token_additions_return_for_approval(repo, monkeypatch):
    task_id = conflict(repo, options={"check_cmd": f'"{sys.executable}" -c "print(123)"'})
    main_head = gitops.git("rev-parse", "HEAD", cwd=repo)
    monkeypatch.setattr(agents, "run", lambda *a, **k: pytest.fail("No agent expected"))
    graph.recover(task_id, "resolve")
    result = store.get(task_id)
    assert result["status"] == "awaiting_approval"
    assert result["rounds"] == 1 and result["auto_resolve_attempts"] == 0
    assert result["verdict"] is None and result["check_status"] == "passed"
    assert json.loads(result["merge_conflicts"]) == []
    assert gitops.git("rev-parse", "HEAD", cwd=repo) == main_head
    content = (Path(result["worktree"]) / "hello.txt").read_text()
    assert "owner version" in content and "hello" in content
    graph.resume(task_id, "approve")
    assert store.get(task_id)["status"] == "merged"


def test_conflicting_approval_never_starts_automatic_agent(repo, monkeypatch):
    task_id = conflict(repo)
    monkeypatch.setattr(agents, "run", lambda *a, **k: pytest.fail("Owner must request the agent"))
    graph.resume(task_id, "approve")
    row = store.get(task_id)
    assert row["status"] == "merge_failed"
    assert row["rounds"] == 1 and row["auto_resolve_attempts"] == 0
    assert gitops.git("status", "--porcelain", cwd=repo) == ""


def test_auto_resolve_setting_off_preserves_manual_recovery(repo):
    settings.save({"auto_resolve_conflicts": False})
    task_id = conflict(repo)
    graph.resume(task_id, "approve")
    assert store.get(task_id)["status"] == "merge_failed"
    assert store.get(task_id)["auto_resolve_attempts"] == 0


@pytest.mark.parametrize("outcome", ["failed", "error", "no_changes"])
def test_retry_preserves_worktree_and_includes_error_logs(repo, monkeypatch, outcome):
    task_id = graph.start("EMPTY_ONCE", repo, "fake", "fake")
    row = store.get(task_id)
    wt = Path(row["worktree"])
    store.update(task_id, status=outcome, note="Specific previous error")
    prompts = []
    original = agents.run
    def run(agent, role, prompt, *args, **kwargs):
        if role == "worker":
            prompts.append(prompt)
        return original(agent, role, prompt, *args, **kwargs)
    monkeypatch.setattr(agents, "run", run)
    monkeypatch.setitem(agents.AGENTS, "other", replace(agents.get("fake"), name="other"))
    graph.retry(task_id, "Finish the file", "other", "test-model")
    result = store.get(task_id)
    assert result["status"] == "awaiting_approval" and result["rounds"] == 2
    assert result["branch"] == row["branch"] and Path(result["worktree"]) == wt
    assert result["agent"] == "other" and result["model"] == "test-model"
    assert "Specific previous error" in prompts[0] and "worker done" in prompts[0] and "Finish the file" in prompts[0]


def test_real_failed_worker_retries(repo):
    task_id = graph.start("FAIL_ONCE", repo, "fake", "fake")
    assert store.get(task_id)["status"] == "failed"
    graph.retry(task_id)
    assert store.get(task_id)["status"] == "awaiting_approval"


def test_retry_after_exception_starts_a_new_round_without_overwriting_logs(repo, monkeypatch):
    original = agents.run
    def failed(*args, **kwargs):
        args[4].write_text("Error log to preserve", encoding="utf-8")
        raise RuntimeError("Worker process interrupted")
    monkeypatch.setattr(agents, "run", failed)
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    with pytest.raises(RuntimeError, match="interrupted"):
        graph.execute(task_id)
    assert store.get(task_id)["status"] == "error"
    monkeypatch.setattr(agents, "run", original)
    graph.retry(task_id)
    assert store.get(task_id)["rounds"] == 2
    assert (graph.config.logs_dir(task_id) / "worker-1.log").read_text() == "Error log to preserve"
    assert (graph.config.logs_dir(task_id) / "worker-2.log").exists()


@pytest.mark.parametrize("outcome", ["failed", "error", "no_changes"])
def test_discard_failed_tasks_keeps_history(repo, outcome):
    task_id = graph.start("EMPTY_ONCE", repo, "fake", None)
    row = store.get(task_id)
    store.update(task_id, status=outcome)
    graph.discard_failed(task_id)
    assert store.get(task_id)["status"] == "rejected"
    assert not Path(row["worktree"]).exists()
    assert row["branch"] not in gitops.git("branch", cwd=repo)


def test_retry_and_discard_endpoints(base_url, repo):
    task_id = graph.start("EMPTY_ONCE", repo, "fake", None)
    url = base_url + f"/api/tasks/{task_id}"
    assert call(url + "/retry", "POST", {})[0] == 400
    assert call(url + "/retry", "POST", {"feedback": "Finish it"})[0] == 202
    wait_for(task_id, "awaiting_approval")
    store.update(task_id, status="failed")
    assert call(url + "/discard", "POST", {})[0] == 200
    assert store.get(task_id)["status"] == "rejected"


@pytest.mark.parametrize("minutes,expected", [(0, "editing"), (14, "editing"), (15, "idle"), (59, "idle"),
                                               (60, "stalled"), (1439, "stalled"), (1440, "orphaned")])
def test_fixed_clock_classification(minutes, expected):
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    result = work.classify(now - timedelta(minutes=minutes), now)
    assert result["classification"] == expected and result["reason"]


def test_activity_includes_messages_and_pending_handoffs(repo):
    item = work.start(repo, "codex", "Idle work")
    start = datetime.fromisoformat(item["created_at"])
    assert work.activity(item, start + timedelta(hours=2))["classification"] == "stalled"
    coord.handoff(item["id"], "codex", "Ready for pickup")
    result = work.activity(work.get(item["id"]), start + timedelta(hours=2))
    assert result["classification"] == "orphaned" and "Handoff" in result["reason"]
    coord.inbox(item["repo"], "fake")
    assert work.activity(work.get(item["id"]), start + timedelta(hours=2))["classification"] == "stalled"
    coord.post(item["repo"], "fake", "Picked up", work_id=item["id"])
    assert work.activity(work.get(item["id"]))["classification"] == "editing"


def test_custom_thresholds_and_api(base_url):
    status, defaults = call(base_url + "/api/settings")
    assert status == 200 and defaults == settings.DEFAULTS
    assert call(base_url + "/api/settings", "POST", {"idle_minutes": 70})[0] == 400
    assert call(base_url + "/api/settings", "POST", {"idle_minutes": 2, "stalled_minutes": 4, "orphaned_minutes": 6})[0] == 200
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    assert work.classify(now - timedelta(minutes=5), now)["classification"] == "stalled"


def test_reassign_keeps_branch_worktree_and_sends_handoff(repo, monkeypatch):
    started = []
    monkeypatch.setattr(server, "_in_background", lambda tid, *args: started.append(tid))
    item = work.start(repo, "codex", "Original intent")
    wt = Path(item["worktree"])
    (wt / "pending.txt").write_text("pending", encoding="utf-8")
    replacement = work.reassign(item["id"], "fake", "Finish pending.txt")
    assert replacement["id"] != item["id"] and replacement["agent"] == "fake"
    assert replacement["branch"] == item["branch"] and replacement["worktree"] == item["worktree"]
    assert (wt / "pending.txt").read_text() == "pending"
    assert work.get(item["id"])["status"] == "superseded"
    assert started == [replacement["id"]]
    message = coord.inbox(item["repo"], "fake")[0]
    assert message["kind"] == "handoff" and "Finish pending.txt" in message["body"]
    assert message["work_id"] == item["id"]


def test_archive_keeps_branch_and_pending_edits(repo):
    item = work.start(repo, "codex", "Archive safely")
    (Path(item["worktree"]) / "pending.txt").write_text("pending", encoding="utf-8")
    result = work.archive(item["id"])
    assert result["status"] == "archived" and not Path(item["worktree"]).exists()
    assert gitops.git("show", f"{item['branch']}:pending.txt", cwd=repo) == "pending"
    assert not work.items() and work.items(include_closed=True)[0]["status"] == "archived"


def test_worker_lifecycle_endpoints(base_url, repo):
    item = work.start(repo, "codex", "Worker actions")
    url = base_url + f"/api/work/{item['id']}"
    assert call(url + "/nudge", "POST", {})[0] == 200
    assert coord.inbox(item["repo"], "codex")[0]["kind"] == "note"
    assert call(url + "/pause", "POST", {})[1]["status"] == "paused"
    assert work.workers()["workers"][0]["activity"]["state"] == "paused"
    assert call(url + "/archive", "POST", {})[1]["status"] == "archived"


def test_superseded_offer_from_task_prompt(repo):
    item = work.start(repo, "codex", "Previous work")
    task_id = graph.start(f"Continue work {item['id']} on {item['branch']}", repo, "fake", None)
    assert work.items()[0]["superseded_by"][0]["id"] == task_id
    assert work.close_superseded(item["id"], task_id)["status"] == "superseded"
    assert item["branch"] in gitops.git("branch", cwd=repo)


def test_superseded_offer_survives_merged_task_branch_cleanup(repo):
    item = work.start(repo, "codex", "Parent branch")
    (Path(item["worktree"]) / "parent.txt").write_text("parent", encoding="utf-8")
    gitops.commit_all(Path(item["worktree"]), "Parent work")
    task_id = graph.start("Complete this change", repo, "fake", None, base=item["branch"])
    # The task includes the other work's commits, but targets main for approval.
    with store.connect() as conn:
        conn.execute("UPDATE tasks SET base = 'main' WHERE id = ?", (task_id,))
    saver = graph._saver()
    try:
        graph.build(saver).update_state(graph._thread(task_id), {"base": "main"})
    finally:
        saver.conn.close()
    graph.resume(task_id, "approve")
    assert store.get(task_id)["status"] == "merged"
    assert work.items()[0]["superseded_by"][0]["id"] == task_id


def test_restart_endpoint_auth_and_busy_rejection(base_url, monkeypatch):
    assert call(base_url + "/api/restart", "POST", {}, token=None)[0] == 401
    monkeypatch.setattr(server, "_active", {"busy"})
    status, body = call(base_url + "/api/restart", "POST", {})
    assert status == 400 and "running tasks" in body["error"]


def test_restart_endpoint_invokes_owner_callback_after_response(monkeypatch):
    monkeypatch.setattr(server, "_restart_pending", False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    restarted = threading.Event()
    httpd.restart_callback = restarted.set
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        status, body = call(f"http://127.0.0.1:{httpd.server_address[1]}/api/restart", "POST", {})
        assert status == 202 and body["restarting"]
        assert restarted.wait(2)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_desktop_restart_closes_old_server_before_launch(monkeypatch):
    events = []
    class FakeServer:
        server_address = ("127.0.0.1", 9876)
        def __init__(self, *args):
            pass
        def serve_forever(self):
            pass
        def shutdown(self):
            events.append("shutdown")
        def server_close(self):
            events.append("close")
    monkeypatch.setattr(app, "_log", lambda: __import__('logging').getLogger("test"))
    monkeypatch.setattr(app, "_already_running", lambda url: False)
    # This lifecycle fake has no HTTP listener. Model successful readiness
    # explicitly so the window can request a restart after startup.
    monkeypatch.setattr(app, "_wait_health", lambda url, seconds: (True, ""))
    monkeypatch.setattr(server, "Server", FakeServer)
    monkeypatch.setattr(app, "_native_window", lambda url, httpd, log: setattr(httpd, "restart_requested", True))
    monkeypatch.setattr(app, "launch", lambda mode, port: events.append((mode, port)))
    app.run(9876)
    assert events == ["shutdown", "close", ("app", 9876)]


def test_desktop_relaunch_is_hidden(monkeypatch):
    calls = []
    monkeypatch.setattr(app.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    app.launch("app", 9876)
    from nexo.proc import HIDDEN
    assert calls[0][0][-5:] == ["-m", "nexo.cli", "app", "--port", "9876"]
    assert all(calls[0][1][key] == value for key, value in HIDDEN.items())
