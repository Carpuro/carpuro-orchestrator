/* ---------------- context view ---------------- */
const NODE_STYLE = {
  layer:   { color: "var(--amber-11)", r: 13, label: "Global" },
  rule:    { color: "var(--amber-11)", r: 8,  label: "Rules" },
  project: { color: "var(--indigo-11)", r: 12, label: "Projects" },
  memory:  { color: "var(--violet-11)", r: 7,  label: "Memory" },
  fact:    { color: "var(--green-11)", r: 7,  label: "Facts" },
  task:    { color: "var(--slate-11)", r: 6,  label: "Tasks" },
  agent:   { color: "var(--slate-11)", r: 13, label: "Agents" },
};
const LAYER_COLORS = { global: "var(--amber-11)", brief: "var(--indigo-11)", facts: "var(--green-11)", memory: "var(--violet-11)", outcomes: "var(--slate-11)" };
const FLOW = [
  ["global", "1 · Global rules", "User-level instructions that apply everywhere.",
   "CLAUDE.md / AGENTS.md at user level; system prompts.", "~/.claude/CLAUDE.md + ~/AGENTS.md, plus global facts."],
  ["brief", "2 · Project brief", "What this repo is and its conventions.",
   "Repo AGENTS.md / CLAUDE.md, README (the standard most coding agents read).", "First of AGENTS.md → CLAUDE.md → README.md."],
  ["facts", "3 · Decisions & facts", "Things that are true now, with history.",
   "Temporal knowledge graphs (Zep / Graphiti): facts with validity windows, superseded not deleted.", "Add, pin, retire or replace facts per project; history kept."],
  ["memory", "4 · Related memory", "Notes written by you and your agents.",
   "Graph memory (Cognee, Mem0): entities linked across notes; tool-independent memory.", "Your Claude memory files, matched to projects and linked by [[links]]."],
  ["outcomes", "5 · Recent outcomes", "What happened in past tasks.",
   "Structured note-taking / compaction: agents leave summaries instead of full transcripts.", "Every finished task writes a one-line outcome automatically."],
  ["budget", "6 · Budgeted prompt", "Only what earns its place reaches the model.",
   "Context engineering: treat the window as a budget; retrieve just in time.", "Per-project pack trimmed to a token budget, lowest layers first; shown before it is sent."],
];
const ctx = { data: null, nodes: [], edges: [], byId: {}, filter: new Set(Object.keys(NODE_STYLE)), selected: null,
              scale: 1, ox: 0, oy: 0, drag: null, hover: null, running: false, imgs: {}, budget: 1800, search: "" };

function renderFlow() {
  const box = $("ctxFlow"); if (box.children.length) return;
  for (const [key, title, what, ind, nx] of FLOW) {
    const c = el("div", "fl");
    const h = el("h4"); const sw = el("span", "sw"); sw.style.background = LAYER_COLORS[key] || "var(--accent)"; h.append(sw, title);
    c.append(h, el("div", null, what), el("div", "ind", "Industry: " + ind), el("div", "nx", "Nexo: " + nx));
    box.append(c);
  }
}

function renderFilters() {
  const box = $("ctxFilters"); box.replaceChildren();
  for (const [type, st] of Object.entries(NODE_STYLE)) {
    const l = el("label"); const cb = el("input"); cb.type = "checkbox"; cb.checked = ctx.filter.has(type);
    cb.onchange = () => { cb.checked ? ctx.filter.add(type) : ctx.filter.delete(type); kick(); };
    const sw = el("span", "dot"); sw.style.background = st.color;
    l.append(cb, sw, st.label); box.append(l);
  }
}

async function loadContext() {
  renderFlow(); renderFilters();
  try { ctx.data = await api("/api/context/graph"); } catch (e) { toast(e.message); return; }
  const old = ctx.byId;
  ctx.nodes = ctx.data.nodes.map(n => ({ ...n, x: old[n.id]?.x ?? (Math.random() - .5) * 600, y: old[n.id]?.y ?? (Math.random() - .5) * 400, vx: 0, vy: 0 }));
  ctx.byId = Object.fromEntries(ctx.nodes.map(n => [n.id, n]));
  ctx.edges = ctx.data.edges.filter(e => ctx.byId[e.source] && ctx.byId[e.target]);
  for (const n of ctx.nodes) if (n.type === "agent") { const img = new Image(); img.src = LOGOS[n.id.split(":")[1]] || ""; ctx.imgs[n.id] = img; }
  if (!old || !Object.keys(old).length) fitSoon();
  kick();
  if (ctx.selected && ctx.byId[ctx.selected]) renderSide(ctx.byId[ctx.selected]);
}

const visible = (n) => ctx.filter.has(n.type);
function kick() { if (!ctx.running) { ctx.running = true; ctx.ticks = 0; requestAnimationFrame(step); } }

function step() {
  const nodes = ctx.nodes.filter(visible);
  const k = 0.02, rep = 2600;
  for (let i = 0; i < nodes.length; i++) {
    const a = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) {
      const b = nodes[j]; let dx = a.x - b.x, dy = a.y - b.y; let d2 = dx * dx + dy * dy || .01;
      if (d2 > 160000) continue;
      const f = rep / d2; const d = Math.sqrt(d2); dx /= d; dy /= d;
      a.vx += dx * f; a.vy += dy * f; b.vx -= dx * f; b.vy -= dy * f;
    }
    a.vx -= a.x * 0.002; a.vy -= a.y * 0.002;  // gentle pull to the centre
  }
  for (const e of ctx.edges) {
    const a = ctx.byId[e.source], b = ctx.byId[e.target];
    if (!visible(a) || !visible(b)) continue;
    const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
    const want = (a.type === "project" || b.type === "project") ? 90 : 70;
    const f = (d - want) * k;
    a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f;
  }
  let energy = 0;
  for (const n of nodes) {
    if (ctx.drag && ctx.drag.node === n) continue;
    n.vx *= 0.82; n.vy *= 0.82; n.x += Math.max(-20, Math.min(20, n.vx)); n.y += Math.max(-20, Math.min(20, n.vy));
    energy += Math.abs(n.vx) + Math.abs(n.vy);
  }
  draw();
  ctx.ticks++;
  if ((energy > 0.5 * nodes.length || ctx.drag) && ctx.ticks < 900 && view === "context") requestAnimationFrame(step);
  else ctx.running = false;
}

function canvasSize() {
  const c = $("ctxCanvas"); const r = c.getBoundingClientRect(); const dpr = window.devicePixelRatio || 1;
  if (c.width !== Math.round(r.width * dpr) || c.height !== Math.round(r.height * dpr)) { c.width = Math.round(r.width * dpr); c.height = Math.round(r.height * dpr); }
  return { c, w: r.width, h: r.height, dpr };
}

function graphColor(value) {
  const match = /^var\((--[\w-]+)\)$/.exec(value);
  return match ? getComputedStyle(document.documentElement).getPropertyValue(match[1]).trim() : value;
}

function draw() {
  const { c, w, h, dpr } = canvasSize(); const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  g.translate(w / 2 + ctx.ox, h / 2 + ctx.oy); g.scale(ctx.scale, ctx.scale);
  const css = getComputedStyle(document.body);
  const ink = css.getPropertyValue("--ink").trim(), ink3 = css.getPropertyValue("--ink-3").trim(), line = css.getPropertyValue("--line").trim(), bg = css.getPropertyValue("--bg").trim();
  const sel = ctx.selected, q = ctx.search.toLowerCase();
  const near = new Set(sel ? [sel] : []);
  if (sel) for (const e of ctx.edges) { if (e.source === sel) near.add(e.target); if (e.target === sel) near.add(e.source); }
  for (const e of ctx.edges) {
    const a = ctx.byId[e.source], b = ctx.byId[e.target]; if (!visible(a) || !visible(b)) continue;
    const hot = sel && (e.source === sel || e.target === sel);
    g.strokeStyle = hot ? css.getPropertyValue("--accent").trim() : line; g.lineWidth = hot ? 2 : 1;
    g.globalAlpha = sel && !hot ? .25 : 1;
    if (e.rel === "replaced by") g.setLineDash([4, 4]); else g.setLineDash([]);
    g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke();
  }
  g.setLineDash([]);
  for (const n of ctx.nodes) {
    if (!visible(n)) continue;
    const st = NODE_STYLE[n.type]; const r = st.r;
    const dim = (sel && !near.has(n.id)) || (q && !(n.label || "").toLowerCase().includes(q));
    g.globalAlpha = dim ? .2 : 1;
    let color = st.color;
    if (n.type === "fact" && !n.current) color = ink3;
    if (n.type === "task") color = n.status === "merged" ? "var(--green-11)" : ["failed", "error"].includes(n.status) ? "var(--red-11)" : n.status === "awaiting_approval" ? "var(--amber-11)" : st.color;
    g.beginPath(); g.arc(n.x, n.y, r, 0, Math.PI * 2);
    g.fillStyle = n.type === "agent" ? bg : graphColor(color); g.fill();
    if (n.type === "agent" && ctx.imgs[n.id]?.complete) g.drawImage(ctx.imgs[n.id], n.x - r * .7, n.y - r * .7, r * 1.4, r * 1.4);
    if (n.id === sel || n === ctx.hover) { g.lineWidth = 3; g.strokeStyle = ink; g.stroke(); }
    else if (n.pinned) { g.lineWidth = 2; g.strokeStyle = bg; g.stroke(); }
    const showLabel = ["project", "agent", "layer"].includes(n.type) || n.id === sel || n === ctx.hover || near.has(n.id) || (q && !dim);
    if (showLabel && ctx.scale > .35) {
      g.font = `${n.type === "project" ? 600 : 400} ${12 / Math.max(ctx.scale, .8)}px Segoe UI, sans-serif`;
      g.fillStyle = ink; g.textAlign = "center"; g.fillText(n.label, n.x, n.y + r + 13 / Math.max(ctx.scale, .8));
    }
  }
  g.globalAlpha = 1;
}

function toWorld(ev) {
  const r = $("ctxCanvas").getBoundingClientRect();
  return { x: (ev.clientX - r.left - r.width / 2 - ctx.ox) / ctx.scale, y: (ev.clientY - r.top - r.height / 2 - ctx.oy) / ctx.scale };
}
function hit(p) {
  let best = null, bd = Infinity;
  for (const n of ctx.nodes) { if (!visible(n)) continue; const d = Math.hypot(n.x - p.x, n.y - p.y); if (d < NODE_STYLE[n.type].r + 6 && d < bd) { best = n; bd = d; } }
  return best;
}
function fitSoon() { setTimeout(fit, 700); }
function fit() {
  const vis = ctx.nodes.filter(visible); if (!vis.length) return;
  const xs = vis.map(n => n.x), ys = vis.map(n => n.y);
  const { w, h } = canvasSize();
  const bw = Math.max(...xs) - Math.min(...xs) + 120, bh = Math.max(...ys) - Math.min(...ys) + 160;
  ctx.scale = Math.min(2, Math.max(.2, Math.min(w / bw, (h - 50) / bh)));
  ctx.ox = -((Math.max(...xs) + Math.min(...xs)) / 2) * ctx.scale; ctx.oy = -((Math.max(...ys) + Math.min(...ys)) / 2) * ctx.scale + 20;
  draw();
}

function initContextCanvas() {
  const c = $("ctxCanvas");
  c.addEventListener("mousedown", (ev) => {
    const p = toWorld(ev); const n = hit(p);
    ctx.drag = n ? { node: n, moved: false } : { pan: true, x: ev.clientX, y: ev.clientY, ox: ctx.ox, oy: ctx.oy, moved: false };
    c.style.cursor = "grabbing"; if (n) kick();
  });
  window.addEventListener("mousemove", (ev) => {
    if (view !== "context") return;
    const d = ctx.drag;
    if (d && d.node) { const p = toWorld(ev); d.node.x = p.x; d.node.y = p.y; d.node.vx = d.node.vy = 0; d.moved = true; kick(); return; }
    if (d && d.pan) { ctx.ox = d.ox + ev.clientX - d.x; ctx.oy = d.oy + ev.clientY - d.y; d.moved = true; draw(); return; }
    if (ev.target !== c) return;
    const n = hit(toWorld(ev)); const tip = $("ctxTip");
    if (n !== ctx.hover) { ctx.hover = n; draw(); }
    if (n) { const r = c.getBoundingClientRect(); tip.hidden = false; tip.textContent = `${NODE_STYLE[n.type].label.replace(/s$/, "")}: ${n.text || n.label}`;
      tip.style.left = (ev.clientX - r.left + 14) + "px"; tip.style.top = (ev.clientY - r.top + 14) + "px"; }
    else tip.hidden = true;
  });
  window.addEventListener("mouseup", (ev) => {
    const d = ctx.drag; ctx.drag = null; c.style.cursor = "grab";
    if (d && !d.moved && view === "context") {
      const n = d.node || null; ctx.selected = n ? n.id : null; draw();
      if (n) renderSide(n); else $("ctxSide").replaceChildren(el("div", "empty", "Click a node. Projects show the exact context agents receive."));
    }
  });
  c.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const r = c.getBoundingClientRect(); const mx = ev.clientX - r.left - r.width / 2, my = ev.clientY - r.top - r.height / 2;
    const f = ev.deltaY < 0 ? 1.12 : 1 / 1.12; const ns = Math.min(3, Math.max(.15, ctx.scale * f));
    ctx.ox = mx - (mx - ctx.ox) * (ns / ctx.scale); ctx.oy = my - (my - ctx.oy) * (ns / ctx.scale); ctx.scale = ns; draw();
  }, { passive: false });
  $("ctxSearch").oninput = () => { ctx.search = $("ctxSearch").value; draw(); };
  $("ctxFit").onclick = fit;
  window.addEventListener("resize", () => { if (view === "context") draw(); });
}

function neighbours(id) {
  const out = [];
  for (const e of ctx.edges) {
    if (e.source === id) out.push([e.rel, ctx.byId[e.target]]);
    else if (e.target === id) out.push([e.rel + " (from)", ctx.byId[e.source]]);
  }
  return out;
}

function linkList(id) {
  const box = el("div");
  for (const [rel, n] of neighbours(id)) {
    const b = el("button", "btn sm ghost"); b.style.margin = "0 4px 4px 0";
    const sw = el("span", "dot"); sw.style.background = NODE_STYLE[n.type].color;
    b.append(sw, ` ${n.label}`); b.title = rel;
    b.onclick = () => { ctx.selected = n.id; draw(); renderSide(n); };
    box.append(b);
  }
  return box;
}

async function renderSide(n) {
  const side = $("ctxSide"); side.replaceChildren();
  const head = el("h3"); const sw = el("span", "dot"); sw.style.background = NODE_STYLE[n.type].color;
  head.append(n.type === "agent" ? logo(n.id.split(":")[1], "sm") : sw, n.label);
  side.append(head);
  if (n.path) side.append(el("div", "path", n.path));

  if (n.type === "project") return renderProjectSide(side, n);
  if (n.type === "memory") { side.append(el("p", null, n.description || "")); }
  if (n.type === "fact") {
    side.append(el("p", null, n.text));
    side.append(el("div", "muted", `${n.kind} · ${n.current ? "current" : "retired"} · since ${new Date(n.valid_from).toLocaleString()}` +
      (n.valid_to ? ` · until ${new Date(n.valid_to).toLocaleString()}` : "")));
  }
  if (n.type === "task") {
    side.append(el("p", null, `Status: ${label(n.status)}`));
    const open = el("button", "btn sm primary", "Open task"); open.onclick = () => { setView("tasks"); select(n.task_id); };
    side.append(open);
  }
  if (n.type === "rule" || n.type === "layer") side.append(el("p", "muted", "Global layer: included first in every project's context pack."));
  side.append(el("h5", "sec", "Connections"), linkList(n.id));
}

async function renderProjectSide(side, n) {
  side.append(el("p", "muted", "This is exactly what workers and the planner receive before the task (unless turned off in New task)."));
  const bud = el("div", "budget"); const range = el("input"); range.type = "range"; range.min = 400; range.max = 6000; range.step = 100; range.value = ctx.budget;
  const lbl = el("span", null, `Budget ${ctx.budget} tokens`); bud.append(lbl, range); side.append(bud);
  const packBox = el("div"); side.append(packBox);
  const loadPack = async () => {
    try {
      const p = await api(`/api/context/pack?repo=${encodeURIComponent(n.path)}&budget=${ctx.budget}`);
      packBox.replaceChildren();
      const meter = el("div", "meter"); const i = el("i"); i.style.width = Math.min(100, 100 * p.used / p.budget) + "%"; meter.append(i);
      packBox.append(el("div", "muted", `${p.used} of ${p.budget} tokens used · ${p.items.filter(x => x.included).length}/${p.items.length} items included`), meter);
      for (const it of p.items) {
        const d = el("details", "layer-item" + (it.included ? "" : " out"));
        const s2 = el("summary"); const tag = el("span", "ltag", it.layer); tag.style.background = LAYER_COLORS[it.layer];
        s2.append(tag, el("span", null, it.title), el("span", "spacer"), el("span", "muted", `${it.tokens}t${it.included ? "" : " · over budget"}`));
        d.append(s2, el("pre", null, it.text)); packBox.append(d);
      }
      if (!p.items.length) packBox.append(el("div", "muted", "No context yet: add a decision below, or an AGENTS.md / README to the repo."));
    } catch (e) { packBox.replaceChildren(el("div", "err", e.message)); }
  };
  range.oninput = () => { lbl.textContent = `Budget ${range.value} tokens`; };
  range.onchange = () => { ctx.budget = Number(range.value); loadPack(); };
  loadPack();

  side.append(el("h5", "sec", "Decisions & facts"));
  const list = el("div"); side.append(list);
  const drawFacts = async () => {
    const all = await api(`/api/context/facts?repo=${encodeURIComponent(n.path)}&history=1`);
    list.replaceChildren();
    const shown = all.filter(f => f.kind !== "outcome");
    if (!shown.length) list.append(el("div", "muted", "None yet."));
    for (const f of shown) {
      const card = el("div", "fact" + (f.valid_to ? " old" : ""));
      card.append(el("div", null, f.text));
      const fm = el("div", "fm");
      fm.append(el("span", "chip", f.kind), el("span", null, f.project === "global" ? "global" : "this project"),
                el("span", null, f.valid_to ? `retired ${ago(f.valid_to)}` : `since ${ago(f.valid_from)}`), el("span", "spacer"));
      if (!f.valid_to) {
        const pin = el("button", "btn sm ghost", f.pinned ? "★ Pinned" : "☆ Pin");
        pin.onclick = async () => { await post(`/api/context/facts/${f.id}`, { pinned: !f.pinned }); drawFacts(); loadPack(); };
        const repl = el("button", "btn sm ghost", "Replace");
        repl.onclick = () => { form.dataset.replaces = f.id; txt.value = f.text; kindSel.value = f.kind; txt.focus(); saveBtn.textContent = "Save replacement"; };
        const ret = el("button", "btn sm ghost", "Retire");
        ret.onclick = async () => { await post(`/api/context/facts/${f.id}`, { retire: true }); drawFacts(); loadPack(); loadContext(); };
        fm.append(pin, repl, ret);
      }
      card.append(fm); list.append(card);
    }
    const outs = all.filter(f => f.kind === "outcome").slice(0, 5);
    if (outs.length) { list.append(el("h5", "sec", "Recent outcomes (written by tasks)")); for (const o of outs) list.append(el("div", "muted", "• " + o.text)); }
  };
  drawFacts();

  const form = el("div", "addfact");
  const kindSel = el("select"); for (const k of ["decision", "fact", "preference", "note"]) kindSel.append(new Option(k, k));
  const scope = el("select"); scope.append(new Option("This project", n.path), new Option("Global (all projects)", "global"));
  const txt = el("textarea"); txt.placeholder = "e.g. Payments must be idempotent: dedupe by SPEI tracking key.";
  const pinCb = el("input"); pinCb.type = "checkbox"; const pinL = el("label", "toggle"); pinL.append(pinCb, " Pin (always kept within budget)");
  const saveBtn = el("button", "btn sm primary", "Add to context");
  saveBtn.onclick = async () => {
    try {
      await post("/api/context/facts", { project: scope.value, kind: kindSel.value, text: txt.value, pinned: pinCb.checked, replaces: form.dataset.replaces || null });
      txt.value = ""; delete form.dataset.replaces; saveBtn.textContent = "Add to context"; toast("Saved to context");
      drawFacts(); loadPack(); loadContext();
    } catch (e) { toast(e.message); }
  };
  const row = el("div", "row"); row.append(pinL, saveBtn);
  form.append(kindSel, scope, txt, row);
  side.append(el("h5", "sec", "Add a decision or fact"), form);
  side.append(el("h5", "sec", "Connections"), linkList(n.id));
}
