# Layout rules

Status: first source-based baseline; visual owner review pending. Source: `c30a887`.

## Stable application regions

| Region | Responsibility | Extension point |
| --- | --- | --- |
| Header navigation | Tasks, Agents, Workspace, Context, Models & usage, Connections, Settings | Existing navigation customization |
| Agent row | Agent identity, health and per-window usage | Existing agent card and its detail view |
| Live strip | Current running activity and urgent decisions | Compact task links; hide when idle |
| Left Tasks column | Current / History, urgency, project queue, objectives and tasks | Add rows within the existing hierarchy |
| Right detail | Selected objective, task or agent work | Existing headers, detail tabs and inline panels |
| Optional Advisor | Chat scoped to the current work | Existing collapsible side panel |

The task hierarchy is **Project > Objective > Task**, with Unplanned as a sibling bucket
inside its project. Running and Needs you are urgency views over those same tasks.
They do not replace project/objective navigation. Do not hide all objectives because
no tasks are running. Preserve collapse preferences; failures get an inline error and Retry.

## Task detail contract

- Preserve breadcrumb and objective link, title and task ID, six-step progress,
  worker/reviewer, relevant errors and decision controls above the tabs.
- Preserve the current steps: **Work, Commit, Checks, Review, Approval, Merged**.
- Preserve the tab order: **Spec, Trail, Diff, Review, Checks, Logs**. Counts and
  empty states may vary, but the locations and meanings remain stable.
- Spec holds task requirements; Trail holds chronological events; Diff holds file changes;
  Review holds review output; Checks holds validation results; Logs holds process output.
- Put new task information in its matching existing tab or expandable technical details.
  Introduce a new tab only with an explicit design decision. Do not shift tabs on polling.
- Polling preserves selection, drafts, expansion and scroll position. Selecting a task
  retains the surrounding project/objective navigation.

## Objective detail contract

- Show objective identity, description, acceptance criteria and progress.
- Keep the existing Backlog / Ready / In progress / In review / Done board structure,
  plus the collapsible Discarded section.
- A task selected within an objective opens in the objective's resizable task detail pane beside the board.
  Keep objective context and the task's standard detail tabs available.
- Keep unstarted drafts distinct from saved backlog tasks and running tasks.

## Existing visual language

Use `src/nexo/ui/css/tokens.css` and bundled Radix colors. Agent branding is separate
from task status and objective colors. Keep O1 Indigo, O2 Violet, O3 Green and O4 Amber.
Use the application's 4/8/12/16/24 px spacing, 6/10/14 px radii, Segoe UI and Cascadia Code.
Avoid introducing a second component framework, token set or competing tab style.

The `.pen` variable names map to the CSS semantic tokens in `tokens.json`. Both themes
must retain readable labels, status text and selected tabs. Color alone is insufficient.

## Responsive and state review

Preserve current app behavior while documenting narrower layouts. Test the actual
breakpoints before changing them; the narrower artboard is a desktop review case, not a
new mobile specification. Check long task titles, many objectives, zero running tasks,
queue OFF, load failure, blocked tasks, review, merge failure and empty tab content.

## What requires a design revision

Moving a major region, hiding objectives, changing task tab order, altering objective/task
selection behavior, or adding a new global navigation structure requires a design revision.
Bug fixes and features inside an established region preserve the baseline.

The UI portion of every task handoff should name its screen and say whether it follows
this baseline or includes an owner-requested change. Update screenshots and design notes
when intentional UI behavior changes; never mark a proposed layout as approved implicitly.
