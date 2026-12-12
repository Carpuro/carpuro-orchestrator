let activityState = null;
const activityIcons = {read:"\u{1F50D}", edit:"\u270E", command:"\u2328", test:"\u2713", message:"\u2022", error:"\u26A0"};
function paintActivity(state) {
  const feed = state.feed;
  const top = feed.scrollTop;
  feed.replaceChildren();
  if (!state.events.length) feed.append(el("p", "muted", "Waiting for worker activity…"));
  for (const event of state.events) {
    const row = el(event.kind === "message" ? "details" : "div", "activity-event activity-" + event.kind);
    const heading = event.kind === "message" ? el("summary") : row;
    const time = el("time", "muted", new Date(event.t).toLocaleTimeString()); time.dateTime = event.t;
    heading.append(el("span", "activity-icon", activityIcons[event.kind] || "•"), time,
      el("span", "activity-text", event.kind === "message" ? event.text.split("\n")[0].slice(0, 140) : event.text));
    if (event.kind === "message") {
      row.open = !!event.expanded;
      row.ontoggle = () => { event.expanded = row.open; };
      row.append(heading, el("pre", "activity-body", event.text));
    }
    feed.append(row);
  }
  feed.scrollTop = state.follow ? feed.scrollHeight : top;
  state.files.replaceChildren(el("b", null, "Live file changes"));
  if (!state.changes.length) state.files.append(el("span", "muted", "Working tree clean"));
  for (const file of state.changes) state.files.append(el("div", "mono", `${file.status} ${file.path}`));
  state.note.textContent = state.error || (state.more ? "Loading earlier activity…" : "");
}

async function pollActivity() {
  const state = activityState;
  if (!state || state.busy || selected !== state.id || tab !== "activity" || view !== "tasks" || document.hidden) return;
  if (state.finished && !detail?.running && !state.more) return;
  state.busy = true;
  try {
    const data = await api(`/api/tasks/${state.id}/activity?after=${state.offset}${state.source ? "&source=" + encodeURIComponent(state.source) : ""}`);
    if (activityState !== state || selected !== state.id) return;
    if (data.reset) { state.events = []; state.follow = true; }
    state.offset = data.offset; state.source = data.source; state.more = data.has_more;
    for (const event of data.events) {
      const previous = state.events.at(-1);
      if (event.kind === "message" && previous?.kind === "message") previous.text += "\n" + event.text;
      else state.events.push({...event});
    }
    state.changes = data.files; state.loaded = true; state.finished = !data.running; state.error = "";
    paintActivity(state);
  } catch (e) { state.error = "Activity unavailable: " + e.message; state.note.textContent = state.error; }
  finally { state.busy = false; }
}

function activityView(d) {
  if (activityState?.id !== d.id) {
    const root = el("div", "task-activity"), feed = el("div", "activity-feed"), files = el("div", "activity-files"), note = el("p", "muted");
    feed.setAttribute("role", "log"); feed.setAttribute("aria-label", "Worker activity"); feed.tabIndex = 0;
    activityState = {id:d.id, root, feed, files, note, events:[], changes:[], offset:0, source:null, follow:true};
    const state = activityState;
    feed.onscroll = () => { state.follow = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 40; };
    root.append(files, feed, note); paintActivity(state);
  }
  const state = activityState, top = state.top ?? state.feed.scrollTop;
  // Detail refreshes reattach this same node; preserve the reader's position.
  queueMicrotask(() => { state.feed.scrollTop = state.follow ? state.feed.scrollHeight : top; });
  if (!state.loaded) pollActivity();
  return state.root;
}
setInterval(pollActivity, 2000);

function diffView(text) {
  const pre = el("pre", "code");
  if (!text) { pre.append(el("span", "l-file", "No diff yet.")); return pre; }
  for (const line of text.split("\n")) {
    let cls = null;
    if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff ") || line.startsWith("index ")) cls = "l-file";
    else if (line.startsWith("+")) cls = "l-add";
    else if (line.startsWith("-")) cls = "l-del";
    else if (line.startsWith("@@")) cls = "l-hunk";
    pre.append(el("span", cls, line || " "));
  }
  return pre;
}

function textView(text, highlightVerdict) {
  const pre = el("pre", "code");
  for (const line of (text || "").split("\n")) {
    pre.append(el("span", highlightVerdict && /VERDICT:/i.test(line) ? "l-verdict" : null, line || " "));
  }
  return pre;
}

const trailExpanded = new Set();
function trailView(events) {
  const root = el("div", "task-trail");
  if (!events.length) root.append(el("p", "muted", "No trail entries yet."));
  let round = null;
  const icons = { advisor: "\u{1F4A1}", planner: "\u{1F9ED}", orchestrator: "\u2699", worker: "\u2328",
                  checks: "\u2713", reviewer: "\u{1F50D}", owner: "\u{1F464}" };
  for (const event of events) {
    if (event.round !== round) {
      round = event.round;
      root.append(el("h3", null, round ? `Round ${round}` : "Task setup"));
    }
    const entry = el("details", "trail-entry");
    entry.open = trailExpanded.has(event.id);
    entry.ontoggle = () => { if (entry.open) trailExpanded.add(event.id); else trailExpanded.delete(event.id); };
    const summary = el("summary");
    summary.append(event.agent ? logo(event.agent, "sm") : el("span", "trail-icon", icons[event.actor] || "*"),
                   el("b", null, event.actor), el("span", "trail-summary", event.summary));
    const verdict = (event.data || {}).verdict;
    if (verdict) summary.append(el("span", "pill " + (verdict === "APPROVE" || verdict === "APPROVE_WITH_FOLLOWUPS" ? "s-ok" : "s-bad"), verdict));
    const time = el("time", "muted", new Date(event.created_at).toLocaleString());
    time.dateTime = event.created_at; summary.append(time);
    entry.append(summary, el("pre", "trail-body", event.body || "No additional details."));
    root.append(entry);
  }
  return root;
}

function stepState(task) {
  const names = ["Work", "Commit", "Checks", "Review", "Approval", "Merged"];
  const byStatus = {backlog:0, ready:0, queued:0, preparing:0, working:0, committing:1,
    checking:2, reviewing:3, awaiting_approval:4, merging:5, merged:5, merge_failed:5, rejected:4};
  const nodeSteps = {worker:0, commit:1, checks:2, reviewer:3, approval:4, merge:5};
  let current = byStatus[task.status] ?? nodeSteps[task.pending_node] ?? 0;
  let failed = null;
  if (task.status !== "merged") {
    if (task.check_status === "failed") failed = 2;
    else if (task.verdict === "CHANGES") failed = 3;
    if (task.status === "merge_failed") failed = 5;
    else if (["failed", "error"].includes(task.status)) failed = nodeSteps[task.pending_node] ?? current;
  }
  const round = task.rounds || 1, maxRounds = task.options?.max_rounds || 3;
  const seconds = task.current_round_seconds;
  const elapsed = task.running && Number.isFinite(seconds) ? `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")} · ` : "";
  const checkOutput = (task.logs || []).filter(l => l.name.startsWith("check-")).at(-1)?.text || "";
  const failures = checkOutput.match(/(\d+) failed/), passed = checkOutput.match(/(\d+) passed/);
  const reason = failed === 2 ? (failures ? `${failures[1]}${passed ? " of " + (+failures[1] + +passed[1]) : ""} failed` : "Checks failed") :
    failed === 3 ? "Changes requested" : failed === 5 ? "Merge failed" : "Task failed";
  return {current:names[current], failed:failed == null ? null : names[failed],
    round:task.rounds || 1, maxRounds:task.options?.max_rounds || 3,
    steps:names.map((name, index) => ({name,
      detail:index === failed ? reason : index === current && task.status !== "merged" ? `${elapsed}round ${round}/${maxRounds}` : "",
      tab:index === failed ? (index === 2 ? "checks" : "review") : null,
      state:index === failed ? "failed" :
      task.status === "merged" || index < current ? "done" : index === current ? "current" : "pending"}))};
}

function taskDetailHeader(d) {
  const header = el("div", "task-header"), o = d.options || {}, state = stepState(d);
  header.setAttribute("data-state", d.status);
  const project = projectData.find(p => p.repos.some(r => sameRepo(r, d.repo)));
  const crumb = el("div", "task-breadcrumb");
  crumb.append(el("span", null, project?.name || repoName(d.repo)), " › ");
  if (d.objective) {
    const objective = el("a", null, d.objective.title); objective.href = "#tasks";
    objective.onclick = event => { event.preventDefault(); openObjective(d.objective.id); }; crumb.append(objective, " › ");
  } else crumb.append("Unplanned › ");
  crumb.append(el("span", "mono", d.id));
  const copy = el("button", "task-copy", "⧉"); copy.title = "Copy task ID"; copy.setAttribute("aria-label", "Copy task ID");
  copy.onclick = async () => { try { await navigator.clipboard.writeText(d.id); toast("Task ID copied"); } catch (e) { toast("Copy unavailable: " + e.message); } };
  crumb.append(copy); header.append(crumb, el("h2", null, d.title || firstLine(d.task)));
  const steps = el("ol", "task-steps"); steps.setAttribute("aria-label", "Task progress");
  for (const step of state.steps) {
    const node = el("li", "step " + step.state);
    const content = step.tab ? el("a", "step-output") : el("span");
    const circle = el("span", "step-circle", step.state === "done" ? "✓" : step.state === "failed" ? "×" : "");
    circle.setAttribute("aria-hidden", "true");
    content.append(circle, el("span", "step-label", step.name));
    content.setAttribute("aria-label", `${step.name}: ${step.state}${step.detail ? ", " + step.detail : ""}`);
    if (step.detail) { const status = el("span", "step-status", step.detail); status.title = step.detail; content.append(status); }
    if (step.tab) {
      content.href = "#" + step.tab;
      content.onclick = event => { event.preventDefault(); tab = step.tab; openLog = null; renderDetail(); };
    }
    if (step.state === "current") node.setAttribute("aria-current", "step");
    node.append(content); steps.append(node);
  }
  header.append(steps);
  const checks = (d.logs || []).filter(l => l.name.startsWith("check-")), reviews = (d.logs || []).filter(l => l.name.startsWith("review-"));
  const findings = {};
  const reviewText = reviews.at(-1)?.text || "";
  for (const match of reviewText.matchAll(/^\s*(?:[-*]\s+)?(?:\*\*)?\[?(P[0-3])\]?(?:\*\*)?[\s:—-]/gm)) findings[match[1]] = (findings[match[1]] || 0) + 1;
  const messages = [];
  if (d.check_status === "failed" && d.status !== "merged") {
    const output = checks.at(-1)?.text || "";
    const summary = output.split("\n").filter(line => /FAILED|\d+ failed/.test(line)).slice(-2).join(" · ");
    messages.push(`Checks failed${summary ? ": " + summary : ". Open the check output for the cause."}${d.running && d.status === "working" ? `; ${NAMES[d.agent] || d.agent} is fixing it in round ${state.round}` : ""}`);
  }
  if (Object.keys(findings).length && d.status !== "merged") messages.push("Review findings: " + Object.entries(findings).sort().map(([severity,n]) => `${severity}: ${n}`).join(" · "));
  if (d.attention?.text) messages.push(d.attention.text);
  if (d.status === "merge_failed") messages.push("The branch could not merge. Resolve the conflicts below, then retry.");
  if (d.status === "awaiting_approval") messages.push("Ready for your decision. Review the changes, then approve or send them back.");
  if (messages.length) {
    const alert = el("div", "task-alert" + (state.failed ? " failed" : "")); alert.setAttribute("role", "status");
    alert.append(el("p", null, messages.join("\n")));
    const output = el("button", "btn sm", "View output"); output.onclick = () => { tab = d.check_status === "failed" ? "checks" : "review"; openLog = null; renderDetail(); detailTarget().querySelector(".tabs")?.scrollIntoView({block:"nearest"}); };
    alert.append(output); header.append(alert);
  }
  const pair = el("div", "task-people");
  const worker = el("span", "task-person"), reviewer = el("span", "task-person");
  worker.append(el("small", null, "WORKER")); reviewer.append(el("small", null, "REVIEWER"));
  if (d.agent) worker.append(logo(d.agent, "sm"), `${NAMES[d.agent] || d.agent} · ${modelLabel(d.model)}${o.effort ? " / " + o.effort : ""}`);
  if (d.reviewer) reviewer.append(logo(d.reviewer, "sm"), `${NAMES[d.reviewer] || d.reviewer} · ${modelLabel(d.reviewer_model || o.reviewer_model)}`); else reviewer.append("No reviewer");
  pair.append(worker, reviewer);
  header.append(pair);
  const routes = [["Worker", o.route_reason], ["Reviewer", o.reviewer_route_reason]].filter(([, why]) => why);
  if (routes.length) {
    const why = el("div", "task-route muted");
    why.textContent = routes.map(([role, text]) => `${role} routed: ${text}`).join(" · ");
    header.append(why);
  } else if (o.auto_worker || o.auto_reviewer) header.append(el("div", "task-route muted", "Auto: agents are chosen when the task starts."));
  const metrics = el("div", "task-metrics");
  const metric = (name, value) => { const node = el("div"); node.append(el("b", null, value), el("small", null, name)); metrics.append(node); };
  const workerTime = d.current_round_seconds ?? d.worker_seconds;
  metric(d.current_round_seconds != null ? "Worker time · current round" : "Worker time", workerTime != null ? (dur(workerTime) || "0 s") : "—");
  const end = d.running ? Date.now() : Date.parse(d.updated_at);
  const elapsed = (end - Date.parse(d.created_at)) / 1000;
  metric("Total time", Number.isFinite(elapsed) ? dur(Math.max(0, elapsed)) : "—");
  const stat = d.diff_stat || "", fileCount = stat.match(/(\d+) files? changed/), added = stat.match(/(\d+) insertions?/), removed = stat.match(/(\d+) deletions?/);
  metric("Files / lines", d.live_changes ? `${d.live_changes.files.length} · +${d.live_changes.added}/−${d.live_changes.removed}` : fileCount ? `${fileCount[1]} · +${added?.[1] || 0}/−${removed?.[1] || 0}` : "—");
  if (d.tokens != null) metric("Tokens", String(d.tokens));
  const windows = (typeof usageData !== "undefined" && usageData?.agents?.[d.agent]?.windows) || [];
  const knownUsage = windows.map(w => w.used).filter(n => typeof n === "number" && Number.isFinite(n));
  const quota = d.quota_percent ?? (knownUsage.length ? Math.max(...knownUsage) : null);
  if (quota != null) metric("Quota used", `${quota}%`);
  header.append(metrics);
  const more = el("details", "task-details"), body = el("div"); more.append(el("summary", null, "Details"));
  for (const [name, value] of [["Repository", d.repo], ["Branch", `${d.base} ← ${d.branch}`], ["Check command", o.check_cmd || "Not configured"], ["Permissions", o.permission === "auto" ? "Edit files and run commands" : "Edit files only"]]) {
    body.append(el("b", null, name), el("span", "mono", value));
  }
  more.append(body); header.append(more); return header;
}

function renderDetail() {
  if (typeof activityState !== "undefined" && activityState?.feed.isConnected) activityState.top = activityState.feed.scrollTop;
  const box = detailTarget(); box.replaceChildren();
  const d = detail;
  if (!d) { box.append(el("div", "empty", "Select a task, or start a new one.")); return; }
  if (tab == null) tab = d.running ? "activity" : ["awaiting_approval", "merged", "rejected", "no_changes", "failed", "error", "merge_failed"].includes(d.status) ? "trail" : "activity";
  const o = d.options || {};

  box.append(taskDetailHeader(d));
  const reviews = d.logs.filter(l => l.name.startsWith("review-"));
  const checks = d.logs.filter(l => l.name.startsWith("check-"));
  const workspaceActions = el("div", "actions");
  if (["backlog", "ready"].includes(d.status) && !d.running && typeof startSplitButton === "function") {
    workspaceActions.append(startSplitButton(d, { primary: true }));
  }
  const source = el("button", "btn sm", "Open repository in Workspace");
  source.onclick = () => openWorkspaceTarget({ repo: d.repo }); workspaceActions.append(source);
  if (!["merged", "rejected", "no_changes"].includes(d.status)) {
    const worktree = el("button", "btn sm primary", "Open task worktree");
    worktree.onclick = () => openWorkspaceTarget({ task_id: d.id }); workspaceActions.append(worktree);
  }
  box.append(workspaceActions);

  if (d.group_id) {
    const siblings = tasks.filter(t => t.group_id === d.group_id);
    const g = el("div", "group");
    g.append(el("span", null, "Compare runs:"));
    for (const s of siblings) {
      const b = el("button", "btn sm" + (s.id === d.id ? " primary" : ""));
      b.append(logo(s.agent, "sm"), `${modelLabel(s.model)} · ${label(s.status)}`);
      b.onclick = () => select(s.id);
      g.append(b);
    }
    box.append(g);
  }

  if (d.attention && ["failed", "error", "no_changes", "interrupted"].includes(d.status) && !d.running) box.append(attentionNote(d));
  else if (d.note && !(d.status === "merge_failed" && d.merge_conflicts?.length)) box.append(el("div", "note", d.note));
  if (["awaiting_approval", "merge_failed", "failed", "error"].includes(d.status)) {
    box.append(readinessCard(d));
    if (d.merge_conflicts?.length) {
      const conflicts = el("div", "note");
      conflicts.append(el("b", null, "Conflicting files"));
      const list = el("ul");
      for (const file of d.merge_conflicts) list.append(el("li", "mono", file));
      conflicts.append(list); box.append(conflicts);
    }
  }
  if (["failed", "error", "no_changes", "interrupted"].includes(d.status) && !d.running) box.append(taskRecoveryBox(d));
  if (["awaiting_approval", "merge_failed", "failed", "error"].includes(d.status) && !d.running &&
      (d.readiness?.behind > 0 || d.readiness?.conflicts?.length || d.merge_conflicts?.length) &&
      d.readiness?.checks?.some(c => c.key === "commits" && c.state === "ok")) box.append(mergeRecoveryBox(d));
  if (d.train_state) {
    const train = el("div", "note", `Merge train: ${d.train_state}`);
    train.setAttribute("role", "status");
    if (["queued", "testing"].includes(d.train_state) && !d.running) {
      const run = el("button", "btn", "Run merge train");
      run.onclick = async () => {
        run.disabled = true;
        try { await post(`/api/tasks/${d.id}/train_run`, {}); await refresh(); }
        catch (e) { toast(e.message); run.disabled = false; }
      };
      train.append(run);
    }
    box.append(train);
  }
  if (["awaiting_approval", "approved"].includes(d.status) && !d.running) box.append(decisionBox(d));
  if (d.followups?.length) box.append(followupsBox(d));

  const tabs = el("div", "tabs");
  for (const [key, name] of [["activity", "Activity"], ["spec", "Spec"], ["trail", "Trail"], ["diff", "Diff"], ["review", `Review${reviews.length ? "" : " (none)"}`],
                             ["checks", `Checks${checks.length ? ` (${checks.length})` : " (none)"}`], ["logs", `Logs (${d.logs.length})`]]) {
    const b = el("button", "tab" + (tab === key ? " on" : ""), name);
    b.onclick = () => { tab = key; openLog = null; renderDetail(); };
    tabs.append(b);
  }
  box.append(tabs);

  if (tab === "activity") {
    box.append(activityView(d));
  } else if (tab === "spec") {
    box.append(el("div", "tasktext task-spec", (d.task || "").trim()));
  } else if (tab === "trail") {
    box.append(trailView(d.trail || []));
  } else if (tab === "diff") {
    if (d.diff_stat) box.append(el("pre", "stat", d.diff_stat));
    box.append(diffView(d.diff));
  } else if (tab === "review") {
    box.append(reviews.length ? textView(reviews.at(-1).text, true) : textView("No reviewer for this task."));
  } else {
    const pool = tab === "checks" ? checks : d.logs;
    const names = el("div", "tabs");
    const current = openLog && pool.find(l => l.name === openLog) ? openLog : (pool.at(-1) || {}).name;
    for (const l of pool) {
      const b = el("button", "tab" + (l.name === current ? " on" : ""), l.name);
      b.onclick = () => { openLog = l.name; renderDetail(); };
      names.append(b);
    }
    box.append(names);
    const log = pool.find(l => l.name === current);
    box.append(textView(log ? log.text : (tab === "checks" ? "No check command for this task." : "No logs yet.")));
  }
}

function followupsBox(d) {
  const wrap = el("div", "followups-box");
  wrap.append(el("b", null, "Follow-up suggestions"));
  const note = el("div", "err");
  for (const item of d.followups || []) {
    const row = el("div", "followup-item");
    row.append(el("span", "pill s-idle", item.severity), el("span", "followup-text", item.text));
    const acts = el("span", "followup-actions");
    if (item.status === "open") {
      const createBtn = el("button", "btn sm primary", "Create backlog item");
      const dismissBtn = el("button", "btn sm", "Dismiss");
      const run = async (action) => {
        createBtn.disabled = dismissBtn.disabled = true; note.textContent = "";
        try {
          await post(`/api/tasks/${d.id}/followups/${item.id}/${action}`, {});
          toast(action === "backlog" ? "Backlog item created" : "Follow-up dismissed");
          await refresh();
        } catch (e) {
          note.textContent = e.message;
          createBtn.disabled = dismissBtn.disabled = false;
        }
      };
      createBtn.onclick = () => run("backlog");
      dismissBtn.onclick = () => run("dismiss");
      acts.append(createBtn, dismissBtn);
    } else if (item.status === "created") {
      const link = el("button", "btn sm ghost", `Backlog item ${item.backlog_task_id || ""}`.trim());
      if (item.backlog_task_id) link.onclick = () => select(item.backlog_task_id);
      acts.append(link);
    } else {
      acts.append(el("span", "pill s-idle", "Dismissed"));
    }
    row.append(acts);
    wrap.append(row);
  }
  wrap.append(note);
  return wrap;
}

function mergeRecoveryBox(d) {
  const wrap = el("div", "decide");
  const note = el("div", "muted");
  const buttons = [];
  const behind = d.readiness?.behind || 0, conflicts = d.readiness?.conflicts?.length ? d.readiness.conflicts : (d.merge_conflicts || []);
  wrap.append(el("div", "muted", `Behind ${d.base} by ${behind} commits${conflicts.length ? ` · conflicts in ${conflicts.join(", ")}` : ""}`));
  for (const [action, label] of [["rebase", "Update from main"], ["resolve", "Resolve conflicts"]]) {
    const button = el("button", "btn", label); buttons.push(button);
    button.onclick = async () => {
      buttons.forEach(b => b.disabled = true); note.textContent = "Starting recovery…";
      try { await post(`/api/tasks/${d.id}/${action}`, {}); await refresh(); }
      catch (e) { note.textContent = e.message; buttons.forEach(b => b.disabled = false); }
    };
    wrap.append(button);
  }
  wrap.append(note); return wrap;
}

function attentionNote(d) {
  const wrap = el("div", "note");
  wrap.append(el("b", null, d.attention.text), el("div", "muted", `Suggested: ${d.attention.action}`));
  if (d.attention.detail) {
    const more = el("details", "attn-detail"); more.append(el("summary", null, "Raw error"), el("pre", "stat", d.attention.detail));
    wrap.append(more);
  }
  return wrap;
}

function taskRecoveryBox(d) {
  const wrap = el("div", "decide"), row = el("div", "row"), note = el("div", "muted");
  const instructions = el("textarea"); instructions.placeholder = "Instructions for the next attempt";
  instructions.value = drafts[d.id] || ""; instructions.oninput = () => { drafts[d.id] = instructions.value; };
  const run = async (action, extra = {}) => {
    try { await post(`/api/tasks/${d.id}/${action}`, {feedback: instructions.value, ...extra}); await refresh(); }
    catch (e) { note.textContent = e.message; }
  };
  const retry = el("button", "btn", d.status === "interrupted" ? "Resume (new round, same worktree)" : d.status === "no_changes" ? "Retry with instructions" : "Retry");
  if (d.pending_node && ["failed", "error"].includes(d.status)) {
    const resume = el("button", "btn primary", `Resume (re-runs only: ${d.pending_node})`);
    resume.onclick = () => run("resume_step"); row.append(resume);
  }
  retry.onclick = () => run("retry"); row.append(retry);
  const other = el("button", "btn", "Retry with another agent/model");
  other.onclick = async () => {
    other.disabled = true;
    try {
      const roles = await api("/api/roles"), models = await api("/api/models");
      const presets = el("select"), agent = el("select"), model = el("select");
      for (const [role, spec] of Object.entries(roles)) { const o = el("option", null, `${role}: ${spec.agent} / ${spec.model || "default"}`); o.value = role; presets.append(o); }
      for (const name of Object.keys(models)) { const o = el("option", null, NAMES[name] || name); o.value = name; agent.append(o); }
      const fillModels = () => {
        model.replaceChildren(); const def = el("option", null, "Agent default"); def.value = ""; model.append(def);
        for (const m of models[agent.value]?.models || []) { const name = typeof m === "string" ? m : m.id || m.name; const o = el("option", null, name); o.value = name; model.append(o); }
      };
      presets.onchange = () => {
        const spec = roles[presets.value]; agent.value = spec.agent; fillModels();
        if (spec.model && !Array.from(model.options).some(o => o.value === spec.model)) {
          const option = el("option", null, spec.model); option.value = spec.model; model.append(option);
        }
        model.value = spec.model || "";
      };
      agent.onchange = fillModels; presets.value = "worker"; presets.onchange();
      const start = el("button", "btn primary", "Start retry"); start.onclick = () => run("retry", {agent: agent.value, model: model.value});
      wrap.append(presets, agent, model, start);
    } catch (e) { note.textContent = e.message; other.disabled = false; }
  };
  row.append(other);
  const discard = el("button", "btn bad", "Discard");
  discard.onclick = () => {
    discard.disabled = true;
    const remove = el("button", "btn bad", "Delete worktree and branch"); remove.onclick = () => run("discard");
    wrap.append(el("span", "muted", "The task stays in History."), remove);
  };
  row.append(discard); wrap.append(instructions, row, note); return wrap;
}

function decisionBox(d) {
  const wrap = el("div", "decide");
  const decisionNote = el("div", "muted");
  wrap.append(el("p", null, "Waiting for your decision"));
  const row = el("div", "row");
  const fb = el("textarea"); fb.placeholder = "Feedback for the worker (needed for Revise)…"; fb.rows = 1;
  fb.value = drafts[d.id] || "";
  fb.oninput = () => { drafts[d.id] = fb.value; };
  const approve = el("button", "btn ok", "Approve & merge");
  approve.disabled = !d.readiness?.ready;
  const revise = el("button", "btn", "Revise");
  const reject = el("button", "btn bad", "Reject");
  const act = async (action) => {
    for (const b of [approve, revise, reject]) b.disabled = true;
    try {
      await post(`/api/tasks/${d.id}/${action}`, { feedback: fb.value });
      delete drafts[d.id];
      toast(`${action} sent for ${d.id}`);
      await refresh();
    } catch (e) {
      decisionNote.textContent = e.message;
      toast(e.message);
      for (const b of [approve, revise, reject]) b.disabled = false;
      if (action === "approve" && /restart to load it/.test(e.message)) {
        const go = el("button", "btn ok", "Restart & merge");
        go.onclick = async () => {
          go.disabled = true;
          try {
            await post(`/api/tasks/${d.id}/queue_approve`, {});
            try { await post("/api/restart", { when: "idle" }); go.textContent = "Restarting when idle…"; }
            catch (err) { await post(`/api/tasks/${d.id}/queue_approve`, {cancel: true}); throw err; }
          } catch (err) { toast(err.message); go.disabled = false; }
        };
        row.append(go);
      }
    }
  };
  approve.onclick = () => act("approve");
  revise.onclick = () => fb.value.trim() ? act("revise") : (fb.focus(), toast("Write feedback for the worker first."));
  reject.onclick = () => act("reject");
  row.append(fb, approve, revise, reject);
  const train = el("button", "btn", "Add to merge train");
  train.onclick = async () => {
    train.disabled = true;
    try { await post(`/api/tasks/${d.id}/train_add`, {}); await refresh(); }
    catch (e) { toast(e.message); train.disabled = false; }
  };
  row.append(train);
  wrap.append(row, decisionNote);
  return wrap;
}

function taskTextareaFocused() {
  const active = document.activeElement;
  return active?.tagName === "TEXTAREA" && detailTarget().contains(active);
}

function captureTaskView(box) {
  const nodes = [box, ...box.querySelectorAll("*")];
  const scroll = nodes.filter(node => node.scrollTop || node.scrollLeft).map(node => ({
    root: node === box, tag: node.tagName, cls: node.className, id: node.id,
    occurrence: nodes.slice(0, nodes.indexOf(node)).filter(other => other.tagName === node.tagName && other.className === node.className).length,
    top: node.scrollTop, left: node.scrollLeft,
  }));
  const fields = [...box.querySelectorAll("textarea")].map(node => ({key: node.id || node.placeholder, value: node.value}));
  const expanded = [...box.querySelectorAll("details")].map(node => ({key: node.className + ":" + node.querySelector("summary")?.textContent, open: node.open}));
  const parents = [];
  for (let node = box.parentElement; node; node = node.parentElement) parents.push({node, top: node.scrollTop, left: node.scrollLeft});
  return () => {
    for (const node of box.querySelectorAll("textarea")) {
      const saved = fields.find(field => field.key === (node.id || node.placeholder));
      if (saved) node.value = saved.value;
    }
    for (const node of box.querySelectorAll("details")) {
      const saved = expanded.find(item => item.key === node.className + ":" + node.querySelector("summary")?.textContent);
      if (saved) node.open = saved.open;
    }
    const fresh = [box, ...box.querySelectorAll("*")];
    for (const pos of scroll) {
      const node = pos.root ? box : pos.id ? fresh.find(node => node.id === pos.id) :
        fresh.filter(node => node.tagName === pos.tag && node.className === pos.cls)[pos.occurrence];
      if (node) { node.scrollTop = pos.top; node.scrollLeft = pos.left; }
    }
    for (const pos of parents) { pos.node.scrollTop = pos.top; pos.node.scrollLeft = pos.left; }
  };
}

let detailRequest = 0;
async function loadDetail({preserve = false} = {}) {
  if (!selected) { detail = null; renderDetail(); return; }
  if (preserve && taskTextareaFocused()) return;
  const id = selected;
  const request = ++detailRequest;
  try {
    const result = await api(`/api/tasks/${id}`);
    if (selected !== id || request !== detailRequest || (preserve && taskTextareaFocused())) return;
    const restore = preserve && detail?.id === id ? captureTaskView(detailTarget()) : null;
    detail = result;
    renderDetail();
    if (restore) restore();
  } catch (e) {
    if (selected !== id || request !== detailRequest) return;
    if (!preserve) { detail = null; renderDetail(); }
    toast(e.message);
  }
}
