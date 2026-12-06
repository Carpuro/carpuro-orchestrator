# Roadmap

## v0.1 (done)
- LangGraph workflow: worktree -> worker -> commit -> review -> approval -> merge/revise/reject
- Adapters for Claude Code, Codex and Kimi; SQLite task registry and checkpoints
- CLI: run, ls, show, approve, revise, reject, agents
- Smoke-tested on Windows: Claude and Codex as worker and reviewer, two tasks in parallel

## v0.2 (done)
- Web dashboard (`nexo ui`): task list, live streaming logs, diff and review views,
  approve/revise/reject, new-task form; background and parallel execution
- Local-only server with per-process token and Host check
- Final diff archived after merge/reject

## v0.3 (done)
- Agent logos (LobeHub, MIT) and three-level availability: installed, signed in, live-verified
- Login errors in task logs mark the agent signed out; dashboard blocks signed-out agents

## v0.4 (done)
- Composer: templates, title, repo/branch pickers, multi-worker compare mode, per-agent model/effort,
  reviewer model, permissions, check command with auto-fix rounds, limits, auto-merge
- Roles (planner/worker/reviewer) with defaults; planner rewrites requests into precise instructions
- Model scoreboard per role from real outcomes; hidden-test benchmark
- Fixes: Windows double-bind on the dashboard port, Python caches never committed, check runs without bytecode

## v0.5 (done)
- Advisor role and live Advisor panel: instant rule-based hints on every change plus AI
  refinement after typing pauses (validated), with Apply / Apply all, warnings and questions
- Repo facts (stack, test/lint/build commands, branch, dirty state) for grounded advice

## v0.6 (done)
- Desktop app (`nexo app`): native WebView2 window with its own icon and taskbar group,
  reuses a running dashboard, confirms before closing with running tasks
- Desktop shortcut script (`scripts/Install-Shortcut.ps1`) and generated app icon

## v0.7 (done)
- Renamed to **Nexo** (package `nexo`, command `nexo`; `orch` kept as an alias; state moves from ~/.orch to ~/.nexo)
- Desktop app: every background process starts hidden (no terminal pop-ups); picks the next free port if the
  usual one is held by something that is not a working Nexo

## v0.8 (done)
- Context engine and tab: knowledge graph, industry layer model, temporal facts, per-project
  budgeted context packs injected into worker and planner prompts, automatic outcome notes
- Connections: MCP servers and API tokens (Windows Credential Manager), scoping, per-agent
  resolution, redaction, import from Claude Desktop / Claude Code / Codex
- Tests fully isolated from the real home folder

## Next
0. **Startup diagnostics and support bundle** (requested by Carlos): in-app log viewer
   with startup phases, UI errors, backend version/health, slow requests and retries;
   rotated logs and a user-triggered diagnostic export with secrets redacted.
   When a Windows installer is introduced, include installation/update/repair logs,
   dependency checks and a clear path to retrieve them after a failed installation.
   Existing desktop log: `~/.nexo/app.log`. Full diagnostic UI/installer logging is pending.
1. **Recover orphaned tasks**: mark tasks left running by a stopped server; `nexo run --detach` and batch files
2. **Routing rules**: pick roles per task type automatically from the scoreboard
3. **Per-worktree ports and env**: avoid dev-server and database collisions between tasks
4. **Handoff notes**: worker writes a structured summary consumed by reviewer and next agent
5. **Per-agent status files**: replace concurrent edits to AGENT_STATUS.md
6. **Cost tracking**: tokens and time per task and agent, budget caps
7. **LLM planner**: split a large request into sub-tasks before dispatch
8. **GitHub integration**: issues labeled `agent` become tasks; open PRs instead of local merges
9. **Scheduled jobs** and phone notifications for pending approvals
10. **Remote workers** on the homelab over SSH
11. **Knowledge graph** of projects, tasks, agents and decisions
12. **Harness evolution**: capability-aware adapters with version checks, explicit
    per-provider permission policies, bootstrap commands and compatibility smoke
    tests; session resume/attach support where the provider exposes it. Current
    Agents → Harness shows command templates and limitations; unverified presets
    must be tested after installation. Nexo's adapter is distinct from the LLM/model.

## Known limitations
- Kimi prompt mode has no sandbox or permission flags
- Claude worker cannot run shell commands (tests) under `acceptEdits`
- `nexo run` blocks until the task reaches approval
