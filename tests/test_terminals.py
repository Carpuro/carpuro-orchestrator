import queue
import time

import pytest

from nexo import terminals
from test_server import base_url, call


class FakePTY:
    def __init__(self):
        self.output = queue.Queue()
        self.written = []
        self.size = None
        self.closed = False

    def read(self, size):
        data = self.output.get(timeout=10)
        if data is None:
            raise EOFError()
        return data

    def write(self, data):
        self.written.append(data)

    def setwinsize(self, rows, cols):
        self.size = (rows, cols)

    def close(self, force=False):
        self.closed = force
        self.output.put(None)


@pytest.fixture
def manager(monkeypatch):
    instance = terminals.Manager()
    monkeypatch.setattr(terminals, "manager", instance)
    monkeypatch.setattr(terminals.shutil, "which", lambda n: n + ".exe")
    monkeypatch.setattr(terminals, "_spawn", lambda *a: FakePTY())
    yield instance
    instance.close_all()


def wait_cursor(session, expected):
    end = time.monotonic() + 2
    while session.cursor < expected and time.monotonic() < end:
        time.sleep(.005)
    assert session.cursor == expected


def test_terminal_input_resize_replay_and_close(manager, repo):
    item = manager.create(repo, "codex", task_id="demo")
    session = manager.get(item["id"])
    session.process.output.put("hello 世界")
    wait_cursor(session, 8)
    assert session.poll(0)["data"] == "hello 世界"
    assert session.poll(6)["data"] == "世界"
    assert session.poll(8)["data"] == ""
    session.write("\x03")
    assert session.process.written == ["\x03"]
    session.resize(50, 120)
    assert session.process.size == (50, 120)
    assert manager.list()[0]["task_id"] == "demo"
    process = session.process
    manager.close(session.id)
    assert process.closed and manager.list() == []


def test_terminal_replay_is_bounded(manager, repo, monkeypatch):
    monkeypatch.setattr(terminals, "MAX_BUFFER", 10)
    item = manager.create(repo)
    session = manager.get(item["id"])
    session.process.output.put("01234567")
    wait_cursor(session, 8)
    session.process.output.put("abcdefgh")
    wait_cursor(session, 16)
    data = session.poll(0)
    assert data["truncated"] and data["data"] == "abcdefgh"


def test_terminal_limit_and_cleanup(manager, repo, monkeypatch):
    monkeypatch.setattr(terminals, "MAX_SESSIONS", 2)
    manager.create(repo)
    manager.create(repo)
    with pytest.raises(ValueError, match="maximum"):
        manager.create(repo)
    manager.close_all()
    assert manager.list() == []


def test_terminal_api_authentication_and_lifecycle(base_url, manager, repo):
    assert call(base_url + "/api/terminals", "POST", {"repo": str(repo)}, token=None)[0] == 401
    assert call(base_url + "/api/terminals", "POST", {})[0] == 400
    status, item = call(base_url + "/api/terminals", "POST", {"repo": str(repo), "profile": "shell"})
    assert status == 201
    url = base_url + "/api/terminals/" + item["id"]
    assert call(url, token=None)[0] == 401
    assert call(url + "/input", "POST", {"data": "hello\r"})[0] == 200
    assert manager.get(item["id"]).process.written == ["hello\r"]
    assert call(url + "/resize", "POST", {"rows": 30, "cols": 110})[0] == 200
    assert call(url + "/close", "POST", {})[0] == 200
    assert call(url)[0] == 400


def test_cli_command_does_not_use_headless_mode(manager):
    argv = terminals.command("codex")
    assert "-NoExit" in argv and "-Command" in argv
    assert argv[-1] == "& 'codex.exe'"
    assert "exec" not in argv


def test_terminal_input_is_bounded(manager, repo):
    session = manager.get(manager.create(repo)["id"])
    with pytest.raises(ValueError, match="too large"):
        session.write("x" * 70000)
