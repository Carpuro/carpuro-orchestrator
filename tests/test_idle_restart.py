"""Idle restart is process-local and never interrupts a worker or terminal."""
import threading
from http.server import ThreadingHTTPServer

import pytest

from nexo import runtime, server, settings
from test_server import call


@pytest.fixture
def restart_server(monkeypatch):
    monkeypatch.setattr(server, "_active", set())
    monkeypatch.setattr(server, "_restart_pending", False)
    monkeypatch.setattr(server, "_restart_drain", False)
    monkeypatch.setattr(server, "_restart_cancelled_code", None)
    monkeypatch.setattr(runtime, "health", lambda: {"stale": False, "disk_code": {"head": "old"}})
    monkeypatch.setattr(server.terminals.manager, "list", lambda: [])
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    fired = threading.Event()
    httpd.restart_callback = fired.set
    monkeypatch.setattr(server, "_restart_httpd", httpd)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}/api/restart", fired
    httpd.shutdown()
    httpd.server_close()
    thread.join(2)


def test_drain_stops_queue_and_cancel_resumes(restart_server, monkeypatch):
    httpd, url, fired = restart_server
    server._active.add("running")
    assert call(url, "POST", {"when": "idle"}) == (202, {
        "draining": True, "restarting": False, "running": 1, "terminals": 0})
    reads = []
    monkeypatch.setattr(server.store, "all_tasks", lambda *a: reads.append(True) or [])
    assert server._queue_tick() == []
    assert reads == []
    with pytest.raises(ValueError, match="restarting"):
        server._in_background("new", lambda: None)
    assert call(url, "POST", {"when": "cancel"})[0] == 200
    assert not call(url)[1]["draining"]
    assert server._queue_tick() == []
    assert reads == [True]
    server._active.clear()
    server._restart_tick(httpd)
    assert not fired.is_set()


def test_restart_fires_when_last_worker_finishes(restart_server):
    httpd, url, fired = restart_server
    release = threading.Event()
    exited = threading.Event()

    def worker():
        try:
            release.wait(3)
        finally:
            exited.set()

    server._active.add("other")
    server._in_background("last", worker)
    try:
        assert call(url, "POST", {"when": "idle"})[0] == 202
        server._active.remove("other")
        server._restart_tick(httpd)
        assert not fired.is_set()
        release.set()
        assert fired.wait(2)
        assert not server._active
        assert server._restart_pending
        # Repeated polling must not invoke the callback again.
        fired.clear()
        server._restart_tick(httpd)
        assert not fired.is_set()
    finally:
        release.set()
        assert exited.wait(2)


def test_ready_task_stays_ready_during_drain_then_starts_after_cancel(restart_server, monkeypatch):
    _, url, _ = restart_server
    server.store.create(id="deadbeef", task="Queued work", repo="/unused", agent="fake",
                        base="main", branch="test", worktree="/unused/worktree")
    server.store.update("deadbeef", status="ready")
    monkeypatch.setattr(server.projects, "for_repo", lambda repo: None)
    monkeypatch.setattr(server.queueing, "plan", lambda *a, **kw: {"queue_waiting": False})
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    starts = []
    monkeypatch.setattr(server, "_in_background", lambda task_id, *a: starts.append(task_id))
    server._active.add("running")
    assert call(url, "POST", {"when": "idle"})[0] == 202
    assert server._queue_tick() == []
    assert server.store.get("deadbeef")["status"] == "ready" and starts == []
    assert call(url, "POST", {"when": "cancel"})[0] == 200
    assert server._queue_tick() == ["deadbeef"]
    assert starts == ["deadbeef"]


def test_terminal_blocks_idle_restart(restart_server, monkeypatch):
    httpd, url, fired = restart_server
    sessions = [{"alive": True}]
    monkeypatch.setattr(server.terminals.manager, "list", lambda: sessions)
    assert call(url, "POST", {"when": "idle"})[0] == 202
    assert call(url)[1]["terminals"] == 1
    server._restart_tick(httpd)
    assert not fired.is_set()
    sessions[0]["alive"] = False
    server._restart_tick(httpd)
    assert fired.wait(2)


def test_cancel_prevents_restart_after_worker_finishes(restart_server, monkeypatch):
    _, url, fired = restart_server
    release = threading.Event()
    finished = threading.Event()
    server._in_background("worker", lambda: release.wait(3))
    try:
        assert call(url, "POST", {"when": "idle"})[0] == 202
        assert call(url, "POST", {"when": "cancel"})[0] == 200
        # This runs after the worker leaves _active, including its final restart check.
        original_tick = server._restart_tick

        def checked(httpd):
            original_tick(httpd)
            finished.set()

        monkeypatch.setattr(server, "_restart_tick", checked)
        release.set()
        assert finished.wait(2)
        assert not server._active
        assert not fired.is_set()
        assert not server._restart_drain
    finally:
        release.set()


def test_idle_request_restarts_immediately_when_already_idle(restart_server):
    _, url, fired = restart_server
    assert call(url, "POST", {"when": "idle"})[0] == 202
    assert fired.wait(2)


def test_relaunched_process_does_not_inherit_drain(restart_server):
    import subprocess
    import sys
    from nexo.proc import HIDDEN

    server._restart_drain = True
    server._restart_pending = True
    result = subprocess.run(
        [sys.executable, "-c",
         "from nexo import server; "
         "assert not server._restart_drain; assert not server._restart_pending"],
        capture_output=True, text=True, timeout=20, **HIDDEN,
    )
    assert result.returncode == 0, result.stderr


def test_auto_restart_default_setting_and_cancel_suppression(restart_server, monkeypatch):
    httpd, url, fired = restart_server
    assert settings.load()["auto_restart"] is True
    settings.save({"auto_restart": False})
    monkeypatch.setattr(runtime, "health", lambda: {"stale": True, "disk_code": {"head": "new"}})
    server._restart_tick(httpd)
    assert not fired.is_set() and not server._restart_drain
    settings.save({"auto_restart": True})
    server._active.add("running")
    server._restart_tick(httpd)
    assert server._restart_drain and not fired.is_set()
    assert call(url, "POST", {"when": "cancel"})[0] == 200
    server._active.clear()
    server._restart_tick(httpd)
    assert not fired.is_set() and not server._restart_drain
    monkeypatch.setattr(runtime, "health", lambda: {"stale": True, "disk_code": {"head": "newer"}})
    server._restart_tick(httpd)
    assert fired.wait(2)


def test_restart_status_and_cancel_require_token(restart_server):
    _, url, _ = restart_server
    assert call(url, token=None)[0] == 401
    assert call(url, "POST", {"when": "cancel"}, token=None)[0] == 401
    assert call(url, "POST", {"when": "invalid"})[0] == 400


def test_auto_restart_setting_requires_boolean():
    with pytest.raises(ValueError, match="boolean"):
        settings.save({"auto_restart": "false"})
