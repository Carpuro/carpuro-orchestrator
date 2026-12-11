# Working on Nexo (rules for every agent)

Several agents (Claude Code, Codex, Kimi, Nexo's own workers) change this repo.
Follow this protocol so nobody overwrites anyone.

## 1. Never edit the main checkout

`C:\Users\carlo\GitHub\carpuro-orchestrator` is for merging only. Start your own worktree:

```powershell
nexo work start --agent <claude|codex|kimi> "what you are about to do"
```

It prints a folder (under `~\.nexo\worktrees`) and a branch `nexo/<agent>/...`.
Work **only** in that folder. Nexo tasks already get their own worktree automatically.

## 2. Look before you edit

```powershell
nexo work ls        # who is working on what, files touched, ⚠ overlaps
nexo work status    # your item (run inside your worktree)
```

If `⚠ overlap` shows files you need, coordinate: finish one change first, then rebase
the other (`git rebase main` in your worktree).

## 3. Claim files, read your inbox

Agents with MCP (Claude Code, Codex) get these as tools from the Nexo MCP server:
`active_work`, `start_work`, `claim`, `release`, `post`, `inbox`, `handoff`, `submit`.
Without MCP (Kimi), use the CLI:

```powershell
nexo work claim src/nexo/ui/interface.js --reason "copy button"   # refused if another agent holds it
nexo msg inbox --agent kimi
nexo msg post --agent kimi --to claude "Need interface.js for 10 min?"
nexo work handoff "Button done; tests pending"
```

If a claim is refused, message the other agent instead of forcing it.

## 4. Check, commit, submit

Run the checks from your worktree. The worktree has no venv of its own, so use the main one
and point Python at the worktree's `src`:

```powershell
set PYTHONPATH=src&& C:\Users\carlo\GitHub\carpuro-orchestrator\.venv\Scripts\python.exe -m pytest -q
```

Commit on your branch (no `Co-Authored-By` lines), then hand off:

```powershell
nexo work submit --note "what changed · what is pending"
```

Carlos reviews and merges it from Nexo (**Tasks → Active work**). Do not merge or push `main` yourself
unless he asks.

## Code rules

- Before UI work, read `design/README.md` and `design/layout-rules.md`; the editable baseline is `design/nexo.pen`.
- Preserve the established project/objective hierarchy and task tab order. Place new features in their existing region.
- For structural layout changes, update a clearly named proposal in the design first and review it with Carlos. An explicit request to implement an agreed design supplies authorization; routine features within existing regions do not need extra approval.
- Record the matching design screen in UI handoffs and keep review previews current after intentional layout changes.

- English for code, comments, commits and docs.
- Tests use the fake agent and never touch the real home folder (`conftest.py` patches it);
  do not spend tokens in tests.
- The dashboard is plain HTML/JS (`src/nexo/ui`): keep `tests/test_ui_script.py` passing.
- Every subprocess uses `nexo.proc.HIDDEN` (no console pop-ups in the desktop app).
- Never write token values to files or logs; tokens live in Windows Credential Manager.
- Read a file before overwriting it; other agents may have changed it since you last looked.
