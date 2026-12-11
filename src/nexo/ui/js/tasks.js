/* ---------------- task list & detail ---------------- */
function agentPair(t) {
  const p = el("span", "pair");
  p.title = `worker ${NAMES[t.agent] || t.agent} (${modelLabel(t.model)})` + (t.reviewer ? `, reviewer ${NAMES[t.reviewer] || t.reviewer}` : "");
  p.append(logo(t.agent, "sm"));
  if (t.reviewer) p.append("→", logo(t.reviewer, "sm"));
  return p;
}

function needsRefresh(old, fresh) {
  return !!fresh && (!old || old.id !== fresh.id || old.updated_at !== fresh.updated_at ||
    old.status !== fresh.status || old.running !== fresh.running);
}

const taskPulses = new Map();
function appendTaskPulse(card, task) {
  if ((taskPulses.get(task.id) || 0) > Date.now()) {
    card.append(el("span", "task-updated", "updated just now"));
  }
}

function renderList() {
  if (typeof renderLevels === "function") { renderLevels(); return; }   // grouped list (interface.js)
  const box = $("tasks"); box.replaceChildren();
  const visible = tasks.filter(t => !(t.group_id || "").startsWith("bench-"));
  $("count").textContent = visible.length ? `${visible.filter(t => t.status === "awaiting_approval").length} need approval · ${visible.length}` : "";
  if (!visible.length) { box.append(el("div", "empty", "No tasks yet.")); return; }
  for (const t of visible) {
    const b = el("button", "task" + (t.id === selected ? " sel" : ""));
    b.dataset.state = t.status;
    b.append(el("span", "t", t.title || firstLine(t.task)));
    const m = el("span", "m");
    m.append(el("span", "pill " + statusClass(t), label(t.status)), agentPair(t));
    if (t.group_id) m.append(el("span", "chip", "compare"));
    if (t.check_status) m.append(el("span", "pill " + (t.check_status === "passed" ? "s-ok" : "s-bad"), "checks " + t.check_status));
    m.append(el("span", null, ago(t.updated_at)));
    b.append(m);
    appendTaskPulse(b, t);
    b.onclick = () => select(t.id);
    box.append(b);
  }
}

function select(id) {
  selectedObjective = null;
  if (typeof selectedWork !== "undefined") selectedWork = null; selected = id; tab = null; openLog = null; renderList(); loadDetail(); }

let refreshPending = false;
let tasksSince = "1970-01-01T00:00:00Z";
async function refresh() {
  if (refreshPending || document.hidden) return;
  refreshPending = true;
  try {
  loadAgents().catch(() => {});
  if (typeof loadWorkBoard === "function") loadWorkBoard().catch(() => {});
  // Project navigation must load even if the initial task delta times out.
  const objectiveLoad = loadObjectiveData().then(() => renderList())
    .catch(e => console.error("Could not refresh project navigation", e));
  try {
    const delta = await api(`/api/tasks?since=${encodeURIComponent(tasksSince)}`);
    const previous = new Map(tasks.map(t => [t.id, t]));
    const usageChanged = delta.tasks.some(fresh => {
      const old = previous.get(fresh.id);
      return old && (old.rounds !== fresh.rounds || old.worker_seconds !== fresh.worker_seconds ||
        old.verdict !== fresh.verdict || old.status !== fresh.status || (old.running && !fresh.running));
    });
    for (const fresh of delta.tasks) {
      if (tasksSince !== "1970-01-01T00:00:00Z" && needsRefresh(previous.get(fresh.id), fresh)) {
        taskPulses.set(fresh.id, Date.now() + 3000);
      }
      previous.set(fresh.id, fresh);
    }
    tasks = [...previous.values()].sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
    if (usageChanged) loadUsage(true).catch(() => {});
    // Store timestamps have second precision: overlap the boundary second.
    tasksSince = new Date(Date.parse(delta.server_time) - 1000).toISOString();
    if (typeof checkTaskNotifications === "function") checkTaskNotifications(tasks);
    renderList();
    if (typeof renderLiveStrip === "function") renderLiveStrip();
  } catch (e) { console.error("Could not refresh tasks", e); toast("Server unreachable: " + e.message); }
  await objectiveLoad;
  renderObjectivePage();
  const cur = tasks.find(t => t.id === selected);
  if (cur && (needsRefresh(detail, cur) || cur.running)) await loadDetail({preserve: true});
  if (view === "models") pollBoard();
  } finally { refreshPending = false; }
}

async function pollBoard() {
  // Light refresh: only the benchmark progress, unless a run just finished.
  try {
    const wasRunning = Object.values((board || {}).bench || {}).some(p => p.running);
    board = await api("/api/scoreboard");
    const running = Object.values(board.bench || {}).some(p => p.running);
    if (wasRunning && !running) { toast("Benchmark finished"); renderModels(); } else updateBenchProgress();
  } catch (e) {}
}

/* ---------------- composer ---------------- */
function askDecision(message, textInput = false) {
  return new Promise(resolve => {
    const dialog = el("dialog"), box = el("div", "decide");
    box.append(el("p", null, message));
    const input = textInput ? el("input") : null; if (input) box.append(input);
    const cancel = el("button", "btn", "Cancel"), accept = el("button", "btn primary", "Continue");
    let result = null;
    accept.onclick = () => { result = input ? input.value : true; dialog.close(); };
    cancel.onclick = () => dialog.close();
    dialog.onclose = () => { dialog.remove(); resolve(result); };
    box.append(cancel, accept); dialog.append(box); document.body.append(dialog); dialog.showModal();
    if (input) input.focus();
  });
}

function modelSelect(agent, value, onchange) {
  const sel = el("select");
  sel.append(new Option("Default (agent's own)", ""));
  for (const m of (models[agent] || {}).models || []) sel.append(new Option(modelLabel(m), m));
  if (value && ![...sel.options].some(o => o.value === value)) sel.append(new Option(value, value));
  sel.append(new Option("Custom…", "__custom"));
  sel.value = value || "";
  sel.onchange = async () => {
    if (sel.value === "__custom") {
      const v = await askDecision(`Model name for ${NAMES[agent]}`, true);
      if (v) { sel.insertBefore(new Option(v, v), sel.lastChild); sel.value = v; } else sel.value = value || "";
    }
    onchange(sel.value);
  };
  return sel;
}

function effortSelect(agent, value, onchange) {
  const sel = el("select");
  const efforts = (models[agent] || {}).efforts || [];
  sel.append(new Option(efforts.length ? "Default" : "n/a", ""));
  for (const e of efforts) sel.append(new Option(e, e));
  sel.value = value || ""; sel.disabled = !efforts.length;
  sel.onchange = () => onchange(sel.value);
  return sel;
}

function agentCard(name, on, { badge, check, onclick }) {
  const st = agentState(agentInfo[name]);
  const card = el("button", "acard" + (on ? " on" : "") + (usable(name) ? "" : " disabled"));
  card.type = "button";
  const txt = el("span");
  txt.append(el("span", "nm", NAMES[name]), el("span", "st", STATE_TEXT[st]));
  card.append(logo(name, "md", true), txt);
  if (badge) card.append(el("span", "badge", badge));
  if (on && check) card.append(el("span", "check", "✓"));
  card.title = usable(name) ? "" : (agentInfo[name] || {}).login_hint || "unavailable";
  card.onclick = () => { if (usable(name)) onclick(); else toast(`${NAMES[name]}: ${card.title}`); };
  return card;
}

function autoCard(on, onclick) {
  const card = el("button", "acard" + (on ? " on" : ""));
  card.type = "button"; card.title = "Nexo picks the agent and model when the task starts (quality, quota, cost).";
  const txt = el("span"); txt.append(el("span", "nm", "Auto"), el("span", "st", "Nexo picks at start"));
  card.append(el("span", "logo md", "✦"), txt);
  if (on) card.append(el("span", "check", "✓"));
  card.onclick = onclick;
  return card;
}

function renderWorkerCards() {
  const box = $("cWorkers"); box.replaceChildren();
  const rec = recommended("worker");
  box.append(autoCard(composer.autoWorker, () => {
    composer.autoWorker = !composer.autoWorker;
    if (composer.autoWorker) composer.workers = {};
    renderWorkerCards(); updateSummary();
  }));
  for (const name of AGENTS) {
    box.append(agentCard(name, !composer.autoWorker && !!composer.workers[name], {
      check: true, badge: rec && rec.agent === name ? "BEST" : null,
      onclick: () => {
        composer.autoWorker = false;
        if (composer.workers[name]) delete composer.workers[name];
        else composer.workers[name] = { model: rec && rec.agent === name ? rec.model : "", effort: "" };
        renderWorkerCards(); updateSummary();
      },
    }));
  }
  const opts = $("cWorkerOpts"); opts.replaceChildren();
  for (const [name, w] of Object.entries(composer.workers)) {
    const box2 = el("div", "wopts");
    const h = el("h4"); h.append(logo(name, "sm"), NAMES[name]);
    const grid = el("div", "row2");
    const a = el("div"); a.append(el("label", null, "Model"), modelSelect(name, w.model, v => { w.model = v; updateSummary(); }));
    const b = el("div"); b.append(el("label", null, "Effort"), effortSelect(name, w.effort, v => { w.effort = v; updateSummary(); }));
    grid.append(a, b); box2.append(h, grid); opts.append(box2);
  }
}

function renderReviewerCards() {
  const box = $("cReviewers"); box.replaceChildren();
  const rec = recommended("reviewer");
  box.append(autoCard(composer.autoReviewer, () => { composer.autoReviewer = true; renderReviewerCards(); updateSummary(); }));
  for (const name of AGENTS) {
    box.append(agentCard(name, !composer.autoReviewer && composer.reviewer === name, {
      badge: rec && rec.agent === name ? "BEST" : null,
      onclick: () => { composer.autoReviewer = false; composer.reviewer = name; renderReviewerCards(); updateSummary(); },
    }));
  }
  const none = el("button", "acard" + (!composer.autoReviewer && composer.reviewer === "" ? " on" : ""));
  none.type = "button";
  const txt = el("span"); txt.append(el("span", "nm", "No review"), el("span", "st", "you review the diff"));
  none.append(el("span", "logo md"), txt);
  none.onclick = () => { composer.autoReviewer = false; composer.reviewer = ""; renderReviewerCards(); updateSummary(); };
  box.append(none);

  const opts = $("cReviewerOpts"); opts.replaceChildren();
  if (composer.reviewer && !composer.autoReviewer) {
    const r = composer.reviewerOpts;
    const w = el("div", "wopts");
    const grid = el("div", "row2");
    const a = el("div"); a.append(el("label", null, "Reviewer model"), modelSelect(composer.reviewer, r.model, v => { r.model = v; }));
    const b = el("div"); b.append(el("label", null, "Reviewer effort"), effortSelect(composer.reviewer, r.effort, v => { r.effort = v; }));
    grid.append(a, b); w.append(grid); opts.append(w);
  }
}

function updateSummary() {
  const ws = Object.keys(composer.workers);
  const parts = [];
  parts.push(composer.autoWorker ? "Auto worker (chosen at start)" : ws.length === 0 ? "Pick a worker" : ws.length === 1 ? `${NAMES[ws[0]]} (${modelLabel(composer.workers[ws[0]].model)})` : `${ws.length} workers in parallel (compare)`);
  parts.push(composer.autoReviewer ? "auto reviewer" : composer.reviewer ? `reviewed by ${NAMES[composer.reviewer]}` : "no reviewer");
  if ($("cCheck").value.trim()) parts.push(`checks: ${$("cCheck").value.trim()}`);
  if ($("cAutoMerge").checked && ws.length < 2) parts.push("auto-merge");
  $("cSummary").textContent = parts.join(" · ");
  $("cStart").disabled = ws.length === 0 && !composer.autoWorker;
  scheduleAdvice();
}

async function loadAccess() {
  const box = $("cAccess");
  try {
    const a = await api(`/api/access?repo=${encodeURIComponent(repoValue())}`);
    box.replaceChildren();
    if (!a.mcp.length && !a.secrets.length) { box.append(el("span", "muted", "Nothing in scope. Add MCP servers and API tokens in Connections.")); return; }
    for (const m of a.mcp) {
      const l = el("label"); const cb = el("input"); cb.type = "checkbox"; cb.checked = true; cb.dataset.mcp = m.name;
      const who = el("span", "pair"); for (const ag of m.agents) who.append(logo(ag, "sm"));
      l.append(cb, el("span", "chip", "MCP"), el("b", null, m.name), el("span", "muted", m.description || m.type), who); box.append(l);
    }
    for (const t of a.secrets) {
      const l = el("label"); const cb = el("input"); cb.type = "checkbox"; cb.checked = true; cb.dataset.secret = t.name;
      l.append(cb, el("span", "chip", "token"), el("b", null, t.name), el("span", "muted mono", `$${t.env}`)); box.append(l);
    }
    box.append(el("span", "muted", "Kimi gets tokens only (its CLI has no MCP option). Reviewers get nothing."));
  } catch (e) { box.replaceChildren(el("span", "muted", e.message)); }
}

async function loadContextInfo() {
  const info = $("cContextInfo"); info.textContent = "";
  try {
    const p = await api(`/api/context/pack?repo=${encodeURIComponent(repoValue())}`);
    info.textContent = p.items.length ? `· ${p.used} tokens: ${[...new Set(p.items.filter(i => i.included).map(i => i.layer))].join(", ")}` : "· nothing yet for this repo";
  } catch (e) {}
}

async function loadBranches() {
  const sel = $("cBase"); sel.replaceChildren();
  const repo = repoValue();
  if (!repo) return;
  try {
    const b = await api(`/api/branches?repo=${encodeURIComponent(repo)}`);
    for (const name of b.branches) sel.append(new Option(name + (name === b.current ? " (current)" : ""), name));
    sel.value = b.current;
    $("cErr").textContent = "";
  } catch (e) { $("cErr").textContent = e.message; }
  loadContextInfo();
  loadAccess();
}

function repoValue() { return $("cRepo").value === "__custom" ? $("cRepoCustom").value.trim() : $("cRepo").value; }

async function openComposer() {
  $("cErr").textContent = "";
  try {
    [models, rolesCfg] = await Promise.all([api("/api/models"), api("/api/roles")]);
    board = board || await api("/api/scoreboard").catch(() => null);
    const repos = await api("/api/repos");
    await loadObjectiveData();
    const sel = $("cRepo"); const prev = sel.value; sel.replaceChildren();
    if (repos.recent.length) {
      const g = document.createElement("optgroup"); g.label = "Recent";
      for (const r of repos.recent) g.append(new Option(r.split(/[\\/]/).pop() + "  —  " + r, r));
      sel.append(g);
    }
    const g2 = document.createElement("optgroup"); g2.label = "C:\\Users\\carlo\\GitHub";
    for (const r of repos.all.filter(r => !repos.recent.includes(r))) g2.append(new Option(r.split(/[\\/]/).pop(), r));
    sel.append(g2, new Option("Other path…", "__custom"));
    const placeholder = new Option("Select the repository to change…", ""); placeholder.disabled = true;
    sel.prepend(placeholder);
    sel.value = prev && [...sel.options].some(o => o.value === prev) ? prev : "";
    $("cRepoCustom").hidden = sel.value !== "__custom";
    await loadBranches();
    prefillProject();
  } catch (e) { $("cErr").textContent = e.message; }

  if (!Object.keys(composer.workers).length && rolesCfg) {
    const w = rolesCfg.worker;
    if (usable(w.agent)) composer.workers[w.agent] = { model: w.model, effort: w.effort };
    composer.reviewer = usable(rolesCfg.reviewer.agent) ? rolesCfg.reviewer.agent : "";
    composer.reviewerOpts = { model: rolesCfg.reviewer.model, effort: rolesCfg.reviewer.effort };
    composer.autoWorker = rolesCfg.worker.mode === "auto";
    composer.autoReviewer = rolesCfg.reviewer.mode === "auto" && !!composer.reviewer;
    if (composer.autoWorker) composer.workers = {};
  }
  renderWorkerCards(); renderReviewerCards(); updateSummary();
  const p = rolesCfg && rolesCfg.planner;
  $("cPlan").textContent = p ? `✨ Improve with planner (${NAMES[p.agent]} · ${modelLabel(p.model)})` : "✨ Improve with planner";
  $("composer").showModal(); $("cTask").focus();
  scheduleAdvice({ ai: true });
}

function initComposer() {
  const box = $("cTemplates");
  for (const [name, text] of TEMPLATES) {
    const b = el("button", "tpl", name); b.type = "button";
    b.onclick = async () => {
      if ($("cTask").value.trim() && !await askDecision("Replace the current text with this template?")) return;
      $("cTask").value = text; $("cTask").focus(); scheduleAdvice();
    };
    box.append(b);
  }
  for (const b of $("cPerm").querySelectorAll("button")) {
    b.onclick = () => { composer.perm = b.dataset.v; for (const x of $("cPerm").children) x.classList.toggle("on", x === b); scheduleAdvice(); };
  }
  $("cRepo").onchange = async () => { $("cRepoCustom").hidden = $("cRepo").value !== "__custom"; prefillProject(); await loadBranches(); scheduleAdvice({ ai: true }); };
  $("cRepoCustom").onchange = async () => { prefillProject(); await loadBranches(); scheduleAdvice({ ai: true }); };
  $("cBase").onchange = () => scheduleAdvice();
  for (const id of ["cCheck", "cAutoMerge"]) $(id).oninput = updateSummary;
  for (const id of ["cRounds", "cTimeout", "cAutoFix"]) $(id).oninput = () => scheduleAdvice();
  $("cTask").oninput = () => scheduleAdvice({ ai: true });
  $("cTitle").oninput = () => scheduleAdvice();
  $("cClose").onclick = $("cCancel").onclick = () => $("composer").close();
  $("cTask").onkeydown = $("cForm").onkeydown = (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $("cForm").requestSubmit(); } };

  $("cPlan").onclick = async () => {
    const text = $("cTask").value.trim();
    if (!text) { toast("Write a rough request first"); return; }
    const btn = $("cPlan"); btn.disabled = true; $("cPlanInfo").textContent = "Planner is reading the repo…";
    try {
      const res = await post("/api/plan", { request: text, repo: repoValue() });
      composer.planUndo = text; composer.planner = res.planner;
      $("cTask").value = res.instructions;
      $("cUndoPlan").hidden = false; $("cPlanInfo").textContent = `Rewritten by ${res.planner}`;
      scheduleAdvice({ ai: true });
    } catch (e) { $("cPlanInfo").textContent = ""; toast(e.message); }
    finally { btn.disabled = false; }
  };
  $("cUndoPlan").onclick = () => {
    if (composer.planUndo != null) $("cTask").value = composer.planUndo;
    composer.planUndo = null; composer.planner = null; $("cUndoPlan").hidden = true; $("cPlanInfo").textContent = "";
    scheduleAdvice({ ai: true });
  };

  $("cForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const backlog = ev.submitter?.id === "cBacklog";
    const workers = Object.entries(composer.workers).map(([agent, w]) => ({ agent, model: w.model, effort: w.effort }));
    if (!workers.length && !composer.autoWorker) { $("cErr").textContent = "Pick at least one worker"; return; }
    if (!$("cTask").value.trim()) { $("cErr").textContent = "Describe the task"; return; }
    const btn = $("cStart"); btn.disabled = true; $("cBacklog").disabled = true; $("cErr").textContent = "";
    try {
      // Auto roles are omitted: the server fills them from roles and routes at start.
      const who = {};
      if (!composer.autoWorker) who.workers = workers;
      if (!composer.autoReviewer) Object.assign(who, { reviewer: composer.reviewer, reviewer_model: composer.reviewerOpts.model });
      const res = await post("/api/tasks", {
        title: $("cTitle").value.trim(), task: $("cTask").value, repo: repoValue(), base: $("cBase").value,
        ...who,
        objective_id: $("cObjective").value || null,
        backlog, estimate: $("cEstimate").value || null, target_date: $("cTargetDate").value || null,
        depends_on: $("cDependsOn").value.split(",").map(s => s.trim()).filter(Boolean),
        acceptance: $("cAcceptance").value.split("\n").map(s => s.trim()).filter(Boolean),
        advice: adviceSnapshot(),
        plan: composer.planUndo == null ? null : { original: composer.planUndo, planner: composer.planner, task: $("cTask").value },
        options: {
          permission: composer.perm, check_cmd: $("cCheck").value.trim(), auto_fix: $("cAutoFix").checked,
          max_rounds: Number($("cRounds").value) || 3, timeout_min: Number($("cTimeout").value) || 30,
          auto_merge: $("cAutoMerge").checked, reviewer_effort: composer.autoReviewer ? "" : composer.reviewerOpts.effort,
          planner: composer.planner, context: $("cContext").checked,
          mcp: [...document.querySelectorAll("#cAccess input[data-mcp]:checked")].map(i => i.dataset.mcp),
          secrets: [...document.querySelectorAll("#cAccess input[data-secret]:checked")].map(i => i.dataset.secret),
        },
      });
      $("composer").close();
      $("cTitle").value = ""; $("cTask").value = ""; composer.planUndo = null; composer.planner = null;
      for (const id of ["cEstimate", "cTargetDate", "cDependsOn", "cAcceptance"]) $(id).value = "";
      $("cUndoPlan").hidden = true; $("cPlanInfo").textContent = "";
      advice.local = advice.ai = advice.aiKey = null; renderAdvice();
      toast(backlog ? "Added to backlog" : res.ids.length > 1 ? `${res.ids.length} parallel runs started` : `Task ${res.id} started`);
      setView("tasks"); selected = res.id; tab = "logs";
      await refresh();
    } catch (e) { $("cErr").textContent = e.message; }
    finally { btn.disabled = false; $("cBacklog").disabled = false; updateSummary(); }
  };
}

/* ---------------- advisor ---------------- */
// Local hints refresh on every change (free). AI refines after a pause in typing,
// only when the task text, title or repo actually changed (a few tokens each time).
function adviceSnapshot() {
  const data = $("advAi").checked && advice.ai && advice.aiKey === aiKeyNow() ? advice.ai : advice.local;
  return data ? { ...data, items: (data.items || []).map(item => ({ ...item, applied: itemMatches(item) })) } : null;
}
const advice = { local: null, ai: null, aiKey: null, busy: false, pending: false, seq: 0, error: "" };
const FIELD_LABEL = {
  title: "Title", workers: "Worker", reviewer: "Reviewer", check_cmd: "Check command", permission: "Permissions",
  max_rounds: "Max rounds", timeout_min: "Time limit", auto_merge: "Auto-merge", use_planner: "Planner",
};
let localTimer = null, aiTimer = null, aiTimerAt = 0;
const aiTimerActive = () => Date.now() < aiTimerAt;

function currentSettings() {
  return {
    workers: Object.entries(composer.workers).map(([agent, w]) => ({ agent, model: w.model, effort: w.effort })),
    reviewer: composer.reviewer ? { agent: composer.reviewer, ...composer.reviewerOpts } : null,
    check_cmd: $("cCheck").value.trim(), permission: composer.perm,
    max_rounds: Number($("cRounds").value), timeout_min: Number($("cTimeout").value),
    auto_merge: $("cAutoMerge").checked, base: $("cBase").value,
  };
}
// The title is not part of the key: applying the advisor's own title must not invalidate its advice.
const aiKeyNow = () => JSON.stringify([$("cTask").value.trim().replace(/\s+/g, " "), repoValue()]);

function scheduleAdvice({ ai = false } = {}) {
  clearTimeout(localTimer);
  localTimer = setTimeout(runLocalAdvice, 250);
  if (ai && $("advAi").checked) {
    clearTimeout(aiTimer);
    aiTimer = setTimeout(runAiAdvice, 2500); aiTimerAt = Date.now() + 2600;
  }
}

async function runLocalAdvice() {
  const task = $("cTask").value;
  if (task.trim().length < 8) { advice.local = null; renderAdvice(); return; }
  try {
    advice.local = await post("/api/advise", { task, title: $("cTitle").value, repo: repoValue(), current: currentSettings() });
    advice.error = "";
  } catch (e) { advice.error = e.message; }
  renderAdvice();
}

async function thinkHarder() {
  const task = $("cTask").value.trim();
  if (task.length < 8 || advice.busy) return;
  advice.busy = true; const mine = ++advice.seq; renderAdvice();
  try {
    const res = await post("/api/advise", { mode: "ai", think_harder: true, task, title: $("cTitle").value, repo: repoValue(), current: currentSettings() });
    if (mine === advice.seq) { advice.ai = res; advice.aiKey = aiKeyNow(); advice.error = res.ai_error || ""; }
  } catch (e) { advice.error = e.message; }
  finally { advice.busy = false; renderAdvice(); }
}

async function runAiAdvice() {
  const task = $("cTask").value.trim();
  if (task.length < 30 || !$("advAi").checked) return;
  const key = aiKeyNow();
  if (key === advice.aiKey && advice.ai) return;          // nothing new to ask
  if (advice.busy) { advice.pending = true; return; }     // re-run once the current call ends
  advice.busy = true; const mine = ++advice.seq; renderAdvice();
  try {
    const res = await post("/api/advise", { mode: "ai", task, title: $("cTitle").value, repo: repoValue(), current: currentSettings() });
    if (mine === advice.seq) { advice.ai = res; advice.aiKey = key; advice.error = res.ai_error || ""; }
  } catch (e) { advice.error = e.message; }
  finally {
    advice.busy = false; renderAdvice();
    if (advice.pending) { advice.pending = false; if (aiKeyNow() !== advice.aiKey) runAiAdvice(); }
  }
}

function itemMatches(item) {
  const cur = currentSettings();
  switch (item.field) {
    case "title": return $("cTitle").value.trim() === item.value;
    case "workers": {
      const want = (item.value || []).map(w => `${w.agent}:${w.model || ""}:${w.effort || ""}`).sort().join();
      return cur.workers.map(w => `${w.agent}:${w.model || ""}:${w.effort || ""}`).sort().join() === want;
    }
    case "reviewer":
      return item.value ? !!cur.reviewer && cur.reviewer.agent === item.value.agent && (cur.reviewer.model || "") === (item.value.model || "")
                        : !cur.reviewer;
    case "check_cmd": return cur.check_cmd === item.value;
    case "permission": return cur.permission === item.value;
    case "max_rounds": return cur.max_rounds === item.value;
    case "timeout_min": return cur.timeout_min === item.value;
    case "auto_merge": return cur.auto_merge === item.value;
    case "use_planner": return !item.value || !!composer.planner;
  }
  return false;
}

function applyItem(item, { quiet = false } = {}) {
  const v = item.value;
  switch (item.field) {
    case "title": $("cTitle").value = v; break;
    case "workers":
      composer.autoWorker = false; composer.workers = {};
      for (const w of v || []) if (usable(w.agent)) composer.workers[w.agent] = { model: w.model || "", effort: w.effort || "" };
      renderWorkerCards(); break;
    case "reviewer":
      composer.autoReviewer = false; composer.reviewer = v && usable(v.agent) ? v.agent : "";
      composer.reviewerOpts = { model: (v && v.model) || "", effort: (v && v.effort) || "" };
      renderReviewerCards(); break;
    case "check_cmd": $("cCheck").value = v || ""; break;
    case "permission":
      composer.perm = v; for (const b of $("cPerm").children) b.classList.toggle("on", b.dataset.v === v); break;
    case "max_rounds": $("cRounds").value = v; $("cAdv").open = true; break;
    case "timeout_min": $("cTimeout").value = v; $("cAdv").open = true; break;
    case "auto_merge": $("cAutoMerge").checked = !!v; $("cAdv").open = true; break;
    case "use_planner": if (v && !quiet) $("cPlan").click(); break;  // costs a planner run: only on an explicit click
  }
  updateSummary(); renderAdvice();
}

function renderAdvice() {
  const aiOn = $("advAi").checked;
  const fresh = aiOn && advice.ai && advice.aiKey === aiKeyNow();
  // Keep showing the last AI advice (marked as updating) instead of flipping back to rules.
  const showAi = aiOn && advice.ai && (fresh || advice.busy || advice.pending || aiTimerActive());
  const data = showAi ? advice.ai : advice.local;
  const status = $("advStatus"); status.classList.toggle("busy", advice.busy);
  if (advice.busy) status.textContent = advice.ai ? "AI is updating for your latest edits…" : "AI is reviewing your task…";
  else if (advice.error) status.textContent = advice.error;
  else if (fresh) status.textContent = `AI · ${advice.ai.advisor}${advice.ai.cached ? " · cached" : ` · ${advice.ai.seconds}s`}`;
  else if (showAi) status.textContent = "AI advice for your previous text · updating after you pause";
  else if (data) status.textContent = $("advAi").checked ? "Instant hints · AI refines when you pause typing" : "Instant hints (AI off)";
  else status.textContent = "Start typing the task to get recommendations.";

  const list = $("advList"); list.replaceChildren();
  const notes = $("advNotes"); notes.replaceChildren();
  $("advApplyAll").disabled = !data;
  if (!data) return;

  const type = el("span", "pill s-idle adv-type", `${data.task_type} · ${data.complexity}`);
  status.append(" ", type);
  if (aiOn && !advice.busy) {
    const harder = el("button", "btn sm ghost", "Think harder"); harder.type = "button";
    harder.title = "Ask the advisor again with a stronger model";
    harder.onclick = thinkHarder; status.append(" ", harder);
  }
  for (const item of data.items) {
    const same = itemMatches(item);
    const row = el("div", "adv-item" + (same ? "" : " differs"));
    const left = el("div");
    const f = el("div", "f", FIELD_LABEL[item.field] || item.field);
    if (item.ai) f.append(el("span", "ai-tag", "AI"));
    left.append(f, el("div", "v", item.label));
    row.append(left);
    if (same) row.append(el("span", "ok", "✓ applied"));
    else {
      const b = el("button", "btn sm", item.field === "use_planner" && item.value ? "Run planner" : "Apply");
      b.type = "button"; b.onclick = () => applyItem(item);
      row.append(b);
    }
    if (item.reason) row.append(el("div", "r", item.reason));
    list.append(row);
  }
  const box = (cls, title, lines) => {
    if (!lines || !lines.length) return;
    const n = el("div", "adv-note " + cls); n.append(el("b", null, title));
    const ul = el("ul"); for (const l of lines) ul.append(el("li", null, l)); n.append(ul); notes.append(n);
  };
  const warnings = [...new Set([...(advice.local ? advice.local.warnings : []), ...(showAi ? advice.ai.warnings : [])])];
  box("warn", "⚠ Warnings", warnings);
  if (showAi) box("q", "❓ Worth adding to the task", advice.ai.questions);
}

$("advApplyAll").onclick = () => {
  const data = $("advAi").checked && advice.ai ? advice.ai : advice.local;
  if (!data) return;
  for (const item of data.items) if (!itemMatches(item)) applyItem(item, { quiet: true });
  toast("Applied the advisor's settings (planner not run: use its button)");
};
try { $("advAi").checked = localStorage.getItem("nexo.advisorAi") !== "off"; } catch (e) { $("advAi").checked = true; }
$("advAi").onchange = () => {
  try { localStorage.setItem("nexo.advisorAi", $("advAi").checked ? "on" : "off"); } catch (e) {}
  if ($("advAi").checked) scheduleAdvice({ ai: true }); else renderAdvice();
};
