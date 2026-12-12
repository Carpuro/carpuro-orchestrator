"""Activity is computed from local fixtures only, without invoking model CLIs."""

import json
import os
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from nexo import activity, config, gitops, server, store


@pytest.fixture(params=[
    ("codex", "exec\npowershell -Command Get-Content src/app.py\napply_patch\nfile update\npython -m pytest -q\nI am checking the result.\nerror: command failed\n",
     ["command", "read", "edit", "edit", "test", "message", "error"]),
    ("claude", '\n'.join([
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "app.py"}},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "app.py"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q"}}]}}),
        '⏺ Bash(git status)',
        'I will read the output.',
        'Permission denied',
    ]) + '\n', ["read", "edit", "test", "command", "message", "error"]),
    ("agy", "[agy] read_file src/app.py\n[tool] replace_file_content src/app.py\n▶ run_command npm test\n[agy] run_command git status\nChecking the patch.\n[nexo] timed out after 30s\n",
     ["read", "edit", "test", "command", "message", "error"]),
])
def cli_log(request):
    return request.param


def test_cli_parser_fixtures(cli_log):
    _, text, kinds = cli_log
    events = [event for line in text.splitlines() for event in activity.parse_line(line, "2026-12-10T00:00:00Z")]
    assert [event["kind"] for event in events] == kinds
    assert all(set(event) == {"t", "kind", "text"} for event in events)


def test_stream_event_and_windows_shell():
    line = json.dumps({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {
        "type": "tool_use", "name": "Bash", "input": {"command": "npm test"}}}})
    assert activity.parse_line(line, "now")[0]["kind"] == "test"
    shell = r'''"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe" -Command "python -m pytest"'''
    assert activity.parse_line(shell, "now")[0]["kind"] == "test"
    assert activity.parse_line("\x1b[31merror: broken\x1b[0m", "now")[0]["kind"] == "error"


@pytest.fixture
def task_log(tmp_path):
    row = {"id": "aaaabbbb", "rounds": 2, "worktree": str(tmp_path / "missing")}
    folder = config.home() / "logs" / row["id"]
    folder.mkdir(parents=True)
    (folder / "worker-1.log").write_text("old round\n", encoding="utf-8")
    path = folder / "worker-2.log"
    return row, path


def test_byte_offset_paging_and_partial_utf8(task_log, monkeypatch):
    row, path = task_log
    monkeypatch.setattr(activity, "PAGE_BYTES", 1)
    path.write_bytes("Read café.py\nEdit app.py\n".encode() + b'message caf\xc3')
    first = activity.page(row, running=True)
    assert first["offset"] == len("Read café.py\n".encode())
    assert first["has_more"]
    second = activity.page(row, first["offset"], first["source"], running=True)
    assert second["events"][0]["kind"] == "edit"
    third = activity.page(row, second["offset"], second["source"], running=True)
    assert third["offset"] == second["offset"] and third["events"] == []
    with path.open("ab") as log:
        log.write(b'\xa9\n')
    last = activity.page(row, third["offset"], third["source"], running=True)
    assert last["events"][0]["text"] == "message café"
    assert activity.page(row, last["offset"], last["source"])["events"] == []


def test_round_fallback_truncation_and_final_line(task_log):
    row, path = task_log
    path.write_text("Read initial.py\n", encoding="utf-8")
    first = activity.page(row)
    path.write_text("Edit x", encoding="utf-8")
    truncated = activity.page(row, first["offset"], first["source"])
    assert truncated["reset"] and truncated["events"][0]["text"] == "Edit x"
    fallback = path.with_name("worker-2-antigravity.log")
    fallback.write_text("Read fallback.py\n", encoding="utf-8")
    os.utime(fallback, ns=(path.stat().st_mtime_ns + 1000000,) * 2)
    changed = activity.page(row, truncated["offset"], truncated["source"])
    assert changed["reset"] and "fallback.py" in changed["events"][0]["text"]
    row["rounds"] = 3
    empty = activity.page(row, changed["offset"], changed["source"], running=True)
    assert empty["reset"] and empty["events"] == [] and empty["offset"] == 0
    path.with_name("worker-3.log").write_text("Read current.py\n", encoding="utf-8")
    current = activity.page(row, changed["offset"], changed["source"])
    assert current["reset"] and "current.py" in current["events"][0]["text"]


def test_blank_page_still_advances(task_log, monkeypatch):
    row, path = task_log
    monkeypatch.setattr(activity, "PAGE_BYTES", 1)
    path.write_bytes(b"\nRead app.py\n")
    blank = activity.page(row)
    assert blank["offset"] == 1 and blank["events"] == [] and blank["has_more"]
    assert activity.page(row, blank["offset"], blank["source"])["events"][0]["kind"] == "read"


def test_live_git_changes_and_redaction(task_log, repo, monkeypatch):
    row, path = task_log
    row["worktree"] = str(repo)
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    (repo / "café file.py").write_text("new\n", encoding="utf-8")
    gitops.git("mv", "README.md", "renamed.md", cwd=repo)
    path.write_text("Bash echo secret-value\n", encoding="utf-8")
    monkeypatch.setattr(activity.connections, "known_values", lambda: ["secret-value"])
    result = activity.page(row)
    assert "secret-value" not in json.dumps(result)
    assert {file["path"] for file in result["files"]} == {"renamed.md", "café file.py"}
    assert any("R" in file["status"] for file in result["files"])


def test_activity_http_validation_and_paging(task_log):
    row, path = task_log
    store.create(id=row["id"], task="Activity fixture", repo="unused", agent="fake", base="main",
                 branch="test", worktree=row["worktree"])
    store.update(row["id"], rounds=2)
    path.write_text("Read app.py\n", encoding="utf-8")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def get(suffix, token=server.TOKEN):
        request = urllib.request.Request(f"http://127.0.0.1:{httpd.server_port}/api/tasks/{suffix}",
                                         headers={"X-Nexo-Token": token})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    try:
        assert get("aaaabbbb/activity", token="wrong")[0] == 401
        assert get("deadbeef/activity")[0] == 404
        for offset in ("-1", "bad", ""):
            assert get("aaaabbbb/activity?after=" + offset)[0] == 400
        status, data = get("aaaa/activity?after=0")
        assert status == 200 and data["events"][0]["kind"] == "read"
        assert get(f"aaaa/activity?after={data['offset']}")[1]["events"] == []
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
