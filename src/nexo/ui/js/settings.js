/* ---------------- connections view ---------------- */
let connRepos = [];

async function loadConnections() {
  const root = $("connView");
  root.replaceChildren(el("div", "empty", "Loading connections…"));
  let data;
  try { [data, connRepos] = await Promise.all([api("/api/connections"), api("/api/repos").then(r => r.all)]); }
  catch (e) {
    const retry = el("button", "btn", "Retry connections"); retry.onclick = loadConnections;
    root.replaceChildren(el("div", "err", e.message), retry); return;
  }
  root.replaceChildren();
  root.append(el("h2", null, "Connections"),
    el("p", "intro", "Give agents tools (MCP servers) and credentials (API tokens) per project. A task only gets what is in scope for its repo and ticked in New task; reviewers get nothing."));
  const sec = el("div", "secure");
  sec.append(el("b", null, "🔒 How tokens are protected: "),
    "values are stored only in Windows Credential Manager (never in Nexo's files), are never shown again after saving, reach an agent only as environment variables for that run, and are replaced with •••• in every log.");
  root.append(sec);
  const grid = el("div", "conn-grid"); root.append(grid);
  grid.append(mcpCard(data), tokenCard(data), discoverCard(data));
}

function scopeText(scope) { return scope === "all" ? "all projects" : scope.map(s => s.split(/[\\/]/).pop()).join(", "); }

function scopeSelect(current) {
  const wrap = el("div");
  const mode = el("select"); mode.append(new Option("All projects", "all"), new Option("Only selected projects", "some"));
  const multi = el("select"); multi.multiple = true;
  for (const r of connRepos) multi.append(new Option(r.split(/[\\/]/).pop(), r));
  if (current && current !== "all") { mode.value = "some"; for (const o of multi.options) o.selected = current.some(c => c.toLowerCase() === o.value.toLowerCase()); }
  multi.hidden = mode.value === "all";
  mode.onchange = () => { multi.hidden = mode.value === "all"; };
  wrap.append(mode, multi);
  wrap.value = () => mode.value === "all" ? "all" : [...multi.selectedOptions].map(o => o.value);
  return wrap;
}

function mcpCard(data) {
  const card = el("div", "card");
  card.append(el("h3", null, "🧩 MCP servers"), el("p", "why", "Tools agents can call: GitHub, databases, browsers, Jira… Claude gets them via --mcp-config, Codex via config overrides. Kimi's CLI has no MCP option."));
  const list = el("div"); card.append(list);
  const names = Object.keys(data.mcp);
  if (!names.length) list.append(el("div", "muted", "No servers yet. Add one below or import from your other tools."));
  for (const name of names) {
    const s = data.mcp[name];
    const it = el("div", "item"); const top = el("div", "top");
    const who = el("span", "pair"); for (const a of s.agents) who.append(logo(a, "sm"));
    top.append(el("b", null, name), el("span", "chip", s.type), who, el("span", "muted", scopeText(s.scope)));
    if (!s.enabled) top.append(el("span", "pill s-idle", "disabled"));
    const acts = el("span", "acts");
    const edit = el("button", "btn sm ghost", "Edit"); edit.onclick = () => fillMcpForm(name, s);
    const del = el("button", "btn sm bad", "Delete");
    del.onclick = async () => { if (!await askDecision(`Delete MCP server '${name}'?`)) return; await post(`/api/mcp/${name}/delete`); toast("Deleted"); loadConnections(); };
    acts.append(edit, del); top.append(acts); it.append(top);
    it.append(el("div", "sub", s.type === "http" ? s.url + (s.bearer_secret ? `  · bearer: ${s.bearer_secret}` : "") :
      [s.command, ...(s.args || [])].join(" ") + (Object.keys(s.env || {}).length ? `  · env: ${Object.entries(s.env).map(([k, v]) => `${k}=${v}`).join(" ")}` : "")));
    if (s.description) it.append(el("div", "muted", s.description));
    list.append(it);
  }
  card.append(el("h5", "sec", "Add or edit a server"), mcpForm(data));
  return card;
}

let mcpFormRefs = null;
function mcpForm(data) {
  const f = el("div", "formgrid");
  const name = el("input"); name.placeholder = "github";
  const type = el("select"); type.append(new Option("stdio (command)", "stdio"), new Option("HTTP (URL)", "http"));
  const command = el("input"); command.placeholder = "npx"; command.className = "mono";
  const args = el("textarea"); args.placeholder = "-y\n@modelcontextprotocol/server-github"; args.className = "mono"; args.rows = 3;
  const env = el("textarea"); env.placeholder = "GITHUB_PERSONAL_ACCESS_TOKEN=${secret:github}"; env.className = "mono"; env.rows = 2;
  const url = el("input"); url.placeholder = "https://mcp.example.com/mcp"; url.className = "mono";
  const bearer = el("select"); bearer.append(new Option("No token", ""));
  for (const t of Object.keys(data.secrets)) bearer.append(new Option(t, t));
  const agentsBox = el("div", "checks");
  const agentCbs = {};
  for (const a of AGENTS) {
    const l = el("label"); const cb = el("input"); cb.type = "checkbox"; cb.checked = data.support[a]; cb.disabled = !data.support[a];
    agentCbs[a] = cb; l.append(cb, logo(a, "sm"), NAMES[a] + (data.support[a] ? "" : " (no MCP)")); agentsBox.append(l);
  }
  let scope = scopeSelect("all"); const scopeWrap = el("div"); scopeWrap.append(scope);
  const desc = el("input"); desc.placeholder = "What this server is for";
  const enabled = el("input"); enabled.type = "checkbox"; enabled.checked = true;
  const enL = el("label", "toggle"); enL.append(enabled, " Enabled");
  const save = el("button", "btn primary", "Save server");
  const field = (lbl, node, full) => { const d = el("div", full ? "full" : ""); d.append(el("label", null, lbl), node); f.append(d); return d; };
  field("Name", name); field("Type", type);
  const stdioRows = [field("Command", command), field("Arguments (one per line)", args, true), field("Environment (KEY=VALUE per line; use ${secret:name} for tokens)", env, true)];
  const httpRows = [field("URL", url, true), field("Bearer token", bearer)];
  field("Agents", agentsBox, true); field("Projects", scopeWrap, true); field("Description", desc, true);
  const row = el("div", "full actions"); row.append(enL, save); f.append(row);
  const sync = () => { for (const r of stdioRows) r.hidden = type.value !== "stdio"; for (const r of httpRows) r.hidden = type.value !== "http"; };
  type.onchange = sync; sync();
  save.onclick = async () => {
    const envObj = {};
    for (const line of env.value.split("\n").map(l => l.trim()).filter(Boolean)) {
      const i = line.indexOf("="); if (i < 1) { toast(`Bad env line: ${line}`); return; }
      envObj[line.slice(0, i).trim()] = line.slice(i + 1).trim();
    }
    const spec = { type: type.value, command: command.value, args: args.value.split("\n").map(a => a.trim()).filter(Boolean),
      env: envObj, url: url.value, bearer_secret: bearer.value, description: desc.value, enabled: enabled.checked,
      agents: AGENTS.filter(a => agentCbs[a].checked), scope: scope.value() };
    try { await post("/api/mcp", { name: name.value, spec }); toast(`Saved ${name.value}`); loadConnections(); }
    catch (e) { toast(e.message); }
  };
  mcpFormRefs = { name, type, command, args, env, url, bearer, agentCbs, desc, enabled, scopeWrap, sync,
                  setScope: (v) => { scope = scopeSelect(v); scopeWrap.replaceChildren(scope); } };
  return f;
}

function fillMcpForm(name, s) {
  const r = mcpFormRefs; if (!r) return;
  r.name.value = name; r.type.value = s.type; r.command.value = s.command || ""; r.args.value = (s.args || []).join("\n");
  r.env.value = Object.entries(s.env || {}).map(([k, v]) => `${k}=${v}`).join("\n"); r.url.value = s.url || "";
  r.bearer.value = s.bearer_secret || ""; r.desc.value = s.description || ""; r.enabled.checked = s.enabled !== false;
  for (const a of AGENTS) if (!r.agentCbs[a].disabled) r.agentCbs[a].checked = (s.agents || []).includes(a);
  r.setScope(s.scope); r.sync(); r.name.scrollIntoView({ behavior: "smooth", block: "center" }); r.name.focus();
}

function tokenCard(data) {
  const card = el("div", "card");
  card.append(el("h3", null, "🔑 API tokens"), el("p", "why", "Credentials agents and MCP servers need. Given to the worker as an environment variable; reference one in a server as ${secret:name}."));
  const list = el("div"); card.append(list);
  const names = Object.keys(data.secrets);
  if (!names.length) list.append(el("div", "muted", "No tokens yet."));
  for (const name of names) {
    const t = data.secrets[name];
    const it = el("div", "item"); const top = el("div", "top");
    top.append(el("b", null, name), el("span", "mono muted", "$" + t.env), el("span", "pill s-ok", "set ✓"), el("span", "muted", scopeText(t.scope)));
    const acts = el("span", "acts");
    const edit = el("button", "btn sm ghost", "Edit / replace"); edit.onclick = () => fillTokenForm(name, t);
    const del = el("button", "btn sm bad", "Delete");
    del.onclick = async () => { if (!await askDecision(`Delete token '${name}' from Credential Manager? Servers that reference it will stop working.`)) return;
      await post(`/api/secrets/${name}/delete`); toast("Deleted"); loadConnections(); };
    acts.append(edit, del); top.append(acts); it.append(top);
    it.append(el("div", "muted", `${t.description || ""}${t.description ? " · " : ""}updated ${ago(t.updated)}`));
    list.append(it);
  }
  card.append(el("h5", "sec", "Add or replace a token"), tokenForm());
  return card;
}

let tokenRefs = null;
function tokenForm() {
  const f = el("div", "formgrid");
  const name = el("input"); name.placeholder = "github";
  const env = el("input"); env.placeholder = "GITHUB_TOKEN"; env.className = "mono";
  const value = el("input"); value.type = "password"; value.autocomplete = "new-password"; value.placeholder = "Paste the token (stored in Windows Credential Manager)";
  const desc = el("input"); desc.placeholder = "What it is for (e.g. read-only repo access)";
  let scope = scopeSelect("all"); const scopeWrap = el("div"); scopeWrap.append(scope);
  const save = el("button", "btn primary", "Save token");
  const field = (lbl, node, full) => { const d = el("div", full ? "full" : ""); d.append(el("label", null, lbl), node); f.append(d); };
  field("Name", name); field("Environment variable", env); field("Value", value, true); field("Description", desc, true); field("Projects", scopeWrap, true);
  const row = el("div", "full actions"); row.append(save); f.append(row);
  save.onclick = async () => {
    try {
      await post("/api/secrets", { name: name.value, env: env.value, value: value.value, description: desc.value, scope: scope.value() });
      value.value = ""; toast(`Saved ${name.value} to Credential Manager`); loadConnections();
    } catch (e) { toast(e.message); }
  };
  tokenRefs = { name, env, value, desc, setScope: (v) => { scope = scopeSelect(v); scopeWrap.replaceChildren(scope); } };
  return f;
}

function fillTokenForm(name, t) {
  const r = tokenRefs; if (!r) return;
  r.name.value = name; r.env.value = t.env; r.desc.value = t.description || ""; r.value.value = "";
  r.value.placeholder = "Leave empty to keep the current value"; r.setScope(t.scope); r.name.focus();
}

function discoverCard(data) {
  const card = el("div", "card");
  card.append(el("h3", null, "📥 Found in your other tools"), el("p", "why", "MCP servers already configured for Claude Desktop, Claude Code or Codex. Importing copies the server; inline tokens move into Credential Manager."));
  if (!data.discovered.length) card.append(el("div", "muted", "None found."));
  for (const d of data.discovered) {
    const it = el("div", "item"); const top = el("div", "top");
    top.append(el("b", null, d.name), el("span", "chip", d.source), el("span", "chip", d.type));
    if (d.inline_secrets.length) top.append(el("span", "pill s-wait", `${d.inline_secrets.length} inline token(s) → vault`));
    const acts = el("span", "acts");
    const imp = el("button", "btn sm" + (d.imported ? " ghost" : " primary"), d.imported ? "Imported" : "Import");
    imp.disabled = d.imported;
    imp.onclick = async () => { try { await post("/api/mcp/import", { source: d.source, name: d.name }); toast(`Imported ${d.name}`); loadConnections(); } catch (e) { toast(e.message); } };
    acts.append(imp); top.append(acts); it.append(top);
    it.append(el("div", "sub", d.type === "http" ? d.url : [d.command, ...d.args].join(" ")));
    card.append(it);
  }
  return card;
}
