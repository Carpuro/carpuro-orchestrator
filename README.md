# carpuro-orchestrator

A local orchestrator that runs coding agents (Claude Code, Codex, Kimi) on real
repos. Each task gets its own git worktree and branch, a second agent reviews the
diff, and nothing is merged without human approval. The workflow is a LangGraph
graph checkpointed to SQLite, so a task paused for approval survives restarts.

```mermaid
flowchart LR
    run[orch run] --> prepare[prepare worktree]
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
orch agents                                   # which agent CLIs are available
orch run "Add a /health endpoint" --repo C:\path\to\repo --agent claude --reviewer codex
orch run --file task.md --agent kimi --no-review
orch ls                                       # all tasks and their status
orch show <id> --diff                         # diff, logs and latest review
orch approve <id>                             # merge into the base branch
orch revise <id> "Also add a test"            # run the worker again with feedback
orch reject <id>                              # drop the branch and worktree
```

## Dashboard

```powershell
orch ui            # opens http://127.0.0.1:8765/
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

State lives in `~/.orch` (override with `ORCH_HOME`): `orch.db` (task registry),
`checkpoints.db` (LangGraph state), `worktrees/` and `logs/<task>/`.

## Agents

Availability has three levels, shown with each agent's logo in the dashboard:

1. **Installed**: on PATH, with version
2. **Signed in**: the CLI's own status command, no tokens (`claude auth status`, `codex login status`; Kimi has none)
3. **Verified**: a tiny live prompt (`orch agents --test kimi`, or Test in the dashboard); the only check that catches an expired login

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
