"""Agent coordination: soft file claims and messages between agents.

- Claims are *soft* reservations ("I am changing src/nexo/ui/interface.js"). They
  expire (default 2 h) so a crashed session never blocks anyone forever, and a
  claim that overlaps another agent's claim is refused unless forced, so the
  agent has to talk to the other one first.
- Messages form a per-repo board: to one agent or to everyone ("*"). Each agent
  has its own read marker, so `inbox` only returns what it has not seen.
- Handoffs are messages of kind "handoff" plus the work item's note.

Used by the MCP server (Claude, Codex) and by the `nexo` CLI (Kimi, humans).
"""

from __future__ import annotations

import fnmatch
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import gitops, store, work

SCHEMA = """
CREATE TABLE IF NOT EXISTS claims (
    id          TEXT PRIMARY KEY,
    repo        TEXT NOT NULL,
    agent       TEXT NOT NULL,
    work_id     TEXT,
    path        TEXT NOT NULL,          -- file, folder/ or glob, relative to the repo
    reason      TEXT,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    released_at TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id          TEXT PRIMARY KEY,
    repo        TEXT NOT NULL,
    sender      TEXT NOT NULL,
    recipient   TEXT NOT NULL,          -- agent name or '*'
    kind        TEXT NOT NULL,          -- note | handoff | question
    work_id     TEXT,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    read_by     TEXT NOT NULL DEFAULT '[]'
);
"""
DEFAULT_TTL_MINUTES = 120
KINDS = ("note", "handoff", "question")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _rows(sql: str, args=()) -> list[dict]:
    with store.connect() as conn:
        conn.executescript(SCHEMA)
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _exec(sql: str, args=()) -> None:
    with store.connect() as conn:
        conn.executescript(SCHEMA)
        conn.execute(sql, args)


def main_repo(path: str | Path) -> str:
    """The main checkout for a path, even when the path is inside an agent worktree."""
    item = work.for_path(path)
    if item:
        return item["repo"]
    return str(gitops.repo_root(Path(path)))


def _norm(path: str) -> str:
    return path.replace("\\", "/").strip().lstrip("./")


def _overlaps(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    if a == b or fnmatch.fnmatch(a, b) or fnmatch.fnmatch(b, a):
        return True
    return (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


# ------------------------------------------------------------------ claims

def active_claims(repo: str) -> list[dict]:
    now = _iso(_now())
    return _rows("SELECT * FROM claims WHERE repo = ? AND released_at IS NULL AND expires_at > ? ORDER BY created_at",
                 (str(Path(repo)), now))


def claim(repo: str, agent: str, paths: list[str], reason: str = "", work_id: str | None = None,
          ttl_minutes: int = DEFAULT_TTL_MINUTES, force: bool = False) -> dict:
    """Reserve paths. Returns created claims and any conflicts (nothing is created on conflict unless forced)."""
    repo = str(Path(repo))
    paths = [_norm(p) for p in paths if p and p.strip()]
    if not paths:
        raise ValueError("Name at least one file, folder/ or glob to claim")
    ttl = max(5, min(int(ttl_minutes), 24 * 60))
    conflicts = []
    for c in active_claims(repo):
        if c["agent"] == agent:
            continue
        hit = [p for p in paths if _overlaps(p, c["path"])]
        if hit:
            conflicts.append({"claim": c["id"], "agent": c["agent"], "path": c["path"], "reason": c["reason"],
                              "expires_at": c["expires_at"], "yours": hit})
    if conflicts and not force:
        return {"created": [], "conflicts": conflicts,
                "advice": "Another agent holds these paths. Message them (post) or wait; use force only if they agreed."}
    created = []
    now = _now()
    for p in paths:
        cid = store.new_id()
        _exec("INSERT INTO claims (id, repo, agent, work_id, path, reason, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
              (cid, repo, agent, work_id, p, reason.strip()[:200], _iso(now), _iso(now + timedelta(minutes=ttl))))
        created.append({"id": cid, "path": p})
    return {"created": created, "conflicts": conflicts}


def release(repo: str, agent: str, claim_id: str | None = None, work_id: str | None = None) -> int:
    """Release one claim, all of a work item's claims, or all of this agent's claims in the repo."""
    now = _iso(_now())
    if claim_id:
        sql, args = "UPDATE claims SET released_at = ? WHERE id = ? AND agent = ? AND released_at IS NULL AND expires_at > ?", (now, claim_id, agent, now)
    elif work_id:
        sql, args = "UPDATE claims SET released_at = ? WHERE work_id = ? AND released_at IS NULL AND expires_at > ?", (now, work_id, now)
    else:
        sql, args = "UPDATE claims SET released_at = ? WHERE repo = ? AND agent = ? AND released_at IS NULL AND expires_at > ?", (now, str(Path(repo)), agent, now)
    with store.connect() as conn:
        conn.executescript(SCHEMA)
        return conn.execute(sql, args).rowcount


# ------------------------------------------------------------------ messages

def post(repo: str, sender: str, body: str, recipient: str = "*", kind: str = "note", work_id: str | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if not body.strip():
        raise ValueError("Message is empty")
    mid = store.new_id()
    _exec("INSERT INTO messages (id, repo, sender, recipient, kind, work_id, body, created_at, read_by) "
          "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
          (mid, str(Path(repo)), sender, recipient or "*", kind, work_id, body.strip()[:4000], _iso(_now()), json.dumps([sender])))
    return {"id": mid}


def inbox(repo: str, agent: str, unread_only: bool = True, limit: int = 30, mark_read: bool = True) -> list[dict]:
    rows = _rows("SELECT * FROM messages WHERE repo = ? AND (recipient = '*' OR recipient = ?) ORDER BY created_at DESC, rowid DESC LIMIT ?",
                 (str(Path(repo)), agent, limit))
    out = []
    for r in rows:
        read_by = json.loads(r["read_by"] or "[]")
        if unread_only and agent in read_by:
            continue
        out.append({k: r[k] for k in ("id", "sender", "recipient", "kind", "work_id", "body", "created_at")})
        if mark_read and agent not in read_by:
            read_by.append(agent)
            _exec("UPDATE messages SET read_by = ? WHERE id = ?", (json.dumps(read_by), r["id"]))
    return out


def board(repo: str, limit: int = 20) -> list[dict]:
    """Recent messages for the dashboard (does not mark anything read)."""
    rows = _rows("SELECT * FROM messages WHERE repo = ? ORDER BY created_at DESC, rowid DESC LIMIT ?", (str(Path(repo)), limit))
    for r in rows:
        r["read_by"] = json.loads(r["read_by"] or "[]")
    return rows


def overview(limit: int = 8) -> dict:
    """All active claims and the latest messages across repos (dashboard; reads nothing as 'read')."""
    now = _iso(_now())
    claims = _rows("SELECT * FROM claims WHERE released_at IS NULL AND expires_at > ? ORDER BY created_at", (now,))
    messages = _rows("SELECT * FROM messages ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
    for m in messages:
        m["read_by"] = json.loads(m["read_by"] or "[]")
    return {"claims": claims, "messages": messages}


def handoff(work_id: str, agent: str, summary: str) -> dict:
    """Record what is done and what is pending: work note + broadcast message."""
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    _exec_note(item["id"], summary)
    return post(item["repo"], agent, summary, "*", "handoff", item["id"])


def _exec_note(work_id: str, note: str) -> None:
    with store.connect() as conn:
        conn.executescript(work.SCHEMA)
        conn.execute("UPDATE work SET note = ?, updated_at = ? WHERE id = ?", (note.strip()[:500], _iso(_now()), work_id))
