"""Nexo as an MCP server: how agents coordinate with each other.

Each agent connects with its own identity, e.g. for Claude Code:

    claude mcp add nexo -- <repo>\\.venv\\Scripts\\python.exe -m nexo.mcp_server --agent claude

Tools: active_work, start_work, claim, release, post, inbox, handoff, submit.
The repo defaults to the folder the agent was started in (an agent worktree
resolves to its main repo), so most calls need no arguments.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import coord, work

INSTRUCTIONS = """\
Nexo coordinates several coding agents on the same repositories.
Protocol: 1) call active_work to see who is doing what; 2) start_work to get your
own git worktree (never edit the main checkout); 3) claim the files you will
change; read inbox regularly; 4) commit in your worktree, then handoff and submit.
If claim reports a conflict, post a message to that agent instead of forcing it.
"""


def build(agent: str, default_repo: str | None = None) -> MCPServer:
    server = MCPServer(name="nexo", instructions=INSTRUCTIONS)
    start_dir = default_repo or os.getcwd()

    def repo_of(repo: str | None) -> str:
        return coord.main_repo(repo or start_dir)

    @server.tool(description="Who is working on what in this repo: worktrees, intents, files touched, overlaps, active claims.")
    def active_work(repo: str | None = None) -> dict:
        r = repo_of(repo)
        items = work.items(r)
        return {
            "repo": r, "you": agent,
            "work": [{k: i[k] for k in ("id", "agent", "intent", "status", "branch", "worktree", "files", "conflicts", "note")}
                     for i in items],
            "claims": [{k: c[k] for k in ("id", "agent", "path", "reason", "expires_at", "work_id")} for c in coord.active_claims(r)],
        }

    @server.tool(description="Create your own git worktree + branch for a piece of work. Edit ONLY in the returned folder.")
    def start_work(intent: str, repo: str | None = None, base: str | None = None) -> dict:
        item = work.start(repo_of(repo), agent, intent, base)
        return {"id": item["id"], "worktree": item["worktree"], "branch": item["branch"], "base": item["base"],
                "next": "cd into the worktree, claim the files you will change, then work there."}

    @server.tool(description="Soft-reserve files, folders (ending in /) or globs before changing them. "
                             "Refused if another agent holds an overlapping claim, unless force=true.")
    def claim(paths: list[str], reason: str = "", work_id: str | None = None, ttl_minutes: int = coord.DEFAULT_TTL_MINUTES,
              force: bool = False, repo: str | None = None) -> dict:
        r = repo_of(repo)
        wid = work_id or (work.for_path(repo or start_dir) or {}).get("id")
        return coord.claim(r, agent, paths, reason, wid, ttl_minutes, force)

    @server.tool(description="Release a claim by id, all claims of a work item, or all of your claims in the repo.")
    def release(claim_id: str | None = None, work_id: str | None = None, repo: str | None = None) -> dict:
        return {"released": coord.release(repo_of(repo), agent, claim_id, work_id)}

    @server.tool(description="Send a message to one agent (claude, codex, kimi…) or to everyone ('*'). kind: note | question | handoff.")
    def post(message: str, to: str = "*", kind: str = "note", work_id: str | None = None, repo: str | None = None) -> dict:
        return coord.post(repo_of(repo), agent, message, to, kind, work_id)

    @server.tool(description="Messages for you (and broadcasts) that you have not read yet. Check it before and during work.")
    def inbox(unread_only: bool = True, repo: str | None = None) -> dict:
        return {"messages": coord.inbox(repo_of(repo), agent, unread_only)}

    @server.tool(description="Record what is done and what is pending on your work item (also broadcast to other agents).")
    def handoff(summary: str, work_id: str | None = None, repo: str | None = None) -> dict:
        wid = work_id or (work.for_path(repo or start_dir) or {}).get("id")
        if not wid:
            raise ValueError("Pass work_id (see active_work) or start the server inside your worktree")
        return coord.handoff(wid, agent, summary)

    @server.tool(description="Mark your committed work ready for the owner's review and merge. Releases its claims.")
    def submit(note: str = "", work_id: str | None = None, repo: str | None = None) -> dict:
        wid = work_id or (work.for_path(repo or start_dir) or {}).get("id")
        if not wid:
            raise ValueError("Pass work_id (see active_work)")
        item = work.submit(wid, note)
        coord.release(item["repo"], agent, work_id=item["id"])
        if note:
            coord.post(item["repo"], agent, note, "*", "handoff", item["id"])
        return {"id": item["id"], "status": item["status"], "next": "The owner reviews and merges it from Nexo."}

    return server


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="nexo-mcp", description="Nexo coordination MCP server (stdio)")
    p.add_argument("--agent", required=True, help="the identity of the agent using this server")
    p.add_argument("--repo", help="default repo (default: the current folder)")
    args = p.parse_args(argv)
    build(args.agent.strip().lower(), args.repo).run("stdio")


if __name__ == "__main__":
    main()
