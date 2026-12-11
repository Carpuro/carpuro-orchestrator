/* ---------------- models view ---------------- */
const ROLE_INFO = {
  advisor: ["🧠", "Advisor", "Recommends settings while you write a task. Auto uses the fastest model with ok quota; “Think harder” escalates."],
  planner: ["🧭", "Planner", "Turns your rough request into precise instructions. Scored by the success of the tasks it planned."],
  worker: ["🛠️", "Worker", "Writes the code. Score = 60% success + 25% first-try + 15% speed (plus hidden-test benchmark)."],
  reviewer: ["🔍", "Reviewer", "Checks the diff. Score = how often its verdict matched the final outcome and the checks."],
};

const AUTO_ROLES = ["advisor", "worker", "reviewer"];
let routePreview = {};

async function loadBoard() {
  try {
    [board, rolesCfg] = await Promise.all([api("/api/scoreboard"), api("/api/roles"), loadUsage(true)]);
    if (!Object.keys(models).length) models = await api("/api/models");
    renderModels();
    loadRoutePreview();
  } catch (e) { toast(e.message); }
}

async function loadRoutePreview() {
  try { routePreview = await api("/api/routing/preview"); renderModels(); } catch (e) { routePreview = {}; }
}

function roleModeBox(role) {
  const cur = rolesCfg[role], mode = cur.mode || "fixed";
  const box = el("div", "role-mode");
  const seg = el("div", "seg");
  for (const [value, text] of [["auto", "Auto"], ["fixed", "Fixed"]]) {
    const b = el("button", value === mode ? "on" : "", text); b.type = "button";
    b.title = value === "auto" ? "Nexo picks per task (quality, quota, cost); the default below is the fallback." : "Always use the default below.";
    b.onclick = () => { if (value !== mode) saveRole(role, cur.agent, cur.model, cur.effort, value); };
    seg.append(b);
  }
  box.append(seg);
  const next = routePreview[role];
  const line = el("div", "muted route-preview");
  if (next && next.agent) line.textContent = `Next task would use: ${NAMES[next.agent] || next.agent} · ${modelLabel(next.model)}${next.effort ? " / " + next.effort : ""} (${next.reason})`;
  else if (next && next.error) line.textContent = `Preview unavailable: ${next.error}`;
  else line.textContent = "Next task would use: …";
  box.append(line);
  return box;
}

function renderModels() {
  const root = $("modelsView");
  const keepBench = root.querySelector("#benchBox");
  const scroll = root.scrollTop;
  root.replaceChildren();
  root.append(el("h2", null, "Models & roles"));
  root.append(el("p", "intro",
    "Each role has a default agent and model. The scoreboard ranks candidates from real outcomes: your tasks plus benchmark runs with hidden tests. " +
    `A candidate needs ${board.min_samples}+ results before it is marked BEST.`));

  const grid = el("div", "roles");
  for (const role of ["advisor", "planner", "worker", "reviewer"]) {
    const [icon, name, why] = ROLE_INFO[role];
    const card = el("div", "role");
    const h = el("h3"); h.append(icon, " ", name); card.append(h, el("div", "why", why));
    const cur = rolesCfg[role];
    const c = el("div", "current");
    const t = el("div"); t.append(el("b", null, `${NAMES[cur.agent]} · ${modelLabel(cur.model)}`), el("span", null, `default ${cur.effort ? "· effort " + cur.effort : ""}`));
    c.append(logo(cur.agent, "md", true), t);
    const edit = el("button", "btn sm ghost", "Change"); edit.onclick = () => editRole(role, card);
    c.append(el("span", "spacer"), edit);
    card.append(c);
    if (AUTO_ROLES.includes(role)) card.append(roleModeBox(role));

    const list = board[role] || [];
    if (role === "advisor") { grid.append(card); card.append(el("div", "muted", "Not scored: its advice is only applied when you press Apply. Haiku answers in about 7–15 s.")); continue; }
    if (!list.length) card.append(el("div", "muted", role === "planner" ? "No planned tasks yet. Use ✨ Improve with planner in New task." : "No results yet. Run tasks or the benchmark below."));
    else {
      const table = el("table", "rank");
      const head = el("tr");
      for (const th of role === "worker" ? ["Candidate", "Score", "Success", "1st try", "Avg time", "Bench", "n", ""] : ["Candidate", "Score", role === "reviewer" ? "Agreement" : "Success", "n", ""]) head.append(el("th", null, th));
      table.append(head);
      for (const c2 of list) {
        const tr = el("tr", c2.recommended ? "rec" : "");
        const cand = el("td"); const p = el("span", "pair"); p.append(logo(c2.agent, "sm"), " ", `${NAMES[c2.agent] || c2.agent} · ${modelLabel(c2.model)}`); cand.append(p);
        if (c2.recommended) cand.append(" ", el("span", "pill s-ok", "BEST"));
        const score = el("td"); const bar = el("div", "bar"); const i = el("i"); i.style.width = c2.score + "%"; bar.append(i); score.append(el("b", null, c2.score), bar);
        tr.append(cand, score);
        if (role === "worker") tr.append(el("td", null, pct(c2.success)), el("td", null, pct(c2.first_try)), el("td", null, dur(c2.avg_seconds)), el("td", null, c2.bench || "—"));
        else tr.append(el("td", null, pct(role === "reviewer" ? c2.agreement : c2.success)));
        tr.append(el("td", "muted", c2.n + (c2.n < board.min_samples ? " (low)" : "")));
        const act = el("td"); const use = el("button", "btn sm", "Use");
        use.onclick = async () => { await saveRole(role, c2.agent, c2.model, ""); };
        act.append(use); tr.append(act);
        table.append(tr);
      }
      card.append(table);
    }
    grid.append(card);
  }
  root.append(grid);
  root.append(usagePolicyBox());
  root.append(keepBench || benchBox());
  updateBenchProgress();
  root.scrollTop = scroll;
}

function usagePolicyBox() {
  const box = el("div", "bench");
  box.append(el("h3", null, "Subscription usage & personal reserve"),
    el("p", "muted", "Nexo shares your CLI subscriptions. Usage comes from local cached data and can lag behind the provider. The reserve guides advisor recommendations and fallback selection."));
  if (!usageData) { box.append(el("p", "muted", "Usage data unavailable. Reopen Models to retry.")); return box; }
  const cards = el("div", "cand");
  for (const name of AGENTS) { const card = el("div", "role"); card.append(el("b", null, NAMES[name]), usageBars(name)); cards.append(card); }
  box.append(cards);
  const pol = usageData.policy, fields = el("div", "row3");
  const slider = (title, value, min, max) => {
    const wrap = el("label"), text = el("span"), input = el("input");
    input.type = "range"; input.min = min; input.max = max; input.value = value;
    const update = () => { text.textContent = `${title}: ${input.value}%`; };
    input.oninput = update; update(); wrap.append(text, input); fields.append(wrap); return input;
  };
  const reserve = slider("Personal reserve", pol.reserve_percent, 0, 90);
  const conserve = slider("Conserve from", pol.conserve_percent, 10, 100 - pol.reserve_percent);
  reserve.addEventListener("input", () => { conserve.max = 100 - Number(reserve.value); conserve.dispatchEvent(new Event("input")); });
  const fallback = el("input"); fallback.type = "checkbox"; fallback.checked = pol.fallback;
  const label = el("label", "cb"); label.append(fallback, "Switch agent when usage limit is reached"); fields.append(label);
  const live = el("input"); live.type = "checkbox"; live.checked = !!pol.live_usage;
  const liveLabel = el("label", "cb"); liveLabel.append(live, "Live Claude/Codex usage"); fields.append(liveLabel);
  liveLabel.title = "Every 5 minutes, query each provider using the CLI's locally stored session. Credentials stay in memory and are sent only to that provider. Falls back to local files on errors.";
  const save = el("button", "btn primary sm", "Save usage policy");
  save.onclick = async () => {
    try {
      usageData.policy = await post("/api/usage-policy", { reserve_percent: Number(reserve.value), conserve_percent: Number(conserve.value), fallback: fallback.checked, live_usage: live.checked });
      await loadUsage(true); renderAgents(); toast("Usage policy saved");
    } catch (e) { toast(e.message); }
  };
  box.append(fields, save); return box;
}

async function saveRole(role, agent, model, effort, mode) {
  try {
    const body = { role, agent, model, effort };
    if (mode) body.mode = mode;
    await post("/api/roles", body);
    rolesCfg = await api("/api/roles");
    toast(mode ? `${ROLE_INFO[role][1]}: ${mode === "auto" ? "Auto" : "Fixed"}` : `${ROLE_INFO[role][1]} default → ${NAMES[agent]} · ${modelLabel(model)}`);
    renderModels(); loadRoutePreview();
  }
  catch (e) { toast(e.message); }
}

function editRole(role, card) {
  const cur = rolesCfg[role];
  const box = el("div", "wopts");
  let agent = cur.agent, model = cur.model, effort = cur.effort;
  const agentSel = el("select"); for (const a of AGENTS) agentSel.append(new Option(NAMES[a], a)); agentSel.value = agent;
  const mWrap = el("div"), eWrap = el("div");
  const draw = () => {
    mWrap.replaceChildren(el("label", null, "Model"), modelSelect(agent, model, v => model = v));
    eWrap.replaceChildren(el("label", null, "Effort"), effortSelect(agent, effort, v => effort = v));
  };
  agentSel.onchange = () => { agent = agentSel.value; model = ""; effort = ""; draw(); };
  draw();
  const a = el("div"); a.append(el("label", null, "Agent"), agentSel);
  const grid = el("div", "row3"); grid.append(a, mWrap, eWrap);
  const save = el("button", "btn primary sm", "Save"); save.onclick = () => saveRole(role, agent, model, effort);
  const actions = el("div", "actions"); actions.append(save);
  box.append(grid, actions);
  card.append(box);
}

function benchBox() {
  const box = el("div", "bench"); box.id = "benchBox";
  box.append(el("h3", null, "🏁 Benchmark"),
    el("p", "muted", "Runs small coding tasks judged by hidden tests the worker never sees: one round, no reviewer, " +
      "throwaway repo. Results feed the worker scoreboard. Each candidate × task is one real agent run (tokens + time)."));
  box.append(el("div", "lbl", "Candidates"));
  const cands = el("div", "cand"); cands.id = "benchCands";
  for (const a of AGENTS) {
    const opts = [""].concat(((models[a] || {}).models || []).slice(0, 4));
    for (const m of opts) {
      const l = el("label", "cb"); const cb = el("input"); cb.type = "checkbox"; cb.dataset.agent = a; cb.dataset.model = m;
      cb.disabled = !usable(a); cb.checked = usable(a) && m === "";
      l.append(cb, logo(a, "sm"), `${modelLabel(m)}`);
      if (!usable(a)) l.title = STATE_TEXT[agentState(agentInfo[a])];
      cands.append(l);
    }
  }
  box.append(cands);
  box.append(el("div", "lbl", "Tasks"));
  const tlist = el("div", "cand"); tlist.id = "benchTasks";
  for (const t of board.suite) {
    const l = el("label", "cb"); const cb = el("input"); cb.type = "checkbox"; cb.value = t.name; cb.checked = true;
    l.title = t.task; l.append(cb, t.name); tlist.append(l);
  }
  box.append(tlist);
  const est = el("div", "muted"); est.id = "benchEst"; box.append(est);
  const prog = el("div"); prog.id = "benchProg"; box.append(prog);
  const run = el("button", "btn primary", "Run benchmark"); run.id = "benchRun";
  run.onclick = async () => {
    const candidates = [...$("benchCands").querySelectorAll("input:checked")].map(c => ({ agent: c.dataset.agent, model: c.dataset.model }));
    const tasksSel = [...$("benchTasks").querySelectorAll("input:checked")].map(c => c.value);
    if (!candidates.length || !tasksSel.length) { toast("Pick at least one candidate and one task"); return; }
    if (!await askDecision(`Run ${candidates.length * tasksSel.length} agent runs? This spends tokens and takes a few minutes.`)) return;
    run.disabled = true;
    try { const r = await post("/api/bench", { candidates, tasks: tasksSel }); toast(`Benchmark ${r.run_id} started`); }
    catch (e) { toast(e.message); run.disabled = false; }
  };
  const updateEst = () => {
    const n = box.querySelectorAll("#benchCands input:checked").length * box.querySelectorAll("#benchTasks input:checked").length;
    est.textContent = `${n} runs selected`;
  };
  box.addEventListener("change", updateEst); updateEst();
  const actions = el("div", "actions"); actions.append(run); box.append(actions);
  return box;
}

function updateBenchProgress() {
  const prog = $("benchProg"); if (!prog || !board) return;
  prog.replaceChildren();
  const runs = Object.entries(board.bench || {});
  let active = false;
  for (const [id, p] of runs.slice(-3)) {
    active = active || p.running;
    const line = el("div", "muted", `${id}: ${p.done}/${p.total} ${p.running ? "running…" : "done"}`);
    const bar = el("div", "progress"); const i = el("i"); i.style.width = `${(100 * p.done) / Math.max(1, p.total)}%`; bar.append(i);
    prog.append(line, bar);
  }
  if ($("benchRun")) $("benchRun").disabled = active;
}
