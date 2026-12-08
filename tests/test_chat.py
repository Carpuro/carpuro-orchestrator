"""Tests for the Advisor chat backend and HTTP routes (fake agent, zero tokens)."""

from __future__ import annotations

import http.client
import json
import threading
from types import SimpleNamespace

import pytest

from nexo import availability, chat, roles, server


def test_send_creates_thread_and_two_messages():
    first = "Explain how Nexo isolates agent worktrees and merges safely across branches"
    res = chat.send(None, first, agent="fake", model="fake-m1", effort="low")
    tid = res["thread_id"]
    assert tid
    assert isinstance(res["reply"], str)
    assert res["agent"] == "fake"
    assert res["model"] == "fake-m1"

    threads = chat.list_threads()
    assert len(threads) == 1
    assert threads[0]["id"] == tid
    assert threads[0]["title"] == first[:60]
    assert len(threads[0]["title"]) == 60
    assert threads[0]["agent"] == "fake"
    assert threads[0]["model"] == "fake-m1"
    assert threads[0]["effort"] == "low"

    detail = chat.get_thread(tid)
    assert detail is not None
    assert len(detail["messages"]) == 2
    user_msg, asst_msg = detail["messages"]
    assert user_msg["role"] == "user"
    assert user_msg["text"] == first
    assert asst_msg["role"] == "assistant"
    assert asst_msg["text"] == res["reply"]
    assert asst_msg["agent"] == "fake"
    assert asst_msg["model"] == "fake-m1"


def test_auto_uses_advisor_role(monkeypatch):
    base = roles.load()
    monkeypatch.setattr(roles, "load", lambda: {
        **base,
        "advisor": {"agent": "fake", "model": "advisor-fast", "effort": "low"},
    })
    res = chat.send(None, "Which worker fits this task?", agent="auto")
    assert res["agent"] == "fake"
    assert res["model"] == "advisor-fast"
    assert res["effort"] == "low"

    detail = chat.get_thread(res["thread_id"])
    assert detail["agent"] == "auto"
    assert detail["messages"][1]["agent"] == "fake"
    assert detail["messages"][1]["model"] == "advisor-fast"


def test_signed_out_and_missing_agents_are_refused(monkeypatch):
    monkeypatch.setattr(availability, "snapshot", lambda: {
        "claude": {"name": "claude", "state": "signed_out", "login_hint": "Run claude login"},
        "codex": {"name": "codex", "state": "missing", "login_hint": "Install codex"},
    })
    with pytest.raises(ValueError, match="signed out"):
        chat.send(None, "Hello", agent="claude")
    with pytest.raises(ValueError, match="missing"):
        chat.send(None, "Hello", agent="codex")

    base = roles.load()
    monkeypatch.setattr(roles, "load", lambda: {
        **base,
        "advisor": {"agent": "claude", "model": "", "effort": ""},
    })
    with pytest.raises(ValueError, match="signed out"):
        chat.send(None, "Hello", agent="auto")

    assert chat.list_threads() == []


def test_summary_is_capped_and_refreshed_every_ten_messages(monkeypatch):
    prompts: list[str] = []
    seen_opts: list[dict] = []

    def fake_long_run(spec, role_name, prompt, cwd, log, timeout=120, opts=None):
        assert role_name == "reviewer"
        prompts.append(prompt)
        seen_opts.append(dict(opts or {}))
        if prompt.startswith("Summarize the conversation"):
            return SimpleNamespace(exit_code=0, output="S" * 2400)
        return SimpleNamespace(exit_code=0, output=f"reply-{len(prompts)}")

    monkeypatch.setattr(chat.agents, "run", fake_long_run)

    tid = None
    for i in range(10):
        res = chat.send(tid, f"question-{i}", agent="fake", model="sum-model", effort="medium")
        tid = res["thread_id"]

    detail = chat.get_thread(tid)
    assert detail is not None
    assert len(detail["messages"]) == 20
    assert 0 < len(detail["summary"]) <= chat.MAX_SUMMARY_CHARS
    assert len(detail["summary"]) == chat.MAX_SUMMARY_CHARS

    # 10 replies + 2 summary refreshes across 20 messages, all with the same model.
    assert len(prompts) == 12
    assert all(o == {"model": "sum-model", "effort": "medium"} for o in seen_opts)

    last_prompt = prompts[-1]
    assert last_prompt.startswith(chat.SYSTEM_LINE)
    assert "S" * chat.MAX_SUMMARY_CHARS in last_prompt
    assert "S" * (chat.MAX_SUMMARY_CHARS + 1) not in last_prompt
    assert "User: question-0" not in last_prompt
    assert "User: question-6" in last_prompt
    assert "User: question-8" in last_prompt
    assert last_prompt.endswith("User: question-9")


def test_delete_removes_thread_and_http_routes():
    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def request(method: str, path: str, body: dict | None = None) -> tuple[int, dict | str]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            headers = {"X-Nexo-Token": server.TOKEN}
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            ctype = resp.getheader("Content-Type") or ""
            return resp.status, (json.loads(raw) if "application/json" in ctype else raw)
        finally:
            conn.close()

    try:
        status, js = request("GET", "/chat.js")
        assert status == 200
        assert "initChat" in js

        status, sent = request("POST", "/api/chat/send", {"text": "Hello via HTTP", "agent": "fake"})
        assert status == 200
        tid = sent["thread_id"]
        assert tid and isinstance(sent["reply"], str)

        status, threads = request("GET", "/api/chat/threads")
        assert status == 200
        assert [t["id"] for t in threads] == [tid]

        status, detail = request("GET", f"/api/chat/threads/{tid}")
        assert status == 200
        assert len(detail["messages"]) == 2

        status, deleted = request("POST", f"/api/chat/threads/{tid}/delete", {})
        assert status == 200
        assert deleted == {"deleted": tid}

        status, threads = request("GET", "/api/chat/threads")
        assert status == 200
        assert threads == []

        status, _ = request("GET", f"/api/chat/threads/{tid}")
        assert status == 404
        assert chat.get_thread(tid) is None
        with chat._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM chat_messages WHERE thread_id = ?", (tid,)).fetchone()[0]
        assert count == 0
    finally:
        httpd.shutdown()
        httpd.server_close()
