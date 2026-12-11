const AGENTS = ["claude", "codex", "kimi", "antigravity"];  // replaced by /api/catalog at startup (custom agents included)
const LOGOS = { claude: "/logos/claude-color.svg", codex: "/logos/codex-color.svg", kimi: "/logos/kimi-color.svg", antigravity: "/logos/antigravity-color.svg" };
const NAMES = { claude: "Claude Code", codex: "Codex", kimi: "Kimi", antigravity: "Antigravity" };
const STATE_TEXT = {
  ready: "Ready", signed_in: "Signed in", unverified: "Not verified",
  signed_out: "Signed out", missing: "Not installed", verifying: "Testing…",
};
const RUNNING = /^(queued|working|checking|reviewing|approve…|reject…|revise…)/;
const FINAL = new Set(["merged", "rejected", "no_changes", "failed", "error", "merge_failed", "interrupted"]);
const TEMPLATES = [
  ["🐛 Fix a bug", "Fix this bug:\n\nObserved: \nExpected: \nSteps to reproduce: \n\nFind the root cause, fix it, and add a regression test."],
  ["✨ Add a feature", "Add this feature:\n\nWhat: \nWhere (files/screens): \nAcceptance criteria:\n- \n- "],
  ["🧪 Add tests", "Add tests for: \n\nCover the main paths and edge cases. Do not change production behaviour."],
  ["♻️ Refactor", "Refactor: \n\nGoal: \nKeep behaviour identical; existing tests must still pass."],
  ["📝 Write docs", "Write or update documentation for: \n\nAudience: \nInclude setup, usage examples and limitations."],
  ["🔍 Investigate", "Investigate: \n\nExplain the cause in a short NOTES.md (findings, evidence, suggested fix). Do not change code."],
];

let agentInfo = {}, openAgent = null, models = {}, rolesCfg = null, board = null;
let usageData = null, usageLoaded = 0;
let tasks = [], selected = null, detail = null, tab = null, openLog = null, view = "tasks";
const drafts = {};
const composer = { workers: {}, reviewer: "codex", reviewerOpts: { model: "", effort: "" }, perm: "edit", planUndo: null, planner: null, autoWorker: false, autoReviewer: false };

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

async function api(path, opts = {}) {
  const controller = new AbortController();
  const { timeout = opts.method === "POST" ? 120000 : 10000, ...request } = opts;
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const res = await fetch(path, { ...request, signal: controller.signal, headers: { "X-Nexo-Token": TOKEN, "Content-Type": "application/json", ...(opts.headers || {}) } });
    const data = await res.json();
    if (!res.ok) { const err = new Error(data.error || res.statusText); err.status = res.status; err.data = data; throw err; }
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new Error(opts.method === "POST"
      ? "Nexo did not respond in time. Check the result before sending this action again."
      : "Nexo did not respond in time. Retry, or close and reopen the app.");
    throw e;
  } finally { clearTimeout(timer); }
}
const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body || {}) });

function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.remove("show"), 4000);
}

/* ---------------- shared helpers ---------------- */
const agentState = (a) => a && a.verifying ? "verifying" : (a ? a.state : "unverified");
const usable = (name) => !["signed_out", "missing"].includes(agentState(agentInfo[name]));
const modelLabel = (m) => m ? m.replace(/^kimi-code\//, "") : "default";

function logo(name, size = "", withDot = false) {
  const tile = el("span", "logo" + (size ? " " + size : ""));
  if (LOGOS[name]) { const img = el("img"); img.src = LOGOS[name]; img.alt = ""; tile.append(img); }
  else tile.append(el("span", "mono", (name || "?")[0]));
  if (withDot) tile.append(el("span", "dot a-" + agentState(agentInfo[name])));
  tile.title = NAMES[name] || name;
  return tile;
}

function statusClass(t) {
  const s = t.status;
  if (/review/.test(s)) return "s-review";
  if (t.running || RUNNING.test(s)) return "s-run pulse";
  if (s === "awaiting_approval") return "s-wait";
  if (s === "merged") return "s-ok";
  if (["failed", "error", "merge_failed", "interrupted"].includes(s)) return "s-bad";
  return "s-idle";
}
const label = (s) => s === "awaiting_approval" ? "needs approval" : s.replace("_", " ");
const firstLine = (s) => (s || "").trim().split(/\r?\n/)[0];
const ago = (iso) => {
  if (!iso) return "";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now"; if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`; return `${Math.floor(s / 86400)}d ago`;
};
const dur = (sec) => !sec ? "" : sec < 90 ? `${Math.round(sec)} s` : `${(sec / 60).toFixed(1)} min`;
const pct = (x) => `${Math.round(x * 100)}%`;

function recommended(role) {
  const list = board && board[role];
  return list && list[0] && list[0].recommended ? list[0] : null;
}
