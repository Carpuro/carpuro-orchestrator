import json
import logging
import threading
from io import BytesIO

import pytest

from nexo import __version__, app
from test_server import base_url, call


@pytest.mark.parametrize("health,expected", [
    ({"app": "nexo", "version": __version__, "running_code": app.runtime.RUNNING}, True),
    ({"app": "nexo", "version": __version__}, False),  # old backends lack source identity
    ({"app": "nexo", "version": "0.1.0"}, False),
    ({"app": "nexo", "version": __version__, "stale": True}, False),
    ({"app": "other", "version": __version__}, False),
    ([], False),
])
def test_launcher_reuses_only_a_healthy_matching_backend(monkeypatch, health, expected):
    requests = []

    def open_url(url, timeout):
        requests.append((url, timeout))
        return BytesIO(json.dumps(health).encode())

    monkeypatch.setattr(app.urllib.request, "urlopen", open_url)
    assert app._already_running("http://127.0.0.1:8765/") is expected
    assert requests == [("http://127.0.0.1:8765/api/health", 2)]


def test_launcher_does_not_attach_to_a_hung_backend(monkeypatch):
    def blocked(*a, **k):
        raise TimeoutError("not responding")

    monkeypatch.setattr(app.urllib.request, "urlopen", blocked)
    assert not app._already_running("http://127.0.0.1:8765/")


def test_health_has_no_credentials_and_needs_no_token(base_url):
    status, health = call(base_url + "/api/health", token=None)
    # Only identity and version strings: no credentials, paths or tokens.
    assert status == 200
    assert health["app"] == "nexo" and health["version"] == health["installed"] == __version__
    assert health["running_code"] == health["disk_code"] and not health["stale"]
    assert set(health) == {"app", "version", "installed", "running_code", "disk_code", "stale", "restart_available"}


def test_running_server_keeps_matching_frontend_when_source_changes(monkeypatch):
    from nexo import server

    class Resource:
        content = b"original UI"

        def joinpath(self, name):
            return self

        def read_bytes(self):
            return self.content

    resource = Resource()
    monkeypatch.setattr(server.resources, "files", lambda _: resource)
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    try:
        resource.content = b"new incompatible UI"
        handler = object.__new__(server.Handler)
        handler.server = httpd
        assert handler._asset("ui/index.html") == b"original UI"
        assert handler._asset("ui/interface.js") == b"original UI"
    finally:
        httpd.server_close()


@pytest.mark.parametrize("restart", [False, True])
def test_desktop_starts_one_queue_runner_and_stops_it(monkeypatch, restart):
    from nexo import server

    entered = threading.Event()
    exited = threading.Event()
    stops, approvals, launches = [], [], []

    def queue_runner(stop):
        stops.append(stop)
        entered.set()
        try:
            assert stop.wait(5)
        finally:
            exited.set()

    def window(url, httpd, log):
        assert entered.wait(2)
        assert approvals == [True]
        # Repeated startup calls must reuse the process's live runner.
        assert server.start_background(httpd) is stops[0]
        assert server.start_background(httpd) is stops[0]
        assert len(stops) == 1
        assert not stops[0].is_set()
        httpd.restart_requested = restart

    monkeypatch.setattr(app, "_log", lambda: logging.getLogger("test-startup"))
    monkeypatch.setattr(app, "_already_running", lambda url: False)
    monkeypatch.setattr(app, "_native_window", window)
    monkeypatch.setattr(app, "_fallback_window", lambda *args: pytest.fail("Unexpected window fallback"))
    monkeypatch.setattr(app, "launch", lambda *args: launches.append(args))
    monkeypatch.setattr(server, "run_pending_approve", lambda: approvals.append(True))
    monkeypatch.setattr(server, "_queue_runner", queue_runner)
    monkeypatch.setattr(server, "_queue_thread", None)
    monkeypatch.setattr(server, "_queue_stop", None)

    app.run(port=0)

    assert len(stops) == 1 and stops[0].is_set()
    assert exited.wait(2)
    server._queue_thread.join(2)
    assert approvals == [True]
    assert len(launches) == int(restart)
    if restart:
        assert launches[0][0] == "app"
