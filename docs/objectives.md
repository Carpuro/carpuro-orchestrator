# Objective: plan and track work in Nexo

**Why.** Nexo runs single tasks well but knows nothing above them (what we are trying to
achieve) or between them (what comes next). Work feels incomplete: a merged task has no
follow-up, and there is no view of progress towards a goal.

**Success criteria** (all must hold):
1. Carlos can create an objective with measurable success criteria, a target date and repos.
2. "Plan this objective" proposes tasks with acceptance criteria; he edits and accepts them.
3. A board shows every task and agent work item in Backlog → Ready → In progress → In review → Done.
4. Any task or work item can be continued (same branch, before merge) or followed up (new linked task, after merge or reject) with its context carried over.
5. Each objective shows progress (tasks done / total, criteria met) and the trail of its tasks.
6. Workers receive their objective and success criteria in the context pack.

How it is usually managed: Linear/Jira (objective → epic → issue, board columns, acceptance
criteria) and agent tools such as Devin, Factory and Vibe Kanban (spec → plan → sessions,
follow-ups that continue with context). Nexo combines both, with review and approval.

---

## Rules for every task below

- Follow `AGENTS.md`: your own worktree (`nexo work start --agent codex ...`), claim files, submit.
- Check command (worktrees have no venv; `PYTHONPATH=src` makes tests load the worktree's code):
  `set PYTHONPATH=src&& C:\Users\carlo\GitHub\carpuro-orchestrator\.venv\Scripts\python.exe -m pytest -q`
- New tables go through `store.connect()` with `CREATE TABLE IF NOT EXISTS` (see `work.py`, `coord.py`).
- Tests use the fake agent and the patched home (`tests/conftest.py`); no tokens, no real files.
- UI is plain JS in `src/nexo/ui`; keep `tests/test_ui_script.py` green; every subprocess uses `HIDDEN`.
- One task = one submission. Do not start the next task until the previous one is merged.

---

## Task 0: finish Phase 3 (review trail)

Already started on branch `nexo/claude/phase-3-review-trail-automatic-checks-an-4e31`
(work `4e319571`, handoff in its note and in the Codex inbox). Rebase onto `main` first.
**Done when:** every task shows a trail (advisor, planner, worker rounds, checks, reviewer,
owner decisions), and submitting agent work runs checks + reviewer automatically.

## Task 1: objectives (data + page)

- `src/nexo/objectives.py`, table `objectives`: id, title, why, criteria (JSON list of
  `{text, met}`), repos (JSON), target_date, status (`active | done | dropped`), timestamps.
- Link table or column: `tasks.objective_id` and `work.objective_id` (nullable; migrate like
  `store.EXTRA_COLUMNS`).
- API: `GET/POST /api/objectives`, `GET/POST /api/objectives/<id>` (edit, mark criteria met,
  change status).
- UI: new **Objectives** tab (add to `navigation.py` defaults): list with progress bars;
  detail with why, criteria checkboxes, linked tasks/work and their states.
- New task form: optional **Objective** select; worker panel and task detail show the objective.

**Acceptance:** create, edit and close an objective; link a task; progress = done linked items /
all linked items; tests for the store and the endpoints.

## Task 2: planner decomposition ("Plan this objective")

- `objectives.plan(objective_id)` runs the **planner role** (`roles.load()["planner"]`) read-only
  in the first repo, with the objective, criteria and the repo's context pack; asks for JSON:
  `[{title, task, acceptance: [..], depends_on: [index]}]` (3–8 items). Validate like
  `advisor._validate` (drop malformed items).
- UI: "Plan this objective" → editable list (rename, edit text, delete, reorder) → **Accept**
  creates backlog items (not started).

**Acceptance:** with the fake agent as planner, a canned JSON reply becomes backlog items;
malformed replies are rejected with a clear message.

## Task 3: backlog board

- Backlog items are tasks in status `backlog` (not executed). Columns: Backlog, Ready,
  In progress (working/checking/reviewing, agent work `active`), In review (awaiting_approval,
  agent work `submitted`), Done (merged; rejected collapsed).
- Moving a card to **Ready** queues it; a single runner starts Ready items one at a time per
  repo (respecting dependencies), using the roles' defaults.
- Board filter by objective and repo; cards show agent logo, state, readiness, objective.

**Acceptance:** moving cards changes state; dependencies block starting; tests for queue order.

## Task 4: continue and follow-up

- **Continue** (before merge): on a task awaiting approval this is Revise with extra
  instructions; on agent work it posts the instructions to the agent's inbox and reopens it.
- **Follow-up** (after merge/reject): new task linked to the same objective with
  `parent_id`; its prompt starts with a compact handoff: what was done (diff summary or
  AI summary), reviewer comments, checks result, and the owner's new instructions.
- **What's next?**: planner proposes the next task for the objective from its criteria and
  the trail of done tasks.

**Acceptance:** follow-up prompt contains the parent's summary and review; linked in the trail.

## Task 5: objective in the context pack

- `context.pack()` adds an `objective` layer (high priority, after global rules): title, why,
  unmet criteria, and the titles of done tasks. Only for tasks linked to an objective.

**Acceptance:** a linked task's `context.md` contains the objective; unlinked tasks unchanged.

---

## How to run this through Nexo

1. Create the objective above (by hand until Task 1 lands).
2. For each task: **+ New task** → repo `carpuro-orchestrator`, worker Codex, reviewer per roles,
   check command above, permission "Edit + run commands", paste the task section as the text.
   Or start Codex interactively and tell it: "Do Task N of docs/objectives.md following AGENTS.md".
3. Review in **Tasks → Workers** (merge readiness, files, summary), merge, restart Nexo when the
   update banner appears, then start the next task.
