# Roadmap

## v0.1 (done)
- LangGraph workflow: worktree -> worker -> commit -> review -> approval -> merge/revise/reject
- Adapters for Claude Code, Codex and Kimi; SQLite task registry and checkpoints
- CLI: run, ls, show, approve, revise, reject, agents
- Smoke-tested on Windows: Claude and Codex as worker and reviewer, two tasks in parallel

## v0.2 (done)
- Web dashboard (`orch ui`): task list, live streaming logs, diff and review views,
  approve/revise/reject, new-task form; background and parallel execution
- Local-only server with per-process token and Host check
- Final diff archived after merge/reject

## v0.3 (done)
- Agent logos (LobeHub, MIT) and three-level availability: installed, signed in, live-verified
- Login errors in task logs mark the agent signed out; dashboard blocks signed-out agents

## Next
1. **Recover orphaned tasks**: mark tasks left running by a stopped server; `orch run --detach` and batch files
2. **Routing rules**: config file mapping task types to worker/reviewer (docs -> kimi, review -> codex)
3. **Per-worktree ports and env**: avoid dev-server and database collisions between tasks
4. **Handoff notes**: worker writes a structured summary consumed by reviewer and next agent
5. **Per-agent status files**: replace concurrent edits to AGENT_STATUS.md
6. **Dashboard**: local web UI with live tasks, diffs, reviews and approve buttons
7. **Cost tracking**: tokens and time per task and agent, budget caps
8. **LLM planner**: split a large request into sub-tasks before dispatch
9. **GitHub integration**: issues labeled `agent` become tasks; open PRs instead of local merges
10. **Scheduled jobs** and phone notifications for pending approvals
11. **Remote workers** on the homelab over SSH
12. **Knowledge graph** of projects, tasks, agents and decisions

## Known limitations
- Kimi prompt mode has no sandbox or permission flags
- Claude worker cannot run shell commands (tests) under `acceptEdits`
- `orch run` blocks until the task reaches approval
