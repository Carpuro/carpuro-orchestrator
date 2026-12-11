"""Desktop lifecycle checks without native windows or real agent work."""

import logging
import threading

import pytest

from nexo import app, config, server


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(app, "_log", lambda: logging.getLogger("test-lifecycle"))
    monkeypatch.setattr(server, "start_background", lambda httpd: threading.Event())
    monkeypatch.setattr(app, "_fallback_window", lambda *args: pytest.fail("Unexpected fallback"))
    monkeypatch.setattr(app, "_message", lambda text: pytest.fail(text))


def test_second_instance_attaches_to_healthy_owner(desktop, monkeypatch):
    owner = app.InstanceLock()
    assert owner.acquire(23456)
    windows, probes = [], []
    monkeypatch.setattr(app, "_wait_health", lambda url, seconds: (
        probes.append((url, seconds)) or True, ""))
    monkeypatch.setattr(server, "Server", lambda *args: pytest.fail("Second server started"))
    monkeypatch.setattr(app, "_native_window", lambda *args: windows.append(args))
    try:
        app.run(0)
        assert len(windows) == 1
        assert windows[0][0:2] == ("http://127.0.0.1:23456/", None)
        assert probes and 0 < probes[0][1] <= 3
        assert owner.owner()["port"] == 23456
    finally:
        owner.close()


def test_stale_lock_metadata_is_replaced(desktop, monkeypatch):
    lock_path = config.home() / "app.lock"
    lock_path.write_bytes(b' {"pid": 99999999, "port": 8765, "start_time": 1}')
    windows = []

    def window(url, httpd, log):
        # Windows prevents reads across the reserved, locked first byte.
        observer = app.InstanceLock()
        try:
            record = observer.owner()
        finally:
            observer.close()
        assert record["pid"] == app.os.getpid()
        assert record["port"] == httpd.server_address[1]
        assert record["start_time"] > 1
        windows.append(url)

    monkeypatch.setattr(app, "_native_window", window)
    monkeypatch.setattr(app, "_offer_replace", lambda owner: pytest.fail("Stale owner prompted"))
    app.run(0)
    assert len(windows) == 1
    assert lock_path.read_bytes() == b" "


@pytest.mark.parametrize("replace", [False, True])
def test_unresponsive_owner_requires_replacement_choice(desktop, monkeypatch, replace):
    owner = app.InstanceLock()
    assert owner.acquire(23456)
    events = []
    # Advance only this scenario's probe deadline, without sleeping for 3 s.
    clock = iter([0, 0, 0, 0, 0, 4])
    monkeypatch.setattr(app.time, "monotonic", lambda: next(clock, 10))
    monkeypatch.setattr(app, "_wait_health", lambda *args: (False, "not responding"))
    monkeypatch.setattr(app, "_offer_replace", lambda record: events.append("offer") or replace)

    def terminate(record):
        assert record == owner.owner()
        events.append("terminate")
        owner.close()
        monkeypatch.setattr(app, "_wait_health", lambda *args: (True, ""))

    monkeypatch.setattr(app, "_terminate_instance", terminate)
    monkeypatch.setattr(app, "_native_window", lambda *args: events.append("window"))
    try:
        app.run(0)
        assert events == (["offer", "terminate", "window"] if replace else ["offer"])
    finally:
        if not owner.file.closed:
            owner.close()


def test_readiness_failure_closes_socket_and_releases_lock(desktop, monkeypatch, caplog):
    messages, created = [], []
    real_server = server.Server

    def create(*args):
        httpd = real_server(*args)
        created.append(httpd)
        return httpd

    monkeypatch.setattr(server, "Server", create)
    monkeypatch.setattr(app, "_wait_health", lambda url, seconds: (False, "health probe timed out"))
    monkeypatch.setattr(app, "_message", messages.append)
    monkeypatch.setattr(app, "_native_window", lambda *args: pytest.fail("Window before readiness"))
    monkeypatch.setattr(app, "launch", lambda *args: pytest.fail("Unexpected restart"))
    app.run(0)
    assert created[0].socket.fileno() == -1
    assert not any(t.name == "nexo-server" and t.is_alive() for t in threading.enumerate())
    assert "health probe timed out" in caplog.text
    assert len(messages) == 1 and str(config.home() / "app.log") in messages[0]
    lock = app.InstanceLock()
    try:
        assert lock.acquire(0)
    finally:
        lock.close()


def test_restart_releases_old_server_and_lock_before_launch(desktop, monkeypatch):
    old = []
    launches = []

    def window(url, httpd, log):
        old.append(httpd)
        httpd.restart_requested = True

    def launch(mode, port):
        assert mode == "app"
        assert old[0].socket.fileno() == -1
        assert not any(t.name == "nexo-server" and t.is_alive() for t in threading.enumerate())
        lock = app.InstanceLock()
        try:
            assert lock.acquire(port)
            # The replacement can bind the exact old port immediately.
            replacement = server.Server(("127.0.0.1", port), server.Handler)
            try:
                launches.append(replacement.server_address)
            finally:
                replacement.server_close()
        finally:
            lock.close()

    monkeypatch.setattr(app, "_native_window", window)
    monkeypatch.setattr(app, "launch", launch)
    app.run(0)
    assert len(launches) == 1


def test_watchdog_restarts_only_once_after_three_failures(monkeypatch):
    dashboard = app.Dashboard(None, logging.getLogger("test-watchdog"))
    events = []
    monkeypatch.setattr(dashboard.stop, "wait", lambda seconds: events.append(("wait", seconds)) or False)
    probes = iter([(False, "timeout")] * 3 + [(True, "")])
    monkeypatch.setattr(app, "_wait_health", lambda *args: next(probes))
    monkeypatch.setattr(dashboard, "halt", lambda close: events.append(("halt", close)))
    monkeypatch.setattr(dashboard, "start", lambda: events.append("start"))
    monkeypatch.setattr(dashboard, "background", lambda timeout: events.append(("background", timeout)))
    monkeypatch.setattr(server, "_queue_thread", None)
    dashboard.watchdog("http://127.0.0.1:23456/")
    assert events == [("wait", 30)] * 3 + [("halt", False), "start", ("background", 10)]
