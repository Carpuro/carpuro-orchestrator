import json
import logging
import os
import subprocess
import sys
import threading

import pytest

from nexo import app, server
from nexo.proc import HIDDEN


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(app, "_log", lambda: logging.getLogger("test-lifecycle"))
    monkeypatch.setattr(server, "start_background", lambda httpd: None)
    monkeypatch.setattr(app, "_fallback_window", lambda *a: pytest.fail("Unexpected fallback"))
    return monkeypatch


def test_lock_excludes_concurrent_owner_and_recovers_stale_record():
    first, second = app.InstanceLock(), app.InstanceLock()
    try:
        assert first.acquire(9876)
        assert not second.acquire(1234)
        record = second.owner()
        assert record["pid"] == os.getpid()
        assert record["port"] == 9876
        assert record["start_time"] > 0
        first.file.seek(1)
        assert json.loads(first.file.read()) == record
    finally:
        first.close()
        second.close()
    # A crashed PID leaves metadata but the kernel releases its byte lock.
    (app.config.home() / "app.lock").write_text(
        ' {"pid": 99999999, "port": 9876, "start_time": 1}')
    third = app.InstanceLock()
    try:
        assert third.acquire(8765)
        assert third.owner()["pid"] == os.getpid()
    finally:
        third.close()


def test_second_instance_attaches_to_recorded_port(desktop):
    owner = app.InstanceLock()
    assert owner.acquire(9123)
    windows = []
    probes = []
    desktop.setattr(app, "_wait_health", lambda url, seconds: (probes.append((url, seconds)) or True, ""))
    desktop.setattr(app, "_native_window", lambda url, httpd, log: windows.append((url, httpd)))
    desktop.setattr(server, "Server", lambda *a: pytest.fail("Second instance bound a server"))
    try:
        app.run(port=8765)
        assert windows == [("http://127.0.0.1:9123/", None)]
        assert 0 < probes[0][1] <= 3
        assert owner.owner()["port"] == 9123
    finally:
        owner.close()


def test_crashed_process_releases_lock_without_removing_metadata():
    code = ("import os; from nexo.app import InstanceLock; "
            "lock = InstanceLock(); assert lock.acquire(9123); "
            "print('locked', flush=True); input(); os._exit(1)")
    env = dict(os.environ, NEXO_HOME=str(app.config.home()))
    process = subprocess.Popen([sys.executable, "-c", code], env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, **HIDDEN)
    contender = app.InstanceLock()
    try:
        assert process.stdout.readline().strip() == "locked"
        assert not contender.acquire(8765)
        record = contender.owner()
        # Windows' venv launcher may spawn a different runtime PID.
        assert record["pid"] > 0 and record["pid"] != os.getpid()
        process.stdin.write("crash\n")
        process.stdin.flush()
        process.wait(timeout=5)
        assert contender.acquire(8765)
        assert contender.owner()["pid"] == os.getpid()
    finally:
        if process.poll() is None:
            process.stdin.close()
            process.wait(timeout=5)
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
        contender.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process tree command")
def test_replacement_targets_recorded_pid_tree_without_console(monkeypatch):
    calls = []
    monkeypatch.setattr(app.subprocess, "run", lambda *a, **kw: calls.append((a, kw)))
    app._terminate_instance({"pid": 99999999})
    args, kwargs = calls[0]
    assert args[0] == ["taskkill", "/PID", "99999999", "/T", "/F"]
    assert all(kwargs[key] == value for key, value in HIDDEN.items())


@pytest.mark.parametrize("replace", [False, True])
def test_unresponsive_instance_requires_replacement_choice(desktop, replace):
    owner = app.InstanceLock()
    assert owner.acquire(9123)
    recorded = owner.owner()
    killed, windows, offered = [], [], []
    desktop.setattr(app, "_wait_health", lambda url, seconds: (seconds == 10, "hung"))
    desktop.setattr(app, "_offer_replace", lambda info: offered.append(info) or replace)

    def terminate(info):
        killed.append(info)
        owner.close()  # simulate the recorded PID exiting and releasing its lock

    desktop.setattr(app, "_terminate_instance", terminate)
    desktop.setattr(app, "_native_window", lambda *a: windows.append(a))
    try:
        app.run(port=0)
        assert offered == [recorded]
        assert killed == ([recorded] if replace else [])
        assert len(windows) == int(replace)
    finally:
        if not owner.file.closed:
            owner.close()


def test_readiness_timeout_closes_socket_thread_and_lock(desktop, caplog):
    instances, messages = [], []
    real_server = server.Server

    def create(*args):
        httpd = real_server(*args)
        instances.append(httpd)
        return httpd

    desktop.setattr(server, "Server", create)
    desktop.setattr(app, "_wait_health", lambda *a: (False, "connection timed out"))
    desktop.setattr(app, "_message", messages.append)
    desktop.setattr(app, "_native_window", lambda *a: pytest.fail("Window opened before readiness"))
    app.run(port=0)
    assert instances[0].socket.fileno() == -1
    assert not any(t.name == "nexo-server" and t.is_alive() for t in threading.enumerate())
    assert "connection timed out" in caplog.text
    assert "app.log" in messages[0] and "readiness" in messages[0]
    lock = app.InstanceLock()
    try:
        assert lock.acquire(8765)
    finally:
        lock.close()


def test_restart_closes_old_server_and_releases_lock_before_next_bind(desktop):
    servers, windows = [], []

    def window(url, httpd, log):
        servers.append(httpd)
        windows.append(url)
        httpd.restart_requested = len(servers) == 1

    def launch(mode, port):
        assert mode == "app"
        assert servers[0].socket.fileno() == -1
        assert not any(t.name == "nexo-server" and t.is_alive() for t in threading.enumerate())
        app.run(port)  # the next process must acquire the lock and bind this same port

    desktop.setattr(app, "_native_window", window)
    desktop.setattr(app, "launch", launch)
    app.run(port=0)
    assert len(servers) == 2
    assert windows[0] == windows[1]
    assert all(httpd.socket.fileno() == -1 for httpd in servers)


def test_watchdog_recovers_once_after_three_consecutive_failures(desktop):
    class Stop:
        def wait(self, seconds):
            assert seconds == 30
            return False

        def is_set(self):
            return False

    dashboard = app.Dashboard(object(), logging.getLogger("watchdog-test"))
    dashboard.stop = Stop()
    # A successful probe resets the initial failure streak.
    responses = iter([(False, "hung"), (True, ""), (False, "hung"),
                      (False, "hung"), (False, "hung"), (True, "")])
    calls = []
    desktop.setattr(app, "_wait_health", lambda *a: next(responses))
    desktop.setattr(server, "_queue_thread", None)
    desktop.setattr(dashboard, "halt", lambda close: calls.append(("halt", close)))
    desktop.setattr(dashboard, "start", lambda: calls.append(("start",)))
    desktop.setattr(server, "start_background", lambda httpd: calls.append(("background",)))
    dashboard.watchdog("http://127.0.0.1:8765/")
    assert calls == [("halt", False), ("start",), ("background",)]
    with pytest.raises(StopIteration):
        next(responses)


def test_health_poll_has_bounded_deadline_and_logs_last_reason(desktop):
    now = [0.0]
    timeouts = []
    desktop.setattr(app.time, "monotonic", lambda: now[0])
    desktop.setattr(app.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    def fail(url, timeout):
        timeouts.append(timeout)
        now[0] += timeout
        raise TimeoutError("socket timeout")

    desktop.setattr(app, "_health", fail)
    assert app._wait_health("http://localhost/", 3) == (False, "socket timeout")
    assert now[0] == 3
    assert all(0 < timeout <= 1 for timeout in timeouts)


def test_late_background_start_cannot_leave_queue_running_after_exit(desktop):
    release, stop, finished = threading.Event(), threading.Event(), threading.Event()
    dashboard = app.Dashboard(object(), logging.getLogger("late-startup"))

    def background(httpd):
        assert release.wait(2)
        finished.set()
        return stop

    desktop.setattr(server, "start_background", background)
    try:
        with pytest.raises(RuntimeError, match="timed out"):
            dashboard.background(.01)
        dashboard.stop.set()
    finally:
        release.set()
    assert finished.wait(2)
    assert stop.wait(2)
