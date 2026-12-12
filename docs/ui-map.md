# Nexo UI File Map

The dashboard (`src/nexo/ui/`) is plain HTML, CSS, and classic `<script>` JS (no bundler, no ES modules). Files are split by area so parallel UI tasks do not collide on `index.html`.

All files under `src/nexo/ui/css/` and `src/nexo/ui/js/` are served by `src/nexo/server.py` (`UI_STATIC_PATH`) at `/css/<name>.css` and `/js/<name>.js` and snapshotted on server startup.

## Document Skeleton

| File | Owns |
| --- | --- |
| `src/nexo/ui/index.html` | Document `<head>`, stylesheet/script load order, page layout markup, dialogs (`#composer`, `#agentDlg`, `#addAgentDlg`, `#navSettingsDlg`), and inline `const TOKEN = "__NEXO_TOKEN__";` placeholder replaced by `server.py`. |

## Stylesheets (`<head>` load order)

| Order | File | Owns |
| --- | --- | --- |
| 1 | `src/nexo/ui/vendor/radix-colors.css` | Shipped Radix sRGB/P3 light & dark color scales. |
| 2 | `src/nexo/ui/vendor/xterm.css` | xterm.js terminal styles. |
| 3 | `src/nexo/ui/css/tokens.css` | Semantic CSS variables (`:root`, `:root[data-theme="dark"]`, `prefers-color-scheme: dark`), spacing/radius/shadow/font tokens, compatibility aliases. |
| 4 | `src/nexo/ui/css/base.css` | Reset, typography, scrollbars, `.logo`, `.dot`, `.a-*`, `.btn`, `.pill`, `.s-*`, `@keyframes pulse`, form controls (`label`, `input`, `select`, `textarea`, `.row2`, `.row3`, `.seg`, `.toggle`), `.toast`, `kbd`, `.app-shell`, `.app-main`. |
| 5 | `src/nexo/ui/css/header-agents.css` | Top bar `header`, horizontal nav tabs (`.app-menu`, `.menu-panel`, `#menuLinks`, `.nav-icon`), Agents library page (`#agentsView`, `.agent-library*`, `.library-*`), header agent cards (`.agents`, `.agent*`, `.agent-clone`, `.agent-watermark`, `.usage*`). |
| 6 | `src/nexo/ui/css/workspace.css` | Code workspace view (`.workbench`, `.ws-toolbar`, `.ws-grid`, `.ws-explorer`, `.ws-editor`, `#wsCode`, `#wsDiff`, `.ws-split`, `.ws-terminal*`). |
| 7 | `src/nexo/ui/css/tasks-list.css` | Active work board (`#workBoard`, `.work-row`, `.ns-*`, `.readiness*`, `.merge-result*`, `.update-banner`, `.work-summary-box`), tasks split layout (`main`, `.list*`, `.level-*`, `.project-*`, `.objective-row*`, `.task*`). |
| 8 | `src/nexo/ui/css/task-detail.css` | Task detail pane (`.detail`, `.task-header`, `.task-breadcrumb`, `.task-people`, `.task-steps`, `.step*`, `.task-alert`, `.task-metrics`, `.task-details`, `.tasktext*`, `.meta`, `.chips`, `.note`, `.group`, `.decide*`, `.tabs`, `pre.code`, `.l-*`, `.task-trail`, `.trail-*`). |
| 9 | `src/nexo/ui/css/objectives-board.css` | Objectives split layout (`.detail.objective-layout*`, `.objective-main`, `.objective-detail`, `.objective-resize`), Kanban board (`.objective-board`, `.objective-column`, `.objective-card*`, `@container` breakpoints, `.objective-criterion`, `.objective-draft*`). |
| 10 | `src/nexo/ui/css/dialogs.css` | Base `dialog`, `#navSettingsDlg`, `#addAgentDlg` (`.setup-*`, `.agent-preview`, `.agent-advanced`), `#agentDlg` (`.ag-*`, `.facts`, `.hint`), `#composer` (`.c-*`, `.templates`, `.acard*`, `.wopts`, `.advisor`, `.adv-*`). |
| 11 | `src/nexo/ui/css/views.css` | Models/roles/benchmarks view (`.models`, `.roles`, `.role`, `table.rank`, `.bench`), Context graph view (`.ctx*`, `.flow`, `#ctxCanvas`, `.layer-item`, `.fact`), Connections view (`.conn-grid`, `.card`, `.item`, `.formgrid`, `.access-list`). |
| 12 | `src/nexo/ui/css/chat.css` | Chat side panel (`#chatToggle.on`, `.chat-panel`, `.chat-head`, `.chat-messages`, `.chat-msg`, `.chat-bubble`, `.chat-composer`, `#chatModel`, `#chatEffort`). |
| 13 | `src/nexo/ui/design-system.css` | Design-system surface roles, state tints (`[data-state]`), objective accent overrides, pill icons. Must remain last. |

## Scripts (load order)

| Order | File | Owns (key globals & functions) |
| --- | --- | --- |
| `<head>` | `src/nexo/ui/theme.js` | Theme preference (`window.nexoTheme`), `localStorage` sync, `data-theme` attribute before first paint. |
| 1 | `src/nexo/ui/vendor/xterm.js` | xterm.js terminal emulator. |
| 2 | `src/nexo/ui/workspace.js` | Code workspace explorer, file editor, diff viewer, integrated terminals (`initWorkspace`, `loadWorkspace`, `wsLoadTree`, `wsOpenFile`, `wsOpenDiff`, `newWorkspaceTerminal`). |
| 3 | `src/nexo/ui/interface.js` | Navigation customization, Agent library & setup (`openAddAgent`, `selectAgentPreset`, `beginAgentSetup`), Projects & Objectives board (`renderLevels`, `renderObjectivePage`, `objectivePalette`, `sortedObjectives`, `objectiveProgress`, `startObjectivePlan`, `editProject`), Active work & readiness (`renderWorkPanel`, `readinessCard`, `workerControls`, `checkForUpdate`). |
| 4 | `src/nexo/ui/chat.js` | Side-panel chat with advisor/agents (`initChat`, `chatSendMessage`, `chatSelectThread`, `chatDeleteCurrent`). |
| 5 | inline in `index.html` | `const TOKEN = "__NEXO_TOKEN__";` |
| 6 | `src/nexo/ui/js/core.js` | Shared constants (`AGENTS`, `LOGOS`, `NAMES`, `STATE_TEXT`, `RUNNING`, `FINAL`, `TEMPLATES`), global state (`agentInfo`, `models`, `rolesCfg`, `board`, `usageData`, `tasks`, `selected`, `detail`, `tab`, `view`, `drafts`, `composer`), DOM & HTTP helpers (`$`, `el`, `api`, `post`, `toast`), formatting helpers (`agentState`, `usable`, `modelLabel`, `logo`, `statusClass`, `label`, `firstLine`, `ago`, `dur`, `pct`, `recommended`). |
| 7 | `src/nexo/ui/js/agents.js` | Header agent cards, drag-and-drop ordering (`orderAgents`, `loadAgentOrder`, `saveAgentOrder`, `flipCards`, `startAgentPointer`, `renderAgents`), usage bars (`usageShort`, `fmtTime`, `windowLabel`, `usageBars`, `loadUsage`, `resetCountdown`, `agentActivity`), agent dialog (`openAgentDialog`, `agOverview`, `agActivity`, `agModels`, `agSettings`, `renderAgentDialog`), catalog & status loading (`loadCatalog`, `loadAgents`). |
| 8 | `src/nexo/ui/js/start.js` | Split Start / Start with… button and picker menu (`candidateUsage`, `startCandidates`, `suggestStart`, `pickDefaultReviewer`, `startTaskNow`, `openStartMenu`, `startSplitButton`). |
| 9 | `src/nexo/ui/js/tasks.js` | Task list & selection (`agentPair`, `renderList`, `select`), polling (`refresh`, `pollBoard`), new task composer (`askDecision`, `modelSelect`, `effortSelect`, `agentCard`, `autoCard`, `renderWorkerCards`, `renderReviewerCards`, `updateSummary`, `loadAccess`, `loadContextInfo`, `loadBranches`, `repoValue`, `openComposer`, `initComposer`), live composer advisor (`adviceSnapshot`, `scheduleAdvice`, `runLocalAdvice`, `runAiAdvice`, `thinkHarder`, `applyItem`, `renderAdvice`). |
| 10 | `src/nexo/ui/js/detail.js` | Task detail rendering (`diffView`, `textView`, `trailView`, `stepState`, `taskDetailHeader`, `renderDetail`), recovery & approval panels (`mergeRecoveryBox`, `attentionNote`, `taskRecoveryBox`, `decisionBox`), detail loader (`loadDetail`). |
| 11 | `src/nexo/ui/js/models.js` | Models & roles view (`ROLE_INFO`, `AUTO_ROLES`, `loadBoard`, `loadRoutePreview`, `roleModeBox`, `renderModels`, `usagePolicyBox`, `saveRole`, `editRole`, `benchBox`, `updateBenchProgress`). |
| 12 | `src/nexo/ui/js/context.js` | Context graph view (`NODE_STYLE`, `LAYER_COLORS`, `FLOW`, `ctx`, `renderFlow`, `renderFilters`, `loadContext`, `step`, `draw`, `initContextCanvas`, `renderSide`, `renderProjectSide`). |
| 13 | `src/nexo/ui/js/settings.js` | Connections, MCP servers & secrets view (`loadConnections`, `scopeText`, `scopeSelect`, `mcpCard`, `mcpForm`, `fillMcpForm`, `tokenCard`, `tokenForm`, `fillTokenForm`, `discoverCard`). |
| 14 | `src/nexo/ui/js/app.js` | View switching (`setView`), nav/menu/keyboard bindings, hash routing (`LINKABLE_VIEWS`, `openFromHash`), app startup (`initComposer`, `initWorkspace`, `initInterface`, `initChat`, `initContextCanvas`, `loadCatalog`, `refresh`, polling interval). |
