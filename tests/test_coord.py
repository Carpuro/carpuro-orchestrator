import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from nexo import coord, mcp_server, work


def _commit(wt: Path, name: str) -> None:
    (wt / name).write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=wt, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=A", "commit", "-q", "-m", f"add {name}"], cwd=wt, check=True)


def test_overlapping_claims_are_refused_unless_forced(repo):
    r = str(repo)
    first = coord.claim(r, "claude", ["src/nexo/ui/"], "redesign")
    assert first["created"] and not first["conflicts"]
    clash = coord.claim(r, "codex", ["src/nexo/ui/interface.js"], "copy button")
    assert not clash["created"] and clash["conflicts"][0]["agent"] == "claude"
    assert coord.claim(r, "codex", ["src/nexo/*.py"], "py only")["created"]           # no overlap with ui/
    assert coord.claim(r, "claude", ["src/nexo/ui/index.html"])["created"]          # own claims never clash
    forced = coord.claim(r, "codex", ["src/nexo/ui/interface.js"], force=True)
    assert forced["created"] and forced["conflicts"]


def test_claims_expire_and_release(repo):
    r = str(repo)
    coord.claim(r, "kimi", ["a.py"], ttl_minutes=5)
    with coord.store.connect() as conn:
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        conn.execute("UPDATE claims SET expires_at = ?", (past,))
    assert coord.active_claims(r) == []
    coord.claim(r, "kimi", ["b.py", "c.py"])
    assert coord.release(r, "kimi") == 2 and coord.active_claims(r) == []


def test_inbox_tracks_read_per_agent(repo):
    r = str(repo)
    coord.post(r, "claude", "I changed api(); rebase please", "codex", "note")
    coord.post(r, "claude", "Heads up: tests now need node", "*")
    assert [m["body"] for m in coord.inbox(r, "codex")] == ["Heads up: tests now need node", "I changed api(); rebase please"]
    assert coord.inbox(r, "codex") == []                                              # already read
    assert len(coord.inbox(r, "kimi")) == 1                                           # only the broadcast
    assert coord.inbox(r, "claude") == []                                             # senders have read their own
    with pytest.raises(ValueError):
        coord.post(r, "claude", "x", kind="shout")


def test_handoff_sets_note_and_broadcasts(repo):
    item = work.start(repo, "codex", "Add copy button")
    coord.handoff(item["id"], "codex", "Button done; tests pending")
    assert work.get(item["id"])["note"] == "Button done; tests pending"
    assert coord.inbox(str(repo), "claude")[0]["kind"] == "handoff"


def test_merge_and_abandon_release_claims(repo):
    item = work.start(repo, "claude", "Claim then merge")
    coord.claim(str(repo), "claude", ["m.txt"], work_id=item["id"])
    _commit(Path(item["worktree"]), "m.txt")
    work.submit(item["id"])
    work.merge(item["id"])
    assert coord.active_claims(str(repo)) == []


def test_worktree_path_resolves_to_main_repo(repo):
    item = work.start(repo, "codex", "Resolve me")
    assert coord.main_repo(Path(item["worktree"]) / "src") == str(repo)


def test_activity_states_and_workers_summary(repo):
    item = work.start(repo, "claude", "Live state")
    assert work.items(str(repo))[0]["activity"]["state"] == "editing"
    _commit(Path(item["worktree"]), "live.py")
    (Path(item["worktree"]) / "live.py").write_text("x\ny\n", encoding="utf-8")
    act = work.items(str(repo))[0]["activity"]
    assert act["state"] == "editing" and act["commits"][0]["subject"] == "add live.py"
    assert act["numstat"] == [{"file": "live.py", "added": 2, "removed": 0}] and act["uncommitted"] == 1
    data = work.workers(str(repo))
    assert data["summary"] == {"total": 1, "working": 1, "idle": 0, "stalled": 0, "orphaned": 0, "ready": 0, "overlaps": 0}


def _call(server, name, args=None):
    result = asyncio.run(server.call_tool(name, args or {}))
    content = getattr(result, "structuredContent", None) or getattr(result, "structured_content", None)
    if content is None:
        content = json.loads(result.content[0].text)
    return content.get("result", content) if isinstance(content, dict) and set(content) == {"result"} else content


def test_mcp_tools_end_to_end(repo):
    claude = mcp_server.build("claude", str(repo))
    codex = mcp_server.build("codex", str(repo))
    names = {t.name for t in asyncio.run(claude.list_tools())}
    assert {"active_work", "start_work", "claim", "release", "post", "inbox", "handoff", "submit"} <= names

    started = _call(claude, "start_work", {"intent": "MCP flow"})
    assert Path(started["worktree"]).exists()
    assert _call(claude, "claim", {"paths": ["src/app.py"], "work_id": started["id"]})["created"]
    blocked = _call(codex, "claim", {"paths": ["src/app.py"]})
    assert blocked["conflicts"][0]["agent"] == "claude" and not blocked["created"]
    _call(codex, "post", {"message": "Need src/app.py for 10 min?", "to": "claude", "kind": "question"})
    assert _call(claude, "inbox")["messages"][0]["sender"] == "codex"

    board = _call(codex, "active_work")
    assert board["work"][0]["agent"] == "claude" and board["claims"][0]["path"] == "src/app.py"

    _commit(Path(started["worktree"]), "app.txt")
    done = _call(claude, "submit", {"work_id": started["id"], "note": "ready"})
    assert done["status"] == "submitted"
    assert coord.active_claims(str(repo)) == []                                       # submit released the claim
