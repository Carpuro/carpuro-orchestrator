import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from nexo import server, store


@pytest.fixture
def base_url():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(url, method="GET", body=None, token=server.TOKEN, host=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Nexo-Token", token)
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.loads(res.read() or b"null") if "json" in res.headers["Content-Type"] else res.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def wait_for(task_id, status, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = store.get(task_id)
        if row and row["status"] == status and task_id not in server._active:
            return row
        time.sleep(0.1)
    raise AssertionError(f"{task_id} never reached {status}: {store.get(task_id)['status']}")


def test_page_embeds_token(base_url):
    status, html = call(base_url + "/", token=None)
    assert status == 200 and server.TOKEN in html


def test_api_requires_token(base_url):
    assert call(base_url + "/api/tasks", token=None)[0] == 401
    assert call(base_url + "/api/tasks", token="wrong")[0] == 401


def test_tasks_since_filters_updates_and_returns_server_time(base_url):
    from datetime import datetime, timezone
    from urllib.parse import quote

    for task_id in ("aaaabbbb", "ccccdddd", "eeeeffff"):
        store.create(id=task_id, task="Test polling", repo="/unused", agent="fake", base="main",
                     branch="test", worktree="/unused/worktree")
    with store.connect() as conn:
        for task_id, updated in (("aaaabbbb", "2026-01-01T00:00:00+00:00"),
                                 ("ccccdddd", "2026-01-01T00:00:01+00:00"),
                                 ("eeeeffff", "2026-01-01T00:00:02+00:00")):
            conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (updated, task_id))
    before = datetime.now(timezone.utc)
    status, data = call(base_url + "/api/tasks?since=2026-01-01T00:00:01Z")
    assert status == 200
    assert [task["id"] for task in data["tasks"]] == ["eeeeffff"]
    assert before <= datetime.fromisoformat(data["server_time"]) <= datetime.now(timezone.utc)
    # ISO offsets compare as instants, and equality is excluded.
    assert call(base_url + "/api/tasks?since=" + quote("2025-12-31T18:00:01-06:00"))[1]["tasks"] == data["tasks"]
    assert call(base_url + "/api/tasks?since=" + quote(data["server_time"]))[1]["tasks"] == []
    assert len(call(base_url + "/api/tasks")[1]) == 3  # legacy list contract
    for invalid in ("", "bad", "2026-01-01T00:00:00"):
        assert call(base_url + "/api/tasks?since=" + invalid)[0] == 400


def test_task_trail_endpoint(base_url, repo):
    from nexo import graph

    task_id = graph.start("Create hello.txt", repo, "fake", "fake")
    url = f"{base_url}/api/tasks/{task_id}/trail"
    assert call(url, token=None)[0] == 401
    status, events = call(url)
    assert status == 200 and events[0]["kind"] == "created"
    assert events[-1]["data"]["verdict"] == "APPROVE"
    assert call(f"{base_url}/api/tasks/{task_id[:4]}/trail")[1] == events
    assert call(base_url + "/api/tasks/deadbeef/trail")[0] == 404
    assert call(f"{base_url}/api/tasks/{task_id}")[1]["trail"] == events


def test_running_detail_includes_live_worktree_changes_and_round_time(base_url, repo, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from pathlib import Path
    from nexo import gitops, graph, trail

    task_id = graph.start("Create hello.txt", repo, "fake", "fake")
    wt = Path(store.get(task_id)["worktree"])
    (wt / "README.md").write_text("staged\n", encoding="utf-8")
    gitops.git("add", "README.md", cwd=wt)
    (wt / "README.md").write_text("staged\nunstaged\n", encoding="utf-8")
    (wt / "new file.txt").write_text("new\nlines\n", encoding="utf-8")
    (wt / "binary.dat").write_bytes(b"\0binary")
    store.update(task_id, status="working (round 2)", rounds=2, worker_seconds=17)
    event_id = trail.add(f"task:{task_id}", "worker", "started", "Worker round 2 started", data={"round": 2})
    started = (datetime.now(timezone.utc) - timedelta(seconds=84)).isoformat()
    with store.connect() as conn:
        conn.execute("UPDATE task_events SET created_at=? WHERE id=?", (started, event_id))
    monkeypatch.setattr(server, "_active", {task_id})

    status, detail = call(f"{base_url}/api/tasks/{task_id}")
    assert status == 200 and detail["running"]
    assert detail["live_changes"] == {
        "files": ["README.md", "binary.dat", "hello.txt", "new file.txt"], "added": 5, "removed": 1,
    }
    assert 84 <= detail["current_round_seconds"] < 95
    assert detail["worker_seconds"] == 17  # completed time is separate from this round
    (wt / "new file.txt").write_text("new\nlines\nagain\n", encoding="utf-8")
    assert call(f"{base_url}/api/tasks/{task_id}")[1]["live_changes"]["added"] == 6


def test_rejects_foreign_host(base_url):
    assert call(base_url + "/api/tasks", host="evil.example.com")[0] == 403


def test_create_review_and_approve_through_api(base_url, repo):
    status, res = call(base_url + "/api/tasks", "POST",
                       {"task": "Create hello.txt", "repo": str(repo), "agent": "fake", "reviewer": "fake"})
    assert status == 201
    task_id = res["id"]
    wait_for(task_id, "awaiting_approval")

    status, detail = call(f"{base_url}/api/tasks/{task_id}")
    assert status == 200
    assert "hello.txt" in detail["diff"]
    assert any(log["name"].startswith("review-") for log in detail["logs"])

    assert call(f"{base_url}/api/tasks/{task_id}/revise", "POST", {"feedback": ""})[0] == 400
    assert call(f"{base_url}/api/tasks/{task_id}/approve", "POST", {})[0] == 202
    wait_for(task_id, "merged")
    assert (repo / "hello.txt").exists()
    assert "hello.txt" in call(f"{base_url}/api/tasks/{task_id}")[1]["diff"]  # archived diff
    assert call(f"{base_url}/api/tasks/{task_id}/approve", "POST", {})[0] == 400


@pytest.mark.parametrize("action", ["rebase", "resolve"])
def test_task_merge_readiness_and_recovery_api(base_url, repo, action):
    from nexo import gitops, graph
    from nexo import settings
    settings.save({"auto_resolve_conflicts": False})  # exercise the owner's manual recovery route

    task_id = graph.start("Create hello.txt RESOLVE_REBASE", repo, "fake", "fake")
    url = f"{base_url}/api/tasks/{task_id}"
    data = call(url)[1]
    assert data["readiness"]["ready"]
    assert {"committed", "base_exists", "conflicts", "behind"} <= {c["key"] for c in data["readiness"]["checks"]}
    assert call(url + "/" + action, "POST", {})[0] == 202
    wait_for(task_id, "awaiting_approval")
    (repo / "hello.txt").write_text("owner\n", encoding="utf-8")
    gitops.commit_all(repo, "Owner version")
    assert call(url + "/approve", "POST", {})[0] == 400
    data = call(url)[1]
    assert not data["readiness"]["ready"]
    assert data["merge_conflicts"] == ["hello.txt"]
    assert call(url + "/" + action, "POST", {})[0] == 202
    wait_for(task_id, "awaiting_approval")
    assert store.get(task_id)["rounds"] == 1
    assert gitops.git("status", "--porcelain", cwd=repo) == ""


def test_logos_are_public_svg(base_url):
    req = urllib.request.Request(base_url + "/logos/claude-color.svg")
    with urllib.request.urlopen(req) as res:
        assert res.headers["Content-Type"] == "image/svg+xml"
        assert b"<svg" in res.read()
    assert call(base_url + "/logos/unknown-agent.svg", token=None)[0] == 404
    assert call(base_url + "/logos/..%2Fserver.svg", token=None)[0] != 200


def test_agents_endpoint_reports_states(base_url):
    status, agents_list = call(base_url + "/api/agents")
    assert status == 200
    assert {a["name"] for a in agents_list} == {"claude", "codex", "kimi", "antigravity"}
    assert all("state" in a and "login_hint" in a for a in agents_list)


def test_signed_out_agent_cannot_start_a_task(base_url, repo):
    from nexo import availability

    availability._update("kimi", installed=True, signed_in=False)
    status, res = call(base_url + "/api/tasks", "POST",
                       {"task": "x", "repo": str(repo), "agent": "kimi", "reviewer": ""})
    assert status == 400 and "signed out" in res["error"]


def test_bad_repo_is_a_400(base_url, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    status, res = call(base_url + "/api/tasks", "POST",
                       {"task": "x", "repo": str(tmp_path), "agent": "fake", "reviewer": ""})
    assert status == 400 and "error" in res


def test_repository_must_be_explicit(base_url):
    for repo in (None, "", "   "):
        status, res = call(base_url + "/api/tasks", "POST",
                           {"task": "Continue Nexo", "repo": repo, "agent": "fake", "reviewer": ""})
        assert status == 400 and "Select the repository" in res["error"]


def test_usage_api_and_policy(base_url):
    status, data = call(base_url + "/api/usage")
    assert status == 200 and "claude" in data["agents"]
    assert data["policy"]["reserve_percent"] == 20
    assert call(base_url + "/api/usage-policy", "POST",
                {"reserve_percent": 30, "conserve_percent": 60, "fallback": False})[0] == 200
    assert call(base_url + "/api/usage")[1]["policy"]["fallback"] is False
    assert call(base_url + "/api/usage-policy", "POST",
                {"reserve_percent": 50, "conserve_percent": 70})[0] == 400


def test_task_list_observes_each_worktree_once_per_request(base_url, monkeypatch):
    from collections import Counter
    from nexo import queueing

    ids = [f"{n:08x}" for n in range(1, 8)]
    for n, task_id in enumerate(ids):
        store.create(id=task_id, task="CONTEXT MANIFEST: src/example.py", repo="/repo", agent="fake",
                     base="main", branch="test", worktree="/unused/worktree")
        store.update(task_id, status="awaiting_approval" if n < 2 else "backlog")
    calls = Counter()
    current_file = "src/first.py"

    def predicted(row):
        calls[row["id"]] += 1
        return [current_file]

    monkeypatch.setattr(queueing, "predicted", predicted)
    for endpoint in ("/api/tasks?since=1970-01-01T00:00:00Z", "/api/tasks"):
        calls.clear()
        status, payload = call(base_url + endpoint)
        rows = payload["tasks"] if isinstance(payload, dict) else payload
        assert status == 200 and len(rows) == len(ids)
        assert calls == Counter({task_id: 1 for task_id in ids})
        assert all(row["predicted_files"] == [current_file] for row in rows)
        assert all(hit["files"] == [current_file] for row in rows for hit in row["may_conflict"])
        current_file = "src/second.py"  # A later request observes new edits, not cached files.
