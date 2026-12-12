# Nexo

Nexo is a local orchestrator that runs coding agents (Claude Code, Codex, Antigravity, Kimi
and custom CLIs) on real repos. Each task gets its own git worktree and branch, a different
model reviews the diff, and nothing is merged without human approval. The workflow is a
LangGraph graph checkpointed to SQLite, so a task paused for approval survives restarts.

## What Nexo does today

- **Projects → objectives → tasks → workers.** Objectives have measurable criteria; a criterion is
  ticked automatically when its task merges. The Objective page has a board, planning and a live queue.
- **Backlog + parallel queue.** Ready tasks start on their own (priority, dependencies, a per-project
  parallel limit). Every task runs in its own worktree, so overlapping files never block a start;
  overlap only plans merges, and open branches are rebased with git after each merge.
- **Many agents, cross-review.** Workers and reviewers come from local CLIs and subscriptions you
  already pay for; the reviewer is a different model than the worker. **Smart routing** picks the best
  affordable worker/reviewer per task (quality per task kind, quota per pool, cost) and explains why;
  **Start with…** overrides it.
- **Review policy.** Findings carry severities: only P0/P1 send work back; P2/P3 become follow-up
  suggestions you can turn into backlog items. Re-reviews check the previous findings.
- **Recovery without spending tokens.** Needs attention, resume from the failed step, auto-resume after
  a restart, Update from main, conflict handling that tries git first (rerere, union of added lines) and
  allows at most one cheap agent attempt, reviewer fallback when a reviewer hits its quota.
- **Live visibility.** Task trail (advisor, orchestrator, worker, checks, reviewer, owner), running strip
  and tab badges, live usage per agent (both Antigravity pools), live timers, expandable steps.
- **Desktop app and advisor chat.** Native window with a single-instance startup guard, plus a
  right-docked chat with a model picker.
- **Local-first.** SQLite and LangGraph checkpoints in `~/.nexo`, tokens only in Windows Credential
  Manager, no cloud service of its own.

## Roadmap

Progress as of 2026-12-12 (live in the dashboard; version history in [docs/roadmap.md](docs/roadmap.md)).

| Objective | Progress | Remaining |
| --- | --- | --- |
| **O1 · Nothing gets lost or stuck** | 8/9 | One week of measurement: 0 orphaned tasks and 0 conflict loops |
| **O2 · Precise with tokens** | 2/9 | Keep reviews when a rebase leaves the change identical; merge train; session continuation for fix rounds; token guard (budget, no-progress pause, reserve); repo map + automatic context manifest; workers run only affected tests; no MCP/secrets by default; Models & roles cost/value page; measure < 10% of a 5-hour window per task |
| **O3 · See everything live** | 6/8 | Live progress in task detail (activity feed, steering, cost per run); chat 2/3 (selection as context + Nexo tools) and 3/3 (action cards with confirmation) |
| **O4 · Plan like Jira** | 1/5 | Three-pane layout; timeline and "plan this objective"; continue / follow-up with context and send back with comments; GitHub Issues, then Jira |

Next up: O2 first (it makes every later task cheaper), then O3, then O4. Also planned: workers that
survive app restarts, and a stable app copy separate from the development repo ("Update Nexo").

## How Nexo is different

| | Single-agent CLIs (Claude Code, Codex, Antigravity used directly) | Cloud coding agents (e.g. Devin, Codex cloud, IDE background agents) | Local worktree managers (e.g. Conductor, Vibe Kanban, Claude Squad) | **Nexo** |
| --- | --- | --- | --- | --- |
| Owned, local-first | Local, one tool | Vendor cloud | Local | **Yes: your repo, your machine, your code** |
| Mixes providers per task (worker vs reviewer) | No | Typically one vendor | Typically pick one agent per session | **Yes, automatically** |
| Routes by quota and cost across subscriptions | No | No | Typically no | **Yes, per pool, with an explanation** |
| Objectives, backlog, dependency-aware queue | No | Varies | Typically a task list | **Yes** |
| Automatic cross-model review with severity policy | No | Typically self-review | Typically manual | **Yes** |
| Recovery from restarts and conflicts without tokens | No | Managed by vendor | Typically manual | **Yes** |
| Human approval before merge | Manual | Pull requests | Manual | **Always** |

Comparisons describe typical setups as of late 2026 and vary by tool and version.

Design principles: an advisor plans, agents implement, the owner approves. Spend tokens only on
progress. Every task is isolated in its own worktree. Nothing merges without the owner.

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

## Agents working together (worktrees, claims, messages)

Every agent works in its own worktree and branch, never in the main checkout
(`nexo work start --agent <name> "intent"`). The **Workers** board on the Tasks page
shows how many workers there are and the live state of each (editing, idle N min,
ready to merge, or a Nexo task's step), with a summary; clicking one shows its commits,
files with +/- lines, uncommitted changes, claimed files, overlaps and messages.

Agents coordinate through the Nexo MCP server:

```powershell
claude mcp add nexo -- C:\Users\carlo\GitHub\carpuro-orchestrator\.venv\Scripts\python.exe -m nexo.mcp_server --agent claude
codex mcp add nexo -- C:\Users\carlo\GitHub\carpuro-orchestrator\.venv\Scripts\python.exe -m nexo.mcp_server --agent codex
```

Tools: `active_work`, `start_work`, `claim` / `release` (soft, expiring file reservations),
`post` / `inbox` (messages), `handoff`, `submit`. Kimi uses the same through
`nexo work claim|release|handoff` and `nexo msg post|inbox`. Rules: the repo's `AGENTS.md`.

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

Startup checks the backend's health and version before attaching a window to an
existing server. Unresponsive or older instances are skipped without terminating
their tasks. API reads time out after 10 seconds; actions have a 120-second limit
and are never retried automatically. Connections shows loading/error/retry states,
and agent cards do not wait for optional usage data. Codex usage reads only the
latest 1 MB per candidate transcript, rather than loading entire session histories.
Desktop logs are in `~/.nexo/app.log`; an in-app diagnostic viewer, export bundle
and future installer logs are tracked in the roadmap.

### Workspace, editor and terminals (v0.9)

**Agents** provides a searchable catalog with agent icons and Account & health,
Models and Harness panels. The harness panel exposes the actual adapter commands,
prompt transport and permission boundaries without launching a CLI. There are
three integrated agents and eleven additional starting templates. Newly added
templates are not installations or live-verified integrations:
[Aider](https://aider.chat/docs/config/options.html),
[Continue](https://docs.continue.dev/cli/headless-mode),
[Auggie](https://github.com/augmentcode/auggie), and
[Cline](https://github.com/cline/cline/tree/main/apps/cli).
Check their installed CLI versions with Test after setup. The four new icons use
local monogram badges; existing provider artwork keeps its original attribution.
Navigation icons are retained when labels/order/visibility are customized.

Use the searchable navigation dropdown to reach Tasks, Workspace, Context,
Models & usage and Connections, or to create a task, add an agent or open a terminal.
The Workspace shortcut keeps code and terminals one click away.
Choose **Customize navigation…** at the bottom of the dropdown to rename, hide,
or reorder pages and actions. Preferences are saved in `~/.nexo/navigation.json`
and loaded across restarts. Tasks remains visible, and the customization action
always stays reachable. Restore defaults previews the original menu before saving.

**Add agent** opens the Agents catalog directly: an icon list on the left and
Account, Models, Health and Harness details on the right. Select an agent and
choose **Add this agent** to configure it in that same right panel, with no CLI
dropdown or selection modal. **Custom CLI** opens a blank configuration there.
Presets fill command settings automatically; optional commands, model IDs and sign-in
instructions are under **Advanced**. Missing CLIs show a copyable install command.
Saving configuration does not install software. A checkbox controls the small live
connection test after saving. Custom CLIs open their command settings directly;
existing custom agents offer **Edit configuration** from their agent details.

Select a repository in **Workspace**, or choose **Open task worktree** from a task's
details to inspect its isolated branch. The explorer opens UTF-8 text files up to
1 MB in an editor with line numbers, Tab indentation and Ctrl+S. Saves check the
file's SHA-256 version and refuse to overwrite changes made by an agent or an
external editor since the file was loaded. Existing CRLF line endings are preserved.
Git metadata, dependency folders, binary files and paths outside the workspace are
excluded. **Open in VS Code** opens the selected folder and file for full IDE
features such as debugging, syntax intelligence and extensions (`code` on PATH).

The resizable terminal pane hosts up to eight interactive sessions with PowerShell
and the registered agent CLIs. Choose a profile and press **+ Terminal**, or use
Ctrl+backtick. These are real Windows ConPTY sessions with keyboard input, ANSI
rendering and resize support, backed by [pywinpty](https://github.com/andfoy/pywinpty)
and [xterm.js](https://xtermjs.org/). Their current directory is the selected repo
or task worktree; the tab title and status show which one. Switching workspace
targets does not move an existing terminal to another directory.

Interactive CLI sessions are separate from automated worker runs, which remain
in the task logs and approval workflow. Opening a task worktree lets an interactive
terminal inspect or modify that same worktree. Sessions remain attached when
switching pages or reloading while the server is running. Closing a terminal stops
its process tree; stopping Nexo closes its terminals. They do not survive server
restarts. Output replay is capped at 1 MB per session and is kept in memory only.
Every terminal and editor API uses Nexo's existing local Host and token checks.

Install normal project dependencies for Windows terminal support (pywinpty is
included). Browser terminal assets are bundled locally, with no CDN requirement.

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
| antigravity | `agy --mode accept-edits` (+ `--sandbox` and a session allow-rule for commands when allowed) | `agy --mode plan --sandbox` | Long prompts go through a temp file; usage from `agy usage` (Gemini and Claude/GPT pools) |

## Tests

```powershell
.venv\Scripts\python -m pytest
```

Tests use a fake agent, so they spend no tokens. See `docs/roadmap.md` for what
comes next.
