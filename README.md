# Nexo

Nexo is a local orchestrator that runs coding agents (Claude Code, Codex, Kimi) on real
repos. Each task gets its own git worktree and branch, a second agent reviews the
diff, and nothing is merged without human approval. The workflow is a LangGraph
graph checkpointed to SQLite, so a task paused for approval survives restarts.

```mermaid
flowchart LR
    run[nexo run] --> prepare[prepare worktree]
    prepare --> work[worker agent]
    work --> commit[commit]
    commit -->|no changes| empty[finish empty]
    commit --> review[reviewer agent]
    review --> approval{{human approval}}
    approval -->|approve| merge[merge into base]
    approval -->|revise + feedback| work
    approval -->|reject| discard[discard branch]
```

## Install

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

## Usage

```powershell
nexo agents                                   # which agent CLIs are available
nexo run "Add a /health endpoint" --repo C:\path\to\repo --agent claude --reviewer codex
nexo run --file task.md --agent kimi --no-review
nexo ls                                       # all tasks and their status
nexo show <id> --diff                         # diff, logs and latest review
nexo approve <id>                             # merge into the base branch
nexo revise <id> "Also add a test"            # run the worker again with feedback
nexo reject <id>                              # drop the branch and worktree
```

## New task options

The composer (`+ New task` or `N`) supports:

- **Templates** (bug, feature, tests, refactor, docs, investigate) and an optional title
- **Improve with planner**: the planner role reads the repo read-only and rewrites a rough request into Goal / Context / Steps / Acceptance criteria / Out of scope (undoable)
- **Repo and branch pickers**: every repo under `~/GitHub` plus recent ones; local branches read from git
- **Workers as logo cards**: pick 2–4 to run the same task in parallel (compare mode), each with its own model and effort
- **Reviewer** with its own model and effort, or no review
- **Permissions**: edit files only, or edit + run commands (Claude `auto` mode, Codex network access)
- **Check command** (tests, lint, build) run in the worktree; a failure is sent back to the worker automatically
- **Limits**: max rounds and a time limit per run; optional **auto-merge** when the review approves and checks pass

## Advisor (live recommendations)

The composer has an **Advisor** panel that recommends every setting for the task you are
writing, with a one-line reason and **Apply** / **Apply all**:
worker(s), model and effort, reviewer, check command, permissions, rounds, time limit,
auto-merge, planner and title, plus warnings and questions worth adding to the task.

- **Instant hints** (free) update on every change: task type and complexity from the text
  (English and Spanish), the repo's real stack and test/lint/build commands, the scoreboard,
  agent availability and your current choices (e.g. a signed-out agent, a dirty repo,
  secrets or deploy requests in the text).
- **AI** (toggle, on by default) runs ~2.5 s after you stop typing, only when the text or
  repo changed: the advisor role (default Claude Haiku, ~7–20 s) refines the hints for the
  exact wording. It gets the repo facts in the prompt and runs in an empty folder, and every
  value it returns is validated against real agents, models and efforts.


Four roles, each with a default agent/model (`~/.nexo/roles.json`, editable on the Models page):
**advisor** (recommends settings while you type), **planner** (writes instructions), **worker** (writes code), **reviewer** (checks the diff).

The Models page ranks candidates per role from real outcomes, with the formula shown:

- worker: 60% success + 25% first-try + 15% speed
- reviewer: how often its verdict matched the final outcome and the checks
- planner: success rate of the tasks it planned

Login failures and unpicked compare runs are not scored. A candidate needs 3+ results to be marked BEST.

**Benchmark**: small coding tasks judged by hidden tests the worker never sees (one round, no reviewer,
throwaway repo). Pick candidates (agent × model) and tasks on the Models page; results feed the scoreboard.

## Context (what agents know)

The **Context** tab shows a knowledge graph of your projects, memory notes, global rules,
decisions, tasks and agents, plus the industry layer model Nexo follows:

1. **Global rules**: `~/.claude/CLAUDE.md`, `~/AGENTS.md`, global facts
2. **Project brief**: the repo's `AGENTS.md` → `CLAUDE.md` → `README.md`
3. **Decisions & facts**: temporal (replacing one keeps history, like Zep/Graphiti)
4. **Related memory**: your Claude memory notes that mention the project, linked by `[[links]]`
5. **Recent outcomes**: every finished task writes a one-line outcome (structured note-taking)
6. **Budgeted prompt**: the pack is trimmed to a token budget, lowest layers first

Clicking a project shows the exact pack workers and the planner receive. Turn it off per task
with "Include project context" in New task. Files are read in place, never copied.

## Connections (what agents can use)

The **Connections** tab registers MCP servers and API tokens once, scoped to all projects or
to specific repos. New task → **Tools & access** picks what the worker gets (reviewers get nothing).

- Tokens are stored only in **Windows Credential Manager**; Nexo keeps names, never values.
- A run gets tokens as environment variables; values are replaced with `••••` in all logs.
- Claude gets MCP servers through a temporary `--mcp-config` file (deleted after the run);
  Codex through `-c mcp_servers.*` overrides (HTTP tokens via `bearer_token_env_var`).
  Kimi's CLI has no MCP option, so it gets tokens only.
- **Import** servers already configured in Claude Desktop, Claude Code or Codex; inline
  tokens move into Credential Manager during import.

## Desktop app

```powershell
nexo app                                  # native window (WebView2), stops the server when closed
.\scripts\Install-Shortcut.ps1            # Desktop + Start menu shortcut (-NoStartMenu for Desktop only)
```

Double-click **Nexo** on the Desktop. The app runs without a console window
(logs in `~/.nexo/app.log`), reuses a dashboard already running on the port, and asks
before closing if agent tasks are still running (closing stops them). Without WebView2
it falls back to an Edge app window, then the default browser.

## Dashboard

Select the repository explicitly when opening a new task. Nexo's source lives in
`C:\Users\carlo\GitHub\carpuro-orchestrator`; `agent-orchestration` is the older AO
trial and does not contain Nexo. A task title does not change its target repository.
Tasks that finish without changes show the worker's output tail in their note.

Agent cards show subscription usage windows, with reset times in their details.
Models & roles includes personal reserve and conserve thresholds and a switch for
automatic fallback after a usage limit. These use local CLI caches, which may lag
behind the provider; expired windows await fresh data. Reserve thresholds guide
advisor recommendations and fallback selection, rather than blocking manual tasks.
Fallback requires an installed, signed-in agent outside its reserve and preserves
the current worktree, clearing model and effort options that cannot be reused.

```powershell
nexo ui            # opens http://127.0.0.1:8765/
```

Start tasks, watch worker and reviewer logs stream live, read the colored diff
and the review verdict, and approve, revise (with feedback) or reject from the
browser. Tasks started from the dashboard run in the background, several at
once. The final diff is kept after a merge or reject.

The server listens on 127.0.0.1 only, rejects non-local Host headers, and every
API call needs a random per-process token embedded in the page, so other
websites cannot start agents. Tasks running when the server stops are left in
their current status.

The base branch defaults to the repo's current branch. `approve` refuses to merge
if the base repo is on another branch or has uncommitted tracked changes.

State lives in `~/.nexo` (override with `NEXO_HOME`): `nexo.db` (task registry),
`checkpoints.db` (LangGraph state), `worktrees/` and `logs/<task>/`.

## Agents

Availability has three levels, shown with each agent's logo in the dashboard:

1. **Installed**: on PATH, with version
2. **Signed in**: the CLI's own status command, no tokens (`claude auth status`, `codex login status`; Kimi has none)
3. **Verified**: a tiny live prompt (`nexo agents --test kimi`, or Test in the dashboard); the only check that catches an expired login

A task log with a login error also marks that agent signed out, and the dashboard
will not start a task on a signed-out agent.

| Agent | Worker | Reviewer | Notes |
| --- | --- | --- | --- |
| claude | `claude -p --permission-mode acceptEdits` | `--permission-mode plan` | File edits only; shell commands are denied |
| codex | `codex exec --sandbox workspace-write` | `--sandbox read-only` | Prompt via stdin (`.cmd` shim on Windows) |
| kimi | `kimi -p` | `kimi -p` | Prompt mode accepts no permission flags; review is read-only by instruction only |

## Tests

```powershell
.venv\Scripts\python -m pytest
```

Tests use a fake agent, so they spend no tokens. See `docs/roadmap.md` for what
comes next.
