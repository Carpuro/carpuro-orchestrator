"""Advisor chat: saved threads, rolling summary, read-only agent execution."""

from __future__ import annotations

import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import agents, availability, roles, store

SYSTEM_LINE = "You are Nexo's advisor. Be concise."
MAX_SUMMARY_CHARS = 1500
RECENT_LIMIT = 6
SUMMARY_INTERVAL = 10
TITLE_CHARS = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    agent         TEXT NOT NULL DEFAULT 'auto',
    model         TEXT NOT NULL DEFAULT '',
    effort        TEXT NOT NULL DEFAULT '',
    summary       TEXT NOT NULL DEFAULT '',
    summary_count INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id         TEXT PRIMARY KEY,
    thread_id  TEXT NOT NULL,
    role       TEXT NOT NULL,
    text       TEXT NOT NULL,
    agent      TEXT NOT NULL DEFAULT '',
    model      TEXT NOT NULL DEFAULT '',
    seconds    REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_messages_thread ON chat_messages(thread_id, created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def _connect():
    with store.connect() as conn:
        conn.executescript(SCHEMA)
        yield conn


def _title(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ")[:TITLE_CHARS]


def _resolve(agent: str | None, model: str | None, effort: str | None) -> tuple[str, str, str, str, str, str]:
    choice = (agent or "auto").strip()
    if choice == "auto":
        adv = roles.load()["advisor"]
        run_agent = adv["agent"]
        run_model = (model or adv.get("model") or "").strip()
        run_effort = (effort or adv.get("effort") or "").strip()
        return run_agent, run_model, run_effort, "auto", "", (effort or "").strip()
    run_agent = choice
    run_model = (model or "").strip()
    run_effort = (effort or "").strip()
    return run_agent, run_model, run_effort, run_agent, run_model, run_effort


def _check_available(agent_name: str):
    try:
        spec = agents.get(agent_name)
    except KeyError as exc:
        raise ValueError(f"Unknown agent '{agent_name}'") from exc
    snap = availability.snapshot()
    entry = snap.get(agent_name)
    if entry and entry.get("state") in ("signed_out", "missing"):
        state = entry["state"].replace("_", " ")
        hint = entry.get("login_hint") or ""
        raise ValueError(f"{agent_name} is {state}" + (f": {hint}" if hint else ""))
    return spec


def _format_messages(messages: list[dict]) -> str:
    return "\n\n".join(
        f"{'User' if m['role'] == 'user' else 'Advisor'}: {m['text']}" for m in messages
    )


def _summarize(previous: str, chunk: list[dict], spec, agent_name: str, model: str, effort: str) -> str:
    parts = [
        "Summarize the conversation history below into concise factual notes "
        "(context, decisions, open questions) in under 1,200 characters. Plain text only."
    ]
    if previous:
        parts.append(f"Previous summary:\n{previous[:MAX_SUMMARY_CHARS]}")
    parts.append(f"Messages:\n{_format_messages(chunk)}")
    prompt = "\n\n".join(parts)
    with tempfile.TemporaryDirectory(prefix="nexo-chat-sum-") as tmp:
        log = Path(tmp) / "summary.log"
        result = agents.run(spec, "reviewer", prompt, Path(tmp), log, timeout=60,
                            opts={"model": model, "effort": effort})
    availability.note_run(agent_name, result.exit_code, result.output)
    out = (result.output or "").strip() if result.exit_code == 0 else ""
    if not out:
        fallback = ((previous + "\n") if previous else "") + "\n".join(
            f"{m['role']}: {m['text']}" for m in chunk
        )
        return fallback.strip()[-MAX_SUMMARY_CHARS:]
    return out[:MAX_SUMMARY_CHARS]


def build_prompt(summary: str, recent: list[dict], text: str) -> str:
    parts = [SYSTEM_LINE]
    if summary:
        parts.append(f"Summary of earlier messages:\n{summary[:MAX_SUMMARY_CHARS]}")
    if recent:
        parts.append(f"Recent messages:\n{_format_messages(recent[-RECENT_LIMIT:])}")
    parts.append(f"User: {text}")
    return "\n\n".join(parts)


def list_threads(limit: int = 100) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, title, agent, model, effort, summary, summary_count, created_at, updated_at "
            "FROM chat_threads ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_thread(thread_id: str) -> dict | None:
    if not thread_id:
        return None
    with _connect() as conn:
        row = conn.execute("SELECT * FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        if row is None:
            return None
        msgs = conn.execute(
            "SELECT id, thread_id, role, text, agent, model, seconds, created_at "
            "FROM chat_messages WHERE thread_id = ? ORDER BY created_at ASC, rowid ASC",
            (thread_id,),
        ).fetchall()
    data = dict(row)
    data["messages"] = [dict(m) for m in msgs]
    return data


def delete_thread(thread_id: str) -> bool:
    if not thread_id:
        return False
    with _connect() as conn:
        cur = conn.execute("DELETE FROM chat_threads WHERE id = ?", (thread_id,))
        conn.execute("DELETE FROM chat_messages WHERE thread_id = ?", (thread_id,))
    return cur.rowcount > 0


def send(
    thread_id: str | None,
    text: str,
    agent: str = "auto",
    model: str = "",
    effort: str = "",
) -> dict:
    clean = (text or "").strip()
    if not clean:
        raise ValueError("Write a message before sending")

    run_agent, run_model, run_effort, saved_agent, saved_model, saved_effort = _resolve(agent, model, effort)
    spec = _check_available(run_agent)

    if thread_id:
        existing = get_thread(thread_id)
        if existing is None:
            raise ValueError(f"Chat thread '{thread_id}' not found")
        history = existing["messages"]
        summary = (existing.get("summary") or "")[:MAX_SUMMARY_CHARS]
        summary_count = int(existing.get("summary_count") or 0)
    else:
        history = []
        summary = ""
        summary_count = 0

    older = history[:-RECENT_LIMIT]
    recent = history[-RECENT_LIMIT:]
    if older and (not summary or len(history) - summary_count >= SUMMARY_INTERVAL):
        prev_upto = max(0, min(len(older), summary_count - RECENT_LIMIT))
        chunk = older[prev_upto:] or older
        summary = _summarize(summary, chunk, spec, run_agent, run_model, run_effort)
        summary_count = len(history)

    prompt = build_prompt(summary, recent, clean)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="nexo-chat-") as tmp:
        log = Path(tmp) / "chat.log"
        result = agents.run(spec, "reviewer", prompt, Path(tmp), log, timeout=120,
                            opts={"model": run_model, "effort": run_effort})
    seconds = round(time.monotonic() - started, 1)
    availability.note_run(run_agent, result.exit_code, result.output)
    if result.exit_code != 0:
        detail = (result.output or "").strip()[:300] or f"exit {result.exit_code}"
        raise ValueError(f"{run_agent} failed: {detail}")
    reply = (result.output or "").strip()

    user_ts = _now()
    reply_ts = _now()
    tid = thread_id or store.new_id()
    with _connect() as conn:
        if thread_id:
            conn.execute(
                "UPDATE chat_threads SET agent = ?, model = ?, effort = ?, summary = ?, "
                "summary_count = ?, updated_at = ? WHERE id = ?",
                (saved_agent, saved_model, saved_effort, summary, summary_count, reply_ts, tid),
            )
        else:
            conn.execute(
                "INSERT INTO chat_threads (id, title, agent, model, effort, summary, summary_count, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (tid, _title(clean), saved_agent, saved_model, saved_effort, summary, summary_count, user_ts, reply_ts),
            )
        conn.execute(
            "INSERT INTO chat_messages (id, thread_id, role, text, agent, model, seconds, created_at) "
            "VALUES (?, ?, 'user', ?, '', '', 0, ?)",
            (store.new_id(), tid, clean, user_ts),
        )
        conn.execute(
            "INSERT INTO chat_messages (id, thread_id, role, text, agent, model, seconds, created_at) "
            "VALUES (?, ?, 'assistant', ?, ?, ?, ?, ?)",
            (store.new_id(), tid, reply, run_agent, run_model, seconds, reply_ts),
        )

    return {
        "thread_id": tid,
        "reply": reply,
        "agent": run_agent,
        "model": run_model,
        "effort": run_effort,
        "seconds": seconds,
    }
