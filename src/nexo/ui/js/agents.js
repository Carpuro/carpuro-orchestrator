/* ---------------- header agents ---------------- */
// Short usage label for an agent chip: highest window %, or "limit" while rate-limited.
function usageShort(name) {
  const st = typeof usageData !== "undefined" && usageData && usageData.agents ? usageData.agents[name] : null;
  if (!st) return { text: "", level: "", detail: "" };
  if (st.level === "limited") return { text: "limit", level: "limited", detail: "usage limit reached" };
  const windows = (st.windows || []).filter(w => typeof w.used === "number");
  if (!windows.length) return { text: "", level: "", detail: "usage not reported" };
  const top = windows.reduce((m, w) => (w.used > m.used ? w : m));
  return { text: `${Math.round(top.used)}%`, level: st.level || "",
           detail: windows.map(w => `${w.name} ${Math.round(w.used)}%`).join(", ") };
}

const AGENT_ORDER_KEY = "nexo.agentOrder";
let draggingAgent = null, suppressAgentClick = false;

function orderAgents(names, saved) {
  const list = Array.isArray(names) ? [...names] : [];
  if (!Array.isArray(saved) || !saved.length) return list;
  const known = new Set(list), seen = new Set(), ordered = [];
  for (const name of saved) {
    if (known.has(name) && !seen.has(name)) { ordered.push(name); seen.add(name); }
  }
  for (const name of list) {
    if (!seen.has(name)) ordered.push(name);
  }
  return ordered;
}

function loadAgentOrder() {
  try {
    const raw = localStorage.getItem(AGENT_ORDER_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return Array.isArray(parsed) ? parsed : [];
  } catch { return []; }
}

function saveAgentOrder(order) {
  try { localStorage.setItem(AGENT_ORDER_KEY, JSON.stringify(order)); } catch {}
}

const reducedMotion = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
let agentDrag = null;

// FLIP: run mutate() (a DOM reorder) and animate every card from its old spot to its new one.
function flipCards(box, mutate) {
  const cards = [...box.children];
  const before = new Map(cards.map(c => [c, c.getBoundingClientRect()]));
  mutate();
  if (reducedMotion()) return;
  const moved = [];
  for (const c of cards) {
    const a = before.get(c), r = c.getBoundingClientRect();
    const dx = a.left - r.left, dy = a.top - r.top;
    if (!dx && !dy) continue;
    c.style.transition = "none"; c.style.transform = `translate(${dx}px, ${dy}px)`; moved.push(c);
  }
  if (!moved.length) return;
  box.offsetWidth; // force reflow so the start position is committed
  for (const c of moved) { c.style.transition = "transform 150ms ease"; c.style.transform = ""; }
  setTimeout(() => { for (const c of moved) { c.style.transition = ""; c.style.transform = ""; } }, 190);
}

function startAgentPointer(e, b, box, name, options = {}) {
  if (e.button !== 0 || e.target.closest("a")) return;
  const selector = options.selector || ".agent[data-agent]";
  const originalNext = b.nextSibling;
  const rect = b.getBoundingClientRect();
  const st = agentDrag = { name, b, box, x0: e.clientX, y0: e.clientY, id: e.pointerId, active: false, clone: null,
    offX: e.clientX - rect.left, offY: e.clientY - rect.top, w: rect.width, h: rect.height };
  const place = (x, y, tilt) => {
    st.clone.style.transform = `translate(${x - st.offX}px, ${y - st.offY}px)` + (tilt && !reducedMotion() ? " rotate(3deg) scale(1.03)" : "");
  };
  const begin = (ev) => {
    st.active = true; suppressAgentClick = true;
    st.clone = b.cloneNode(true); st.clone.classList.add("agent-clone"); st.clone.removeAttribute("title");
    st.clone.style.width = st.w + "px"; st.clone.style.height = st.h + "px";
    st.clone.setAttribute("aria-hidden", "true");
    document.body.append(st.clone); document.body.classList.add("agent-dragging");
    b.classList.add("placeholder"); place(ev.clientX, ev.clientY, true);
  };
  const move = (ev) => {
    if (ev.pointerId !== st.id) return;
    if (!st.active) {
      if (Math.hypot(ev.clientX - st.x0, ev.clientY - st.y0) < 5) return;
      begin(ev);
    }
    ev.preventDefault();
    place(ev.clientX, ev.clientY, true);
    const over = [...box.querySelectorAll(selector)].find(c => {
      if (c === b) return false;
      const r = c.getBoundingClientRect();
      return ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom;
    });
    if (!over) return;
    const kids = [...box.children];
    const after = kids.indexOf(b) < kids.indexOf(over);
    flipCards(box, () => box.insertBefore(b, after ? over.nextSibling : over));
  };
  const finish = (ev, cancel) => {
    if (ev && ev.pointerId !== st.id) return;
    document.removeEventListener("pointermove", move);
    document.removeEventListener("pointerup", up);
    document.removeEventListener("pointercancel", cancelUp);
    document.removeEventListener("keydown", esc);
    setTimeout(() => { suppressAgentClick = false; }, 0);
    if (!st.active) { agentDrag = null; return; }
    document.body.classList.remove("agent-dragging");
    if (cancel) box.insertBefore(b, originalNext);
    if (!cancel && !options.onDrop) saveAgentOrder([...box.querySelectorAll(selector)].map(c => c.dataset.agent));
    const done = () => {
      agentDrag = null;
      st.clone.remove(); b.classList.remove("placeholder");
      if (!cancel && options.onDrop) options.onDrop();
      if (cancel && options.onCancel) options.onCancel();
      if (renderAgents.pending || (cancel && !options.onDrop)) { renderAgents.pending = false; renderAgents(); }
    };
    if (reducedMotion() || cancel) { done(); return; }
    const r = b.getBoundingClientRect();
    st.clone.style.transition = "transform 150ms ease, box-shadow 150ms ease";
    st.clone.style.transform = `translate(${r.left}px, ${r.top}px)`;
    st.clone.style.boxShadow = "none";
    setTimeout(done, 170);
  };
  const up = (ev) => finish(ev, false);
  const cancelUp = (ev) => finish(ev, true);
  const esc = (ev) => { if (ev.key === "Escape" && st.active) finish(null, true); };
  document.addEventListener("pointermove", move, { passive: false });
  document.addEventListener("pointerup", up);
  document.addEventListener("pointercancel", cancelUp);
  document.addEventListener("keydown", esc);
}

function renderAgents(focusName) {
  if (agentDrag && agentDrag.active) { renderAgents.pending = true; return; }
  const box = $("agents"); box.replaceChildren();
  const ordered = orderAgents(AGENTS, loadAgentOrder());
  for (const name of ordered) {
    const a = agentInfo[name];
    const b = el("button", "agent");
    b.dataset.agent = name;
    b.draggable = false;
    b.ondragstart = (e) => e.preventDefault();
    if (LOGOS[name]) {
      const mark = el("img", "agent-watermark"); mark.src = LOGOS[name]; mark.alt = ""; mark.draggable = false;
      mark.setAttribute("aria-hidden", "true"); b.append(mark);
    }
    const top = el("span", "agent-top"), txt = el("span");
    const status = el("span", "st"); status.append(el("span", "dot a-" + agentState(a)), STATE_TEXT[agentState(a)]);
    txt.append(el("span", "nm", NAMES[name]), status);
    const arrow = el("span", "agent-chevron", "›"); arrow.setAttribute("aria-hidden", "true");
    top.append(logo(name, "md"), txt, arrow);
    b.append(top, usageBars(name));
    b.title = a && a.auth_detail ? a.auth_detail : "";
    b.onclick = () => {
      if (suppressAgentClick) return;
      openAgent = name; agTab = "overview"; agDraft = {}; agNote = {}; openAgentDialog();
    };
    b.onpointerdown = (e) => startAgentPointer(e, b, box, name);
    b.onkeydown = (e) => {
      if (!e.altKey || (e.key !== "ArrowLeft" && e.key !== "ArrowRight")) return;
      e.preventDefault();
      const i = ordered.indexOf(name), j = i + (e.key === "ArrowLeft" ? -1 : 1);
      if (i < 0 || j < 0 || j >= ordered.length) return;
      const next = [...ordered];
      [next[i], next[j]] = [next[j], next[i]];
      saveAgentOrder(next);
      renderAgents(name);
    };
    box.append(b);
    if (typeof focusName === "string" && name === focusName) b.focus();
  }
  const add = el("button", "agent add"); add.append(el("span", "agent-add-icon", "+"), el("span", "agent-add-label", "Add agent"));
  add.title = "Add another coding agent (Gemini, Copilot, Qwen, opencode…)";
  add.onclick = openAddAgent; box.append(add);
  if (openAgent && $("agentDlg").open) renderAgentDialog();
  // Re-render composer cards only when an agent's state really changed, so an
  // open model dropdown is not closed by the 3 s refresh.
  const sig = AGENTS.map(n => agentState(agentInfo[n])).join();
  if ($("composer").open && sig !== renderAgents.sig) { renderWorkerCards(); renderReviewerCards(); }
  renderAgents.sig = sig;
  if (typeof refreshChatPicker === "function" && typeof chatOpen !== "undefined" && chatOpen) refreshChatPicker();
}

function fmtTime(iso) { return iso ? `${new Date(iso).toLocaleString()} (${ago(iso)})` : "never"; }
function windowLabel(name) {
  const raw = String(name || "").trim();
  let pool = "", rest = raw;
  const m = /^(Gemini|Claude\/GPT)\s+(.+)$/i.exec(raw);
  if (m) {
    pool = /^gemini$/i.test(m[1]) ? "Gemini" : "Claude/GPT";
    rest = m[2].trim();
  }
  const low = rest.toLowerCase();
  const span = low === "5-hour" || low === "5-hour window" ? "5-hour"
    : low === "weekly" ? "Weekly"
    : rest;
  return { span, pool };
}
function usageBars(name) {
  const st = usageData && usageData.agents ? usageData.agents[name] : null;
  const stale = !!(st && st.as_of && Date.now() - Date.parse(st.as_of) > 30 * 60000);
  const box = el("div", "usage " + (st ? st.level : "unknown") + (stale ? " stale" : ""));
  const windows = st && Array.isArray(st.windows) ? st.windows : [];
  const parsed = windows.map(w => ({ w, ...windowLabel(w.name) }));
  const pooled = parsed.some(p => p.pool);
  if (pooled) box.className = box.className + " pooled";
  if (st) {
    box.title = `${st.source || "No usage source"} · updated ${fmtTime(st.as_of)}`;
  }
  const reserveAt = usageData && usageData.policy ? 100 - usageData.policy.reserve_percent : 80;
  for (const span of ["5-hour", "Weekly"]) {
    const entries = parsed.filter(x => x.span === span);
    const p = entries[0];
    const w = p ? p.w : null;
    const hasVal = !!(w && typeof w.used === "number");
    const line = el("div", "usage-row");
    const lbl = el("span", "usage-label", span);
    const value = pooled ? ["Gemini", "Claude/GPT"].map(pool => {
      const entry = entries.find(x => x.pool === pool);
      return `${pool} ${entry && typeof entry.w.used === "number" ? entry.w.used + "%" : "—"}`;
    }).join(" · ") : hasVal ? `${w.used}%` : "—";
    line.append(lbl, el("span", "usage-value" + (hasVal ? "" : " muted"), value));
    line.title = entries.map(x => `${x.pool} ${x.w.expired ? "reset (0%)" : "resets " + fmtTime(x.w.resets_at)}`).join(" · ");
    const bar = el("div", "progress"), fill = el("i");
    if (hasVal) {
      fill.style.background = w.used >= 100 ? "var(--bad)" : w.used >= reserveAt ? "var(--warn)" : "var(--accent)";
      fill.style.width = `${Math.max(0, Math.min(100, w.used))}%`;
    } else {
      fill.style.width = "0%";
    }
    if (pooled) {
      for (const pool of ["Gemini", "Claude/GPT"]) {
        const entry = entries.find(x => x.pool === pool), segment = el("i");
        const used = entry && typeof entry.w.used === "number" ? entry.w.used : 0;
        segment.style.width = `${Math.max(0, Math.min(100, used)) / 2}%`;
        segment.style.background = used >= reserveAt ? "var(--warn)" : "var(--accent)";
        bar.append(segment);
      }
    } else bar.append(fill);
    box.append(line, bar);
  }
  let noteText = "", noteCls = "usage-note";
  if (!st) {
    noteText = "Usage unavailable";
  } else if (st.level === "limited") {
    noteText = `Limit reached · retry ${fmtTime(st.limited && st.limited.until)}`;
    noteCls = "usage-note danger";
  } else if (["reserve", "conserve"].includes(st.level)) {
    const top = [...parsed].sort((a, b) => b.w.used - a.w.used)[0];
    noteText = pooled && top ? `${top.pool} pool ${st.level === "reserve" ? "in reserve" : "conserving"}${top.w.resets_at ? " until " + new Date(top.w.resets_at).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) : ""}`
      : st.used >= 100 ? "Window fully used" : st.level === "reserve" ? "Personal reserve reached" : "Conserving usage";
    noteCls = "usage-note " + (st.used >= 100 ? "danger" : "warning");
  } else if (!windows.length) {
    noteText = `not reported · ${st.runs_today || 0} runs today`;
  }
  const note = el("div", noteCls, noteText);
  if (noteText) note.title = noteText;
  box.append(note);
  const age = st && st.as_of ? Math.max(0, Math.floor((Date.now() - Date.parse(st.as_of)) / 60000)) : null;
  box.append(el("div", "usage-age", age == null ? "No reading yet" : `updated ${age}m ago${stale ? " · " + new Date(st.as_of).toLocaleString() : ""}`));
  return box;
}

let usagePending = null;
async function loadUsage(force = false) {
  if (document.hidden || (!force && Date.now() - usageLoaded < 60000)) return;
  if (usagePending) return usagePending;
  usagePending = api("/api/usage", { timeout: 30000 }).then(data => {
    usageData = data; usageLoaded = Date.now(); renderAgents();
  }).finally(() => usagePending = null);
  return usagePending;
}
const yesNo = (v) => v === true ? "✓ yes" : v === false ? "✗ no" : "unknown";

// "resets in 3h 12m" from an ISO timestamp (pure; `now` is ms or Date).
function resetCountdown(iso, now) {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return "";
  const n = now == null ? Date.now() : new Date(now).getTime();
  const mins = Math.floor((t - n) / 60000);
  if (mins < 0) return "reset due";
  if (mins < 1) return "resets in <1m";
  const d = Math.floor(mins / 1440), h = Math.floor((mins % 1440) / 60), m = mins % 60;
  if (d) return `resets in ${d}d ${h}h`;
  if (h) return `resets in ${h}h ${m}m`;
  return `resets in ${m}m`;
}

// Counts, success rate, average worker time and the last 10 tasks of the tasks this agent worked on.
function agentActivity(name, taskList, now) {
  const mine = (Array.isArray(taskList) ? taskList : []).filter(t => t && t.agent === name);
  const day = new Date(now == null ? Date.now() : now).toDateString();
  const isRunning = (t) => !!t.running || /^(queued|working|checking|reviewing|approve…|reject…|revise…)/.test(t.status || "");
  const OK = new Set(["merged", "awaiting_approval", "approved"]), BAD = new Set(["failed", "error", "merge_failed", "rejected"]);
  const ok = mine.filter(t => OK.has(t.status)).length, bad = mine.filter(t => BAD.has(t.status)).length;
  const secs = mine.map(t => Number(t.worker_seconds)).filter(s => s > 0);
  const stamp = (t) => new Date(t.created_at || t.updated_at || 0).getTime() || 0;
  return {
    total: mine.length,
    running: mine.filter(isRunning),
    today: mine.filter(t => t.created_at && new Date(t.created_at).toDateString() === day).length,
    succeeded: ok, failed: bad,
    successRate: ok + bad ? ok / (ok + bad) : null,
    avgSeconds: secs.length ? secs.reduce((s, x) => s + x, 0) / secs.length : null,
    last: [...mine].sort((x, y) => stamp(y) - stamp(x)).slice(0, 10),
    reviewed: (Array.isArray(taskList) ? taskList : []).filter(t => t && t.reviewer === name).length,
  };
}

let agTab = "overview", agDraft = {}, agNote = {};
const AG_TABS = [["overview", "Overview"], ["activity", "Activity"], ["models", "Models & roles"], ["settings", "Settings"]];

async function openAgentDialog() {
  renderAgentDialog();
  if (!$("agentDlg").open) $("agentDlg").showModal();
  loadUsage(true).catch(() => {});
  try {
    const [r, b] = await Promise.all([api("/api/roles"), board ? Promise.resolve(board) : api("/api/scoreboard").catch(() => null)]);
    rolesCfg = r; if (b) board = b;
    if (!Object.keys(models).length) models = await api("/api/models").catch(() => models);
    if (openAgent && $("agentDlg").open) renderAgentDialog();
  } catch (e) {}
}

function agStat(value, text) { const s = el("div", "ag-stat"); s.append(el("b", null, value), el("span", null, text)); return s; }
function agSection(title, ...kids) { const s = el("div", "ag-sec"); s.append(el("h4", null, title), ...kids); return s; }

function agOverview(name, a) {
  const root = el("div");
  const st = usageData && usageData.agents ? usageData.agents[name] : null;
  const facts = el("dl", "facts"); const row = (k, v) => facts.append(el("dt", null, k), el("dd", null, v ?? "—"));
  row("Status", STATE_TEXT[agentState(a)]);
  row("Installed", a.installed ? "✓ yes" : "✗ not on PATH");
  row("Signed in", yesNo(a.signed_in) + (a.auth_detail ? ` · ${a.auth_detail}` : ""));
  row("Live test", a.verified_at ? `${a.verified ? "✓ passed" : "✗ failed"} · ${fmtTime(a.verified_at)}` : "not run yet");
  if (a.verify_detail) row("Test output", a.verify_detail);
  root.append(agSection("Status", facts));
  const wins = el("div", st && st.as_of && Date.now() - Date.parse(st.as_of) > 30 * 60000 ? "usage stale" : "usage");
  const reserveAt = usageData && usageData.policy ? 100 - usageData.policy.reserve_percent : 80;
  const list = st && Array.isArray(st.windows) ? st.windows : [];
  const pools = [...new Set(list.map(w => windowLabel(w.name).pool))];
  for (const pool of pools.length ? pools : [""]) {
    if (pool && pools.length > 1) wins.append(el("div", "small", pool));
    for (const w of list.filter(x => windowLabel(x.name).pool === pool)) {
      const { span } = windowLabel(w.name), has = typeof w.used === "number";
      const box = el("div", "ag-win"), line = el("div", "usage-row");
      line.append(el("span", null, span), el("b", null, has ? `${w.used}%` : "—"));
      const bar = el("div", "progress"), fill = el("i");
      fill.style.width = has ? `${Math.max(0, Math.min(100, w.used))}%` : "0%";
      fill.style.background = has && w.used >= 100 ? "var(--bad)" : has && w.used >= reserveAt ? "var(--warn)" : "var(--accent)";
      bar.append(fill);
      const cd = w.expired ? "reset (0%)" : resetCountdown(w.resets_at);
      box.append(line, bar, el("small", null, cd || "reset time not reported"));
      wins.append(box);
    }
  }
  if (!list.length) wins.append(el("div", "small", st ? `Usage not reported · ${st.runs_today || 0} runs today` : "Usage unavailable"));
  if (st && st.level === "limited") wins.append(el("div", "hint", `Limit reached · retry ${fmtTime(st.limited && st.limited.until)}`));
  root.append(agSection("Subscription usage", wins));
  if (st && st.as_of) root.append(el("p", "small", `Updated ${fmtTime(st.as_of)}${st.source ? ` · ${st.source}` : ""}`));
  return root;
}

function agActivity(name) {
  const root = el("div");
  const act = agentActivity(name, tasks);
  const extra = (typeof workItems !== "undefined" ? workItems : []).filter(w => w && w.agent === name && /^(working|reviewing|checking|queued|editing|starting)/.test(String(w.state || w.status || "")));
  const stats = el("div", "ag-stats");
  stats.append(agStat(act.running.length + extra.length, "running now"), agStat(act.today, "runs today"), agStat(act.total, "tasks total"),
    agStat(act.successRate == null ? "—" : pct(act.successRate), "success rate"),
    agStat(act.avgSeconds ? dur(act.avgSeconds) : "—", "avg worker time"));
  root.append(stats);
  const scores = [];
  for (const role of ["worker", "reviewer"]) {
    const best = ((board && board[role]) || []).filter(c => c.agent === name).sort((x, y) => y.score - x.score)[0];
    if (best) scores.push(`${role[0].toUpperCase() + role.slice(1)} score ${best.score}${best.model ? ` (${modelLabel(best.model)})` : ""}`);
  }
  root.append(agSection("Scoreboard", el("div", "small", scores.length ? scores.join(" · ") : "No score yet") ));
  if (act.running.length || extra.length) {
    const list = el("div", "ag-list");
    for (const t of act.running) { const r = el("div"); r.append(el("span", "pill " + statusClass(t), label(t.status)), el("span", "ttl", t.title || firstLine(t.task) || t.id)); list.append(r); }
    for (const w of extra) { const r = el("div"); r.append(el("span", "pill s-run pulse", String(w.state || w.status)), el("span", "ttl", w.title || w.branch || w.id)); list.append(r); }
    root.append(agSection("Running now", list));
  }
  const list = el("div", "ag-list");
  for (const t of act.last) {
    const r = el("div");
    r.append(el("span", "pill " + statusClass(t), label(t.status)), el("span", "ttl", t.title || firstLine(t.task) || t.id),
      el("small", null, `${t.rounds || 0} round${t.rounds === 1 ? "" : "s"} · ${ago(t.created_at)}`));
    list.append(r);
  }
  if (!act.last.length) list.append(el("div", "small", "No tasks for this agent yet"));
  root.append(agSection("Last 10 tasks", list));
  if (act.reviewed) root.append(el("p", "small", `Reviewed ${act.reviewed} task${act.reviewed === 1 ? "" : "s"}.`));
  return root;
}

function agModels(name) {
  const root = el("div"), m = models[name] || { models: [], efforts: [] };
  root.append(agSection("Models", el("div", "small", m.models.length ? m.models.map(modelLabel).join(", ") : "agent default")));
  const roles = rolesCfg ? ["advisor", "planner", "worker", "reviewer"].filter(r => rolesCfg[r] && rolesCfg[r].agent === name) : [];
  root.append(agSection("Roles using this agent", el("div", "small", roles.length ? roles.map(r => `${ROLE_INFO[r][1]} (${modelLabel(rolesCfg[r].model)}${rolesCfg[r].effort ? ", " + rolesCfg[r].effort : ""})`).join(" · ") : "None")));
  const sec = el("div", "ag-sec"); sec.append(el("h4", null, "Set default"));
  for (const role of ["worker", "reviewer"]) {
    const d = agDraft[role] = agDraft[role] || { model: (rolesCfg && rolesCfg[role] && rolesCfg[role].agent === name ? rolesCfg[role].model : "") || "", effort: "" };
    const line = el("div", "ag-role");
    const ms = el("select"); ms.append(new Option("Default model", ""));
    for (const x of m.models) ms.append(new Option(modelLabel(x), x));
    ms.value = d.model; ms.onchange = () => { d.model = ms.value; };
    const es = effortSelect(name, d.effort, v => { d.effort = v; });
    const btn = el("button", "btn sm primary", `Use as ${role}`);
    const note = el("span", "small", agNote[role] || "");
    btn.onclick = async () => {
      btn.disabled = true;
      try { rolesCfg = await post("/api/roles", { role, agent: name, model: d.model, effort: d.effort }); agNote[role] = `✓ ${NAMES[name]} is now the ${role}`; }
      catch (e) { agNote[role] = `✗ ${e.message}`; }
      renderAgentDialog();
    };
    line.append(ms, es, btn, note); sec.append(line);
  }
  root.append(sec);
  return root;
}

function agSettings(name, a) {
  const root = el("div");
  const facts = el("dl", "facts"); const row = (k, v) => facts.append(el("dt", null, k), el("dd", null, v ?? "—"));
  const m = models[name] || {}, info = catalog[name];
  const h = typeof libraryHarnesses !== "undefined" ? libraryHarnesses[name] : null;
  row("Permission mode", m.permissions ? "Selectable per task: edit files only, or edit + run commands" : "Fixed by the harness (edit files only)");
  if (h && h.restrictions) row("Harness", h.restrictions);
  const mcp = info && info.mcp != null ? info.mcp : a.mcp;
  row("MCP support", mcp ? (typeof mcp === "string" ? mcp : "✓ yes") : "no / unknown");
  row("Version", a.version);
  row("Path", a.path);
  row("Last checked", fmtTime(a.checked_at));
  if (info && !info.builtin) {
    const spec = info.spec || {};
    row("Worker command", (spec.worker || []).join(" ")); row("Prompt via", spec.prompt_via);
  }
  root.append(facts);
  const hint = el("div", "ag-sec"); 
  if (a.state === "signed_out" || a.state === "unverified") {
    hint.append(el("div", a.state === "signed_out" ? "hint" : "small",
      a.state === "signed_out" ? `Signed out. ${a.login_hint}, then press Test now.` : `No status command for this agent. Press Test now to confirm the login.`));
  }
  if (info && !info.builtin) {
    const edit = el("button", "btn sm", "Edit configuration");
    edit.onclick = () => { $("agentDlg").close(); openAgent = null; openAddAgent(name); };
    const rm = el("button", "btn sm bad", "Remove this agent");
    rm.onclick = async () => {
      if (!await askDecision(`Remove ${NAMES[name]} from Nexo? (The CLI itself is not uninstalled.)`)) return;
      try { await post(`/api/custom-agents/${name}/delete`); $("agentDlg").close(); openAgent = null; await loadCatalog(); toast("Agent removed"); }
      catch (e) { toast(e.message); }
    };
    hint.append(edit, " ", rm);
  }
  root.append(hint);
  return root;
}

function renderAgentDialog() {
  const name = openAgent, a = agentInfo[name] || {};
  const body = $("agBody");
  // The 3 s refresh must not wipe a select/button the user is working with.
  if (body.contains(document.activeElement) && /^(SELECT|INPUT)$/.test(document.activeElement.tagName) && body.dataset.tab === agTab && body.dataset.agent === name) return;
  const head = $("agHead"); head.replaceChildren();
  const t = el("div"); const h = el("h3", null, NAMES[name]); h.id = "agTitle";
  t.append(h, el("span", "pill " + {
    ready: "s-ok", signed_in: "s-ok", unverified: "s-wait", signed_out: "s-bad", missing: "s-idle", verifying: "s-run pulse",
  }[agentState(a)], STATE_TEXT[agentState(a)]));
  head.append(logo(name, "lg"), t);
  const tabsBox = $("agTabs"); tabsBox.replaceChildren();
  for (const [id, text] of AG_TABS) {
    const b = el("button", "tab" + (id === agTab ? " on" : ""), text); b.type = "button";
    b.setAttribute("role", "tab"); b.setAttribute("aria-selected", id === agTab ? "true" : "false");
    b.onclick = () => { agTab = id; renderAgentDialog(); };
    tabsBox.append(b);
  }
  body.dataset.tab = agTab; body.dataset.agent = name;
  body.replaceChildren(agTab === "activity" ? agActivity(name) : agTab === "models" ? agModels(name)
    : agTab === "settings" ? agSettings(name, a) : agOverview(name, a));
  $("agTest").disabled = !!a.verifying || !a.installed;
}

let catalog = {};
async function loadCatalog() {
  try {
    const list = await api("/api/catalog");
    catalog = Object.fromEntries(list.map(c => [c.name, c]));
    AGENTS.splice(0, AGENTS.length, ...list.map(c => c.name));
    for (const c of list) { NAMES[c.name] = c.display; if (c.logo) LOGOS[c.name] = c.logo; else delete LOGOS[c.name]; }
    models = await api("/api/models").catch(() => models);
    renderAgents.sig = null; await loadAgents();
  } catch (e) {}
}

/* Agent setup is implemented in interface.js. */

async function loadAgents() {
  const list = await api("/api/agents");
  agentInfo = Object.fromEntries(list.map(a => [a.name, a]));
  renderAgents();
  loadUsage().catch(() => {});
}

$("agClose").onclick = () => { $("agentDlg").close(); openAgent = null; };
$("agTest").onclick = async () => {
  try { await post(`/api/agents/${openAgent}/verify`); toast(`Testing ${NAMES[openAgent]}…`); await loadAgents(); }
  catch (e) { toast(e.message); }
};
$("agRecheck").onclick = async () => {
  $("agRecheck").disabled = true;
  try {
    const list = await post("/api/agents/refresh");
    agentInfo = Object.fromEntries(list.map(a => [a.name, a])); renderAgents(); toast("Agents re-checked");
  } catch (e) { toast(e.message); }
  finally { $("agRecheck").disabled = false; }
};
