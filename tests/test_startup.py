import json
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
