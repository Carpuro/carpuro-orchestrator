/* Navigation preferences and the streamlined agent setup dialog. */
const NAV_IDS = { tasks: "navTasks", agents: "navAgents", workspace: "navWorkspace", context: "navContext", models: "navModels",
  connections: "navConn", new_task: "menuNewTask", new_terminal: "menuTerminal", add_agent: "menuAddAgent" };
const NAV_LABELS = { tasks: "Tasks", agents: "Agents", workspace: "Workspace", context: "Context", models: "Models & usage",
  connections: "Connections", new_task: "New task", new_terminal: "New terminal", add_agent: "Add agent" };
let navigationSettings = { items: Object.entries(NAV_LABELS).map(([id, label]) => ({ id, label, visible: true })) };
let navigationDefaults = navigationSettings.items.map(item => ({ ...item }));
let navigationDraft = [], navigationButtons = {};
let agentPresets = [], agentEditing = null;

function navigationLabel(id) { return (navigationSettings.items.find(i => i.id === id) || {}).label || NAV_LABELS[id] || id; }
const NAV_PATHS = {
  tasks: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="m7 9 1 1 2-2m2 1h5m-10 6 1 1 2-2m2 1h5"/>',
  agents: '<rect x="5" y="7" width="14" height="13" rx="3"/><path d="M12 3v4m-4 6h1m6 0h1m-7 4h6M2 12h3m14 0h3"/>',
  workspace: '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-13-2 20"/>',
  context: '<circle cx="5" cy="12" r="3"/><circle cx="18" cy="5" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8 11 7-5m-7 7 7 5"/>',
  models: '<path d="M4 20V10m8 10V4m8 16v-7M2 20h20"/>',
  connections: '<path d="m8 12-2-2a4 4 0 0 1 6-6l3 3m1 5 2 2a4 4 0 0 1-6 6l-3-3m0-2 6-6"/>',
  new_task: '<path d="M12 4v16M4 12h16"/>',
  new_terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
  add_agent: '<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a6 6 0 0 1 12 0v2m4-12v8m-4-4h8"/>',
};
function navigationIcon(id) {
  const icon = el("span", "nav-icon"); icon.setAttribute("aria-hidden", "true");
  icon.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">' + (NAV_PATHS[id] || NAV_PATHS.tasks) + '</svg>';
  return icon;
}
function renderNavigationTitle(id) { $("menuCurrent").replaceChildren(navigationIcon(id), document.createTextNode(navigationLabel(id))); }

function applyNavigation(settings) {
  navigationSettings = settings;
  const host = $("menuLinks");
  for (const item of settings.items) {
    const button = navigationButtons[item.id];
    if (!button) continue;
    const description = button.querySelector("small");
    const title = el("span", "nav-entry"); title.append(navigationIcon(item.id), document.createTextNode(item.label));
    button.replaceChildren(title);
    if (description) button.append(description);
    host.append(button);
  }
  renderNavigationTitle(view);
  $("workspaceShortcut").replaceChildren(navigationIcon("workspace"), document.createTextNode(" " + navigationLabel("workspace")));
  $("workspaceShortcut").hidden = !settings.items.find(i => i.id === "workspace").visible;
  $("newBtn").replaceChildren(navigationIcon("new_task"), document.createTextNode(" " + navigationLabel("new_task")));
  $("newBtn").hidden = !settings.items.find(i => i.id === "new_task").visible;
  if (typeof updateTasksTabBadge === "function") updateTasksTabBadge();
  filterNavigation($("menuSearch").value.toLowerCase());
}

function filterNavigation(query) {
  for (const item of navigationSettings.items) {
    const button = navigationButtons[item.id];
    if (button) button.hidden = !item.visible || !button.textContent.toLowerCase().includes(query);
  }
}

function renderNavigationDraft() {
  const host = $("navSettingRows"); host.replaceChildren();
  navigationDraft.forEach((item, index) => {
    const row = el("div", "nav-setting");
    const visible = el("input"); visible.type = "checkbox"; visible.checked = item.visible;
    visible.disabled = item.id === "tasks"; visible.setAttribute("aria-label", `Show ${NAV_LABELS[item.id]}`);
    visible.onchange = () => item.visible = visible.checked;
    const label = el("input"); label.type = "text"; label.value = item.label; label.maxLength = 40;
    label.setAttribute("aria-label", `Label for ${NAV_LABELS[item.id]}`); label.oninput = () => item.label = label.value;
    const moves = el("span", "moves");
    for (const [direction, text] of [[-1, "↑"], [1, "↓"]]) {
      const button = el("button", "btn sm", text); button.disabled = index + direction < 0 || index + direction >= navigationDraft.length;
      button.setAttribute("aria-label", `Move ${item.label} ${direction < 0 ? "up" : "down"}`);
      button.onclick = () => {
        [navigationDraft[index], navigationDraft[index + direction]] = [navigationDraft[index + direction], navigationDraft[index]];
        renderNavigationDraft();
      };
      moves.append(button);
    }
    row.append(visible, label, moves); host.append(row);
  });
}

function openNavigationSettings() {
  $("appMenu").open = false;
  $("themeSelect").value = window.nexoTheme.get();
  if ($("desktopNotifyToggle")) {
    $("desktopNotifyToggle").checked = desktopNotificationsEnabled();
    updateDesktopNotifyStatus();
  }
  navigationDraft = navigationSettings.items.map(item => ({ ...item }));
  $("navSettingsError").textContent = ""; renderNavigationDraft(); $("navSettingsDlg").showModal();
}

function resetAgentForm() {
  for (const id of ["aName", "aDisplay", "aWorker", "aReviewer", "aModelArgs", "aModels", "aHint", "aLogo"]) $(id).value = "";
  $("aName").readOnly = false; $("aVia").value = "stdin";
  $("aAdvanced").open = false; $("aPreview").hidden = true; $("aSetupNote").hidden = true;
  $("aTest").checked = true; $("aTest").disabled = false; $("aErr").textContent = "";
}

function agentSaveLabel() {
  return agentEditing ? "Save changes" : $("aTest").checked ? "Add & test" : "Add agent";
}

function populateAgent(spec, key) {
  $("aName").value = key || ""; $("aDisplay").value = spec.display || "";
  $("aWorker").value = (spec.worker || []).join("\n");
  $("aReviewer").value = (spec.reviewer || []).join("\n");
  $("aVia").value = spec.prompt_via || "stdin";
  $("aModelArgs").value = (spec.model_args || []).join("\n");
  $("aModels").value = (spec.models || []).join(", "); $("aLogo").value = spec.logo || "";
  $("aHint").value = spec.login_hint || `Run \`${spec.executable || key || "your CLI"}\` in a terminal and sign in`;
}

function previewAgent(spec, custom = false) {
  const root = $("aPreview"); root.replaceChildren(); root.hidden = false;
  if (spec.logo) {
    const mark = el("img", "agent-watermark"); mark.src = `/logos/${spec.logo}.svg`; mark.alt = ""; root.append(mark);
  }
  const tile = el("span", "logo lg");
  if (spec.logo) { const image = el("img"); image.src = `/logos/${spec.logo}.svg`; image.alt = ""; tile.append(image); }
  else tile.append(el("span", "mono", "+"));
  const text = el("div"); text.append(el("b", null, spec.display || "Custom CLI"),
    el("p", null, custom ? "Configure a headless command below." : spec.installed ? "Detected on this machine · ready to connect" : "Add now, then install and sign in to start tasks."));
  root.append(tile, text);
  const note = $("aSetupNote"); note.replaceChildren(); note.hidden = custom || !!spec.installed || !spec.install;
  if (!note.hidden) {
    note.append(el("b", null, "Installation"), el("div", null, "This CLI is not on PATH. Nexo saves its configuration; installation is a separate step."));
    const command = el("div", "agent-install"), copy = el("button", "btn sm", "Copy");
    copy.type = "button"; copy.onclick = async () => {
      try { await navigator.clipboard.writeText(spec.install); copy.textContent = "Copied"; }
      catch (e) { $("aErr").textContent = "Select and copy the install command shown above."; }
    };
    command.append(el("code", null, spec.install), copy); note.append(command);
  }
}

function restoreAgentSetup() {
  const panel = $("agentSetupPanel");
  if (panel && panel.parentElement !== $("addAgentDlg")) $("addAgentDlg").append(panel);
}

function openAddAgent(name = null) {
  if (typeof name === "string") { librarySelected = name; libraryTab = "setup"; }
  else { librarySelected = null; libraryTab = "account"; }
  setView("agents");
}

function beginAgentSetup(item, host) {
  resetAgentForm(); agentEditing = item.registered ? item.name : null;
  const spec = item.registered ? item.spec : item.custom ? {} : agentPresets.find(p => p.key === item.name) || item;
  populateAgent(spec, item.custom ? "" : item.name);
  $("aName").readOnly = !!agentEditing;
  $("aAdvanced").open = !!item.custom || !!agentEditing;
  previewAgent({ ...spec, installed: !!(item.health || item).installed }, !!item.custom);
  if (!item.custom && !(item.health || item).installed) { $("aTest").checked = false; $("aTest").disabled = true; }
  $("aSave").disabled = false; $("aSave").textContent = agentSaveLabel();
  $("aCancel").textContent = "Back";
  host.append($("agentSetupPanel"));
}

function selectAgentPreset() {
  const value = $("aPreset").value;
  resetAgentForm(); $("aSave").disabled = !value;
  $("aSave").textContent = agentSaveLabel();
  if (!value) return;
  if (value === "__custom") {
    previewAgent({}, true); $("aAdvanced").open = true; $("aName").focus(); return;
  }
  const preset = agentPresets.find(p => p.key === value);
  if (!preset) return;
  populateAgent(preset, preset.key); previewAgent(preset);
  if (!preset.installed) { $("aTest").checked = false; $("aTest").disabled = true; }
  $("aSave").textContent = agentSaveLabel();
}

async function saveAgentSetup() {
  const lines = id => $(id).value.split("\n").map(s => s.trim()).filter(Boolean);
  const name = $("aName").value.trim().toLowerCase(), button = $("aSave");
  if (!agentEditing && catalog[name]) { $("aErr").textContent = "That agent already exists. Open its card and choose Edit configuration."; return; }
  const spec = { display: $("aDisplay").value, worker: lines("aWorker"), reviewer: lines("aReviewer"), prompt_via: $("aVia").value,
    model_args: lines("aModelArgs"), models: $("aModels").value.split(",").map(s => s.trim()).filter(Boolean),
    login_hint: $("aHint").value, logo: $("aLogo").value };
  const test = $("aTest").checked;
  button.disabled = true; button.textContent = "Saving…"; $("aErr").textContent = "";
  try {
    const result = await post("/api/custom-agents", { name, spec });
    await loadCatalog(); libraryTab = "account"; restoreAgentSetup(); toast(`${NAMES[name] || name} saved`);
    if (view === "agents") await loadAgentLibrary();
    if (test && (agentInfo[result.name] || {}).installed) {
      try { await post(`/api/agents/${result.name}/verify`); toast(`${NAMES[name] || name} saved · testing connection…`); }
      catch (e) { toast(`Agent saved; connection test could not start: ${e.message}`); }
    }
  } catch (e) { $("aErr").textContent = e.message; }
  finally { button.disabled = false; button.textContent = agentSaveLabel(); }
}

function initInterface() {
  $("themeSelect").onchange = event => window.nexoTheme.set(event.target.value);
  window.addEventListener('nexo-theme-change', () => {
    $("themeSelect").value = window.nexoTheme.get();
    if (view === "context" && typeof draw === "function") draw();
  });
  for (const [key, id] of Object.entries(NAV_IDS)) navigationButtons[key] = $(id);
  api("/api/navigation").then(data => { navigationDefaults = data.defaults; applyNavigation({ items: data.items }); })
    .catch(() => applyNavigation(navigationSettings));
  $("menuCustomize").onclick = openNavigationSettings;
  $("navCancel").onclick = () => $("navSettingsDlg").close();
  $("navRestore").onclick = () => { navigationDraft = navigationDefaults.map(i => ({ ...i })); renderNavigationDraft(); };
  $("navSave").onclick = async () => {
    $("navSave").disabled = true;
    try {
      const settings = await post("/api/navigation", { items: navigationDraft });
      applyNavigation(settings); $("navSettingsDlg").close(); toast("Navigation saved");
    } catch (e) { $("navSettingsError").textContent = e.message; }
    finally { $("navSave").disabled = false; }
  };
  $("aPreset").onchange = selectAgentPreset;
  $("aTest").onchange = () => $("aSave").textContent = agentSaveLabel();
  $("aCancel").onclick = () => { restoreAgentSetup(); libraryTab = "account"; renderLibraryDetail(); };
  $("aSave").onclick = saveAgentSetup;
  if ($("desktopNotifyToggle")) {
    $("desktopNotifyToggle").checked = desktopNotificationsEnabled();
    $("desktopNotifyToggle").onchange = async () => {
      const enabled = $("desktopNotifyToggle").checked;
      prefSet("nexo.desktopNotifications", enabled ? "on" : "off");
      if (enabled && typeof Notification !== "undefined" && Notification.permission === "default" && typeof Notification.requestPermission === "function") {
        try { await Notification.requestPermission(); } catch (e) {}
      }
      updateDesktopNotifyStatus();
    };
  }
  if (typeof window !== "undefined" && typeof setInterval === "function") {
    setInterval(updateLiveStripTimers, 1000);
  }
}

let libraryItems = [], librarySelected = null, libraryTab = "account", libraryHarnesses = {}, libraryModels = {};

// Who makes each CLI and what it is for (shown in the detail header).
const AGENT_ABOUT = {
  claude: ["Anthropic", "Agentic coding in the terminal; uses your Claude plan."],
  codex: ["OpenAI", "Coding agent with sandboxed execution; uses your ChatGPT plan."],
  kimi: ["Moonshot AI", "Kimi Code CLI with long-context models."],
  aider: ["Open source", "Git-aware pair programming; bring your own API keys."],
  continue: ["Continue", "Open-source CLI agent; models through your own keys."],
  auggie: ["Augment Code", "Agent CLI built on Augment's codebase context engine."],
  cline: ["Open source", "Autonomous coding agent, now as a CLI."],
  gemini: ["Google", "Gemini CLI; works with a Google account or an API key."],
  copilot: ["GitHub", "Copilot in the terminal; uses your Copilot subscription."],
  qwen: ["Alibaba · Qwen", "Qwen Code CLI, tuned for Qwen coder models."],
  opencode: ["Open source", "Terminal agent that works with many model providers."],
  cursor: ["Cursor", "Cursor's agent from the command line; uses your Cursor plan."],
  goose: ["Block · open source", "Extensible agent with MCP-based tools."],
  amp: ["Sourcegraph", "Amp agentic coding from the terminal."],
};
const LIBRARY_GROUPS = [["mine", "Your agents"], ["installed", "Installed on this PC"], ["missing", "Not installed"]];

function libraryGroup(item) { return item.registered ? "mine" : item.installed ? "installed" : "missing"; }

function libraryStatus(item) {
  if (item.custom) return { text: "Template", cls: "s-idle" };
  if (!item.registered) return item.installed ? { text: "Installed", cls: "s-ok" } : { text: "Not installed", cls: "s-idle" };
  const state = agentState(item.health);
  const cls = { ready: "s-ok", signed_in: "s-ok", unverified: "s-wait", signed_out: "s-bad", missing: "s-idle", verifying: "s-run" }[state] || "s-idle";
  return { text: STATE_TEXT[state] || "Not checked", cls };
}

async function loadAgentLibrary() {
  restoreAgentSetup();
  const root = $("agentsView"); root.replaceChildren(el("div", "empty", "Loading agents…"));
  try {
    const [registered, presets, harnesses, modelInfo, availability] = await Promise.all([
      api("/api/catalog"), api("/api/agent-presets"), api("/api/harnesses"), api("/api/models"), api("/api/agents")]);
    libraryHarnesses = harnesses; libraryModels = modelInfo;
    const health = Object.fromEntries(availability.map(a => [a.name, a]));
    libraryItems = registered.map(a => ({ ...a, registered: true, health: health[a.name] || {} }));
    for (const p of presets) if (!p.added) libraryItems.push({ ...p, name: p.key, logo: `/logos/${p.logo}.svg`, registered: false });
    libraryItems.push({name: "__custom", display: "Custom CLI", custom: true, registered: false});
    agentPresets = presets;
    if (!libraryItems.some(a => a.name === librarySelected)) librarySelected = libraryItems.find(a => !a.registered)?.name || libraryItems[0]?.name;
    root.replaceChildren();
    const head = el("div", "library-head");
    const title = el("h2"); title.append("Agents ", el("span", "muted", String(libraryItems.length - 1)));
    const search = el("input"); search.type = "search"; search.placeholder = "Search agents…"; search.setAttribute("aria-label", "Search agents");
    search.oninput = () => renderLibraryList(search.value);
    head.append(title, search); root.append(head);
    const layout = el("div", "agent-library"), list = el("div", "agent-library-list"), detail = el("div", "agent-library-detail");
    list.id = "libraryList"; detail.id = "libraryDetail"; layout.append(list, detail); root.append(layout);
    renderLibraryList(""); renderLibraryDetail();
  } catch (e) {
    const retry = el("button", "btn", "Retry agents"); retry.onclick = loadAgentLibrary;
    root.replaceChildren(el("div", "err", e.message), retry);
  }
}
function libraryLogo(item, size = "") {
  const tile = el("span", "logo" + (size ? " " + size : ""));
  if (item.logo) { const image = el("img"); image.src = item.logo; image.alt = ""; tile.append(image); }
  else tile.append(el("span", "monogram", item.custom ? "+" : (item.display || "?").slice(0, 1)));
  return tile;
}
function renderLibraryList(query) {
  const list = $("libraryList"); list.replaceChildren();
  const q = query.toLowerCase();
  const match = libraryItems.filter(a => !a.custom && a.display.toLowerCase().includes(q));
  for (const [group, label] of LIBRARY_GROUPS) {
    const items = match.filter(a => libraryGroup(a) === group);
    if (!items.length) continue;
    list.append(el("div", "library-group", label));
    for (const item of items) list.append(libraryRow(item, query));
  }
  const custom = libraryItems.find(a => a.custom);
  if (custom && "custom cli".includes(q)) list.append(libraryRow(custom, query));
  if (!list.children.length) list.append(el("p", "small", "No matching agents"));
}
function libraryRow(item, query) {
  const button = el("button", "library-row" + (item.name === librarySelected ? " on" : "") + (item.custom ? " custom" : ""));
  const st = libraryStatus(item);
  button.append(libraryLogo(item), el("span", "library-name", item.custom ? "Custom CLI" : item.display));
  if (item.registered && typeof usageShort === "function") {
    const short = usageShort(item.name);
    if (short.text) button.append(el("span", "pct " + short.level, short.text));
  }
  if (!item.custom) button.append(el("span", "pill " + st.cls, st.text));
  button.title = item.custom ? "Describe any other headless coding CLI" : `${item.display} · ${st.text}`;
  button.onclick = () => {
    librarySelected = item.name; libraryTab = item.custom ? "setup" : "account";
    renderLibraryList(query); renderLibraryDetail();
  };
  return button;
}

async function runInstallInTerminal(command) {
  setView("workspace");
  const sel = $("wsTarget");
  for (let i = 0; i < 30 && ![...sel.options].some(o => o.value); i++) await new Promise(r => setTimeout(r, 100));
  if (!wsTarget) {
    const first = [...sel.options].find(o => o.value);
    if (!first) { toast("Pick a repository in Workspace, then try again"); return; }
    sel.value = first.value; await openWorkspaceTarget(wsParseTarget(first.value));
  }
  await newWorkspaceTerminal();
  const id = wsActiveTerminal;
  // Typed, not executed: the owner reviews the command and presses Enter.
  setTimeout(() => post(`/api/terminals/${id}/input`, { data: command }).catch(e => toast(e.message)), 900);
  toast("Install command typed in the terminal: review it and press Enter to run");
}

function libraryHeader(item) {
  const st = libraryStatus(item), about = AGENT_ABOUT[item.name] || [];
  const hero = el("div", "library-hero");
  const text = el("div", "library-hero-text");
  const name = el("div", "library-hero-title"); name.append(el("h3", null, item.display), el("span", "pill " + st.cls, st.text));
  text.append(name);
  if (about.length) text.append(el("p", "library-about", `${about[0]} · ${about[1]}`));
  const h = item.health || {};
  if (item.registered && (h.version || h.path)) text.append(el("p", "small mono", [h.version, h.path].filter(Boolean).join(" · ")));
  hero.append(libraryLogo(item, "lg"), text);
  return hero;
}

function libraryActions(item) {
  const row = el("div", "library-actions");
  const button = (label, cls, fn) => { const b = el("button", "btn " + cls, label); b.onclick = fn; row.append(b); return b; };
  if (item.registered) {
    if (agentInfo[item.name] && agentInfo[item.name].installed) {
      button("Test connection", "primary", async () => {
        try { await post(`/api/agents/${item.name}/verify`); toast(`Testing ${item.display}…`); setTimeout(loadAgentLibrary, 4000); }
        catch (e) { toast(e.message); }
      });
    }
    button(item.builtin ? "Status & sign-in" : "Status, sign-in & remove", "", () => { openAgent = item.name; renderAgentDialog(); $("agentDlg").showModal(); });
    if (!item.builtin) button("Edit configuration", "", () => { libraryTab = "setup"; renderLibraryDetail(); });
  } else if (item.installed) {
    button("Add this agent", "primary", () => { libraryTab = "setup"; renderLibraryDetail(); });
  } else {
    button("Add anyway", "", () => { libraryTab = "setup"; renderLibraryDetail(); });
  }
  return row;
}

function installCard(item) {
  const card = el("div", "install-card");
  card.append(el("div", "install-title", "Install"), el("p", "small", `${item.display} is not on this PC yet. Install it, then check again.`));
  const line = el("div", "install-line"); const code = el("code", null, item.install);
  const copy = el("button", "btn sm", "Copy");
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(item.install); copy.textContent = "Copied ✓"; setTimeout(() => copy.textContent = "Copy", 1500); }
    catch (e) { toast("Copy failed: select the command instead"); }
  };
  line.append(code, copy); card.append(line);
  const acts = el("div", "library-actions");
  const run = el("button", "btn primary", "Run in terminal"); run.onclick = () => runInstallInTerminal(item.install).catch(e => toast(e.message));
  const check = el("button", "btn", "Check again"); check.onclick = loadAgentLibrary;
  const later = el("button", "btn ghost", "Add anyway"); later.onclick = () => { libraryTab = "setup"; renderLibraryDetail(); };
  acts.append(run, check, later); card.append(acts);
  return card;
}

function renderLibraryDetail() {
  restoreAgentSetup();
  const item = libraryItems.find(a => a.name === librarySelected), root = $("libraryDetail"); root.replaceChildren();
  if (!item) return;
  if (item.builtin && libraryTab === "setup") libraryTab = "account";
  if (libraryTab === "health") libraryTab = "account";
  if (item.custom) {
    root.append(libraryHeader({ ...item, display: "Custom CLI" }),
      el("p", "library-about", "Describe any headless coding CLI: its command template, how it receives the prompt and how to sign in."));
    beginAgentSetup(item, root); return;
  }
  root.append(libraryHeader(item));
  if (!item.registered && !item.installed && item.install && libraryTab !== "setup") root.append(installCard(item));
  else if (libraryTab !== "setup") root.append(libraryActions(item));

  const tabs = el("div", "library-tabs");
  const defs = [["account", "Overview"], ["models", "Models"], ["harness", "Harness"], ...(!item.builtin ? [["setup", item.registered ? "Configuration" : "Set up"]] : [])];
  for (const [id, label] of defs) {
    const b = el("button", libraryTab === id ? "on" : "", label);
    b.onclick = () => { libraryTab = id; renderLibraryDetail(); }; tabs.append(b);
  }
  root.append(tabs);
  const h = item.health || {}, harness = libraryHarnesses[item.name];
  if (libraryTab === "setup" && !item.builtin) { beginAgentSetup(item, root); return; }
  if (libraryTab === "account") {
    if (!item.registered) {
      root.append(el("p", "small", item.installed
        ? "Detected on this PC. Add it to give it tasks with worktrees, review, checks and context."
        : "Not detected on this PC. Usage, health and models appear after it is installed and added."));
    } else {
      if (h.login_hint && ["signed_out", "unverified"].includes(agentState(h))) root.append(el("p", "small", "Sign in: " + h.login_hint));
      if (h.verify_detail) root.append(el("p", "small", `Last connection check: ${h.verify_detail}`));
      if (typeof usageData !== "undefined" && usageData && usageData.agents[item.name]) root.append(el("h4", null, "Usage"), usageBars(item.name));
    }
  } else if (libraryTab === "models") {
    const configured = (libraryModels[item.name] || {}).models || [];
    root.append(el("p", "small", configured.length ? "Models: " + configured.join(" · ")
      : item.registered ? "Uses the CLI's own default model." : "Model list appears after the agent is added and signed in."));
    const effort = (libraryModels[item.name] || {}).efforts || [];
    if (effort.length) root.append(el("p", "small", "Reasoning effort: " + effort.join(" · ")));
  } else {
    root.append(el("p", "small", "The harness is Nexo's adapter: it sends prompts to the CLI and runs worktrees, checks, review and approval around it."));
    const spec = harness || item;
    root.append(el("h4", null, "Worker command"), el("pre", null, (spec.worker || []).join(" ") || "—"),
      el("h4", null, "Reviewer command"), el("pre", null, (spec.reviewer || []).join(" ") || "—"),
      el("p", "small", "Prompt input: " + (spec.prompt_via || "CLI default")),
      el("p", "small", harness ? harness.restrictions : "Preset template: verify the flags against your installed CLI version."));
    if (harness) root.append(el("p", "small", harness.workflow), el("p", "small", harness.tools));
  }
}

// ---------------------------------------------------------------- workers board
// Every worker in one place: agent worktrees (`nexo work start`, interactive
// Claude/Codex/Kimi sessions) and running Nexo tasks. The board shows how many
// there are and the live state of each; clicking one opens its full panel.
let workItems = [], workSummary = null, workCoord = { claims: [], messages: [] }, selectedWork = null;
const WORK_STATE_CLASS = (s) => /review/.test(s) || s === "submitted" ? "s-review"
  : s === "editing" || s === "starting" || /^(working|checking|queued)/.test(s) ? "s-run pulse"
  : ["ready to merge", "awaiting approval", "awaiting_approval"].includes(s) ? "s-wait"
  : ["merged", "done"].includes(s) ? "s-ok"
  : ["missing", "stalled", "orphaned", "failed", "error", "merge_failed"].includes(s) ? "s-bad" : "s-idle";

async function loadWorkBoard() {
  const [data, coordData] = await Promise.all([api("/api/workers"), api("/api/coord").catch(() => workCoord)]);
  workItems = data.workers; workSummary = data.summary; workCoord = coordData;
  if (listMode === "history") await loadHistory();
  renderLevels();
  if (selectedWork && view === "tasks") {
    const cur = workItems.find(w => w.id === selectedWork);
    if (cur && !(document.activeElement && document.activeElement.closest("#detail"))) renderWorkPanel(cur);
  }
}

// ---------------------------------------------------------------- list by level: Current / History
// The left column groups everything by project (the top level; objectives come next, see
// docs/objectives.md). "Current" shows what is open (agent work and unfinished tasks);
// "History" shows what was closed (merged, abandoned, rejected, no changes, failed).
const CLOSED_TASK = new Set(["merged", "rejected", "cancelled"]);
// Errors, empty outcomes and interrupted tasks stay in Current, in "Needs attention" (shown first).
const ATTENTION_TASK = new Set(["failed", "error", "merge_failed", "no_changes", "interrupted"]);
const needsAttention = (t) => ATTENTION_TASK.has(t.status) && !t.running;
const prefGet = (k, d) => { try { return localStorage.getItem(k) || d; } catch (e) { return d; } };
const prefSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* private window */ } };
let listMode = prefGet("nexo.listMode", "current");
let collapsedProjects = new Set(JSON.parse(prefGet("nexo.collapsedProjects", "[]")));
let historyWork = [];
let projectData = [], objectiveData = [];
let projectLoadError = null;
const sameRepo = (a, b) => String(a).replaceAll("\\", "/").replace(/\/$/, "").toLowerCase() === String(b).replaceAll("\\", "/").replace(/\/$/, "").toLowerCase();

async function loadObjectiveData() {
  try {
    [projectData, objectiveData] = await Promise.all([api("/api/projects?archived=1"), api("/api/objectives")]);
    projectLoadError = null;
  } catch (e) {
    projectLoadError = e;
    console.error("Could not load projects", e);
    renderLevels();
    throw e;
  }
}

let projectCheckPrefill = null;
function prefillProject() {
  const project = projectData.find(p => !p.archived && p.repos.some(r => sameRepo(r, repoValue())));
  const check = $("cCheck");
  if (!check.value || check.value === projectCheckPrefill) check.value = project ? project.check_cmd : "";
  projectCheckPrefill = project ? project.check_cmd : "";
  const select = $("cObjective"), previous = select.value;
  select.replaceChildren(new Option("Unplanned", ""));
  for (const o of objectiveData.filter(o => project && o.project_id === project.id && o.status === "active"))
    select.append(new Option(o.title, o.id));
  if ([...select.options].some(o => o.value === previous)) select.value = previous;
}

function editProject(project) {
  selectedObjective = null; $("detail").classList.remove("objective-layout");
  selected = null; selectedWork = null; detail = null;
  const box = $("detail"); box.replaceChildren();
  const form = el("form", "card");
  form.append(el("h2", null, "Project settings"), el("p", "muted", project.repos.join(" · ")));
  const field = (label, value) => {
    const wrapper = el("label", null, label), input = el("input"); input.value = value;
    wrapper.append(input); form.append(wrapper); return input;
  };
  const name = field("Name", project.name); name.required = true;
  const check = field("Check command", project.check_cmd);
  const autoFixWrap = el("div", "project-severities");
  autoFixWrap.append(el("span", "muted", "Auto-fix review severities"));
  const activeSevs = new Set(Array.isArray(project.review_auto_fix) ? project.review_auto_fix : ["P0", "P1"]);
  const sevBoxes = {};
  for (const sev of ["P0", "P1", "P2", "P3"]) {
    const lbl = el("label", "toggle"), cb = el("input");
    cb.type = "checkbox"; cb.checked = activeSevs.has(sev);
    lbl.append(cb, " " + sev); autoFixWrap.append(lbl); sevBoxes[sev] = cb;
  }
  form.append(autoFixWrap);
  const error = el("p", "err"), save = el("button", "btn primary", "Save project"); save.type = "submit";
  const cancel = el("button", "btn", "Cancel"); cancel.type = "button";
  cancel.onclick = () => box.replaceChildren(el("div", "empty", "Select a task, or start a new one."));
  form.append(error, save, cancel); box.append(form);
  const actions = el("div", "project-actions");
  const archive = el("button", "btn", project.archived ? "Restore project" : "Archive project");
  const remove = el("button", "btn danger", "Delete project");
  archive.type = remove.type = "button";
  const act = async action => {
    archive.disabled = remove.disabled = true;
    try {
      await post(`/api/projects/${project.id}/${action}`, {confirm_name:project.name});
      await loadObjectiveData(); renderLevels();
      box.replaceChildren(el("div", "empty", action === "archive" ? "Project archived. Restore it from History > Archived projects." :
        action === "restore" ? "Project restored to Current." : "Project deleted. Task history and repository files were kept."));
    } catch (e) {
      error.textContent = e.message;
      archive.disabled = remove.disabled = false;
    }
  };
  archive.onclick = () => act(project.archived ? "restore" : "archive");
  let confirming = false;
  remove.onclick = () => {
    if (confirming) return act("delete");
    confirming = true; remove.textContent = `Delete ${project.name}?`;
    error.textContent = "Click again to delete this project's settings and objectives. Task history and repository files will be kept.";
  };
  actions.append(archive, remove); form.append(actions);
  form.onsubmit = async e => {
    e.preventDefault(); save.disabled = true;
    try {
      const review_auto_fix = ["P0", "P1", "P2", "P3"].filter(s => sevBoxes[s].checked);
      const result = await post(`/api/projects/${project.id}`, {name:name.value, check_cmd:check.value, review_auto_fix});
      await loadObjectiveData(); renderLevels(); toast("Project saved"); editProject(result);
    } catch (e) { error.textContent = e.message; save.disabled = false; }
  };
}

async function editObjective(project, objective = null) {
  selectedObjective = null; $("detail").classList.remove("objective-layout");
  selected = null; selectedWork = null; detail = null;
  const box = $("detail"); box.replaceChildren();
  const form = el("form", "card");
  form.append(el("h2", null, objective ? "Edit objective" : "Create objective"), el("p", "muted", project.name));
  const field = (label, tag, value, type = "text") => {
    const wrapper = el("label", null, label), input = el(tag); input.value = value || "";
    if (tag === "input") input.type = type;
    wrapper.append(input); form.append(wrapper); return input;
  };
  const title = field("Title", "input", objective?.title); title.required = true;
  const why = field("Why", "textarea", objective?.why);
  const target = field("Target date", "input", objective?.target_date, "date");
  const status = field("Status", "select", "");
  for (const s of ["active", "done", "dropped"]) status.append(new Option(s, s));
  status.value = objective?.status || "active";
  const criteria = (objective?.criteria || []).map(c => ({...c}));
  const criterionBox = el("div"); form.append(el("h5", "sec", "Success criteria"), criterionBox);
  const renderCriteria = () => {
    criterionBox.replaceChildren();
    criteria.forEach((c, i) => {
      const row = el("div", "checks"), met = el("input"), text = el("input"), remove = el("button", "btn sm", "Remove");
      met.type = "checkbox"; met.checked = c.met; met.setAttribute("aria-label", `Criterion ${i + 1} met`);
      met.onchange = () => c.met = met.checked;
      text.value = c.text; text.required = true; text.setAttribute("aria-label", `Criterion ${i + 1}`); text.oninput = () => c.text = text.value;
      remove.type = "button"; remove.onclick = () => { criteria.splice(i, 1); renderCriteria(); };
      row.append(met, text, remove); criterionBox.append(row);
    });
  };
  renderCriteria();
  const add = el("button", "btn sm", "+ Criterion"); add.type = "button";
  add.onclick = () => { criteria.push({text:"", met:false}); renderCriteria(); }; form.append(add);
  const links = [];
  const linked = (kind, item) => (objective?.[kind] || []).some(r => r.id === item.id);
  const error = el("p", "err");
  const save = el("button", "btn primary", "Save objective"); save.type = "submit"; save.disabled = true;
  form.append(el("h5", "sec", "Linked tasks and work"));
  box.append(form);
  try {
    const [allTasks, allWork] = await Promise.all([api("/api/tasks"), api("/api/work?all=1")]);
    for (const [kind, items] of [["tasks", allTasks], ["work", allWork]]) {
      for (const item of items.filter(i => project.repos.some(r => sameRepo(r, i.repo)))) {
        const label = el("label", "toggle"), input = el("input"); input.type = "checkbox"; input.checked = linked(kind, item);
        label.append(input, document.createTextNode(`${item.title || item.intent || firstLine(item.task)} · ${item.status}`));
        form.append(label); links.push({kind, item, input});
      }
    }
    save.disabled = false;
  } catch (e) { error.textContent = e.message; }
  const cancel = el("button", "btn", "Cancel"); cancel.type = "button";
  cancel.onclick = () => { box.replaceChildren(el("div", "empty", "Select a task, or start a new one.")); };
  form.append(error, save, cancel);
  form.onsubmit = async e => {
    e.preventDefault(); save.disabled = true;
    const body = {project_id:project.id, title:title.value, why:why.value, target_date:target.value || null, status:status.value, criteria};
    for (const kind of ["tasks", "work"]) {
      body[`link_${kind}`] = links.filter(l => l.kind === kind && l.input.checked).map(l => l.item.id);
      body[`unlink_${kind}`] = links.filter(l => l.kind === kind && !l.input.checked && linked(kind, l.item)).map(l => l.item.id);
    }
    try {
      const result = await post(objective ? `/api/objectives/${objective.id}` : "/api/objectives", body);
      await loadObjectiveData(); renderLevels(); toast("Objective saved"); editObjective(project, result);
    } catch (e) { error.textContent = e.message; save.disabled = false; }
  };
}
// Objective workspace. Keep the detail node stable while polling the board.
let selectedObjective = null, objectiveDrag = false, objectiveLoad = 0;

function objectivePalette(objective) {
  const number = /^O(\d+)\b/i.exec(objective.title || "");
  // Numbered objectives keep their color even when renamed or reordered.
  const seed = number ? Math.max(0, Number(number[1]) - 1) :
    [...String(objective.id)].reduce((hash, char) => (hash * 31 + char.charCodeAt(0)) >>> 0, 0);
  return ["indigo", "violet", "green", "amber"][seed % 4];
}

function colorObjective(node, objective) {
  const color = objectivePalette(objective);
  node.style.setProperty("--objective-color", `var(--${color}-9)`);
  node.style.setProperty("--objective-tint", `var(--${color}-a3)`);
}

const objectiveDrafts = new Map();
const objectivePlans = new Map();
const discardedPlanJobs = new Set();

function cancelObjectivePlan(id) {
  const job = objectivePlans.get(id);
  if (!job) return;
  job.state = "discarded";
  clearTimeout(job.timer);
  if (job.id) discardedPlanJobs.add(job.id);
  renderObjectivePage();
}

async function pollObjectivePlan(id, job) {
  if (objectivePlans.get(id) !== job || job.state !== "running") return;
  try {
    const result = await api(`/api/objectives/${id}/plan/${job.id}`);
    if (objectivePlans.get(id) !== job || job.state !== "running") return;
    Object.assign(job, result);
    if (result.state === "done") {
      const existing = objectiveDrafts.get(id) || [];
      objectiveDrafts.set(id, [...existing, ...result.drafts.filter(d => !existing.some(e => e.criterion_index === d.criterion_index))]);
    }
    if (job.state === "running") job.timer = setTimeout(() => pollObjectivePlan(id, job), 2000);
  } catch (e) {
    if (job.state !== "running") return;
    job.state = "error"; job.error = `Could not check planning progress: ${e.message}`;
  }
  renderObjectivePage();
}

async function startObjectivePlan(objective, indices) {
  if (objectivePlans.get(objective.id)?.state === "running") return;
  const existing = objectiveDrafts.get(objective.id) || [];
  const wanted = indices.filter(i => !existing.some(d => d.criterion_index === i));
  if (!wanted.length) return;
  const job = {state:"running", count:wanted.length, elapsed:0, planner:"advisor", messages:[]};
  objectivePlans.set(objective.id, job); renderObjectivePage();
  try {
    const result = await post(`/api/objectives/${objective.id}/plan`, {criteria:wanted});
    job.id = result.job;
    if (job.state === "discarded" || discardedPlanJobs.has(job.id)) {
      discardedPlanJobs.add(job.id); job.state = "discarded";
      job.error = "Planning results discarded. The advisor may still be finishing; try again later.";
      renderObjectivePage(); return;
    }
    await pollObjectivePlan(objective.id, job);
  } catch (e) {
    if (job.state !== "running") return;
    job.state = "error"; job.error = `Could not start planning: ${e.message}`;
    renderObjectivePage();
  }
}

function objectiveProgress(objective, items) {
  const linked = items.filter(i => i.objective_id === objective.id);
  const done = linked.filter(i => ["merged", "done", "no_changes"].includes(i.status)).length;
  const criteria = objective.criteria || [];
  const met = criteria.filter(c => c.met).length;
  return {done, total: linked.length, criteria_met: met, criteria_total: criteria.length,
    ratio: linked.length + criteria.length ? (done + met) / (linked.length + criteria.length) : 0};
}

function detailTarget() {
  const root = $("detail");
  if (!selectedObjective) { root.classList.remove("objective-layout"); return root; }
  if (!$("objectiveMain")) {
    root.replaceChildren(); root.classList.add("objective-layout");
    const main = el("section", "objective-main"); main.id = "objectiveMain";
    const pane = el("section", "objective-detail"); pane.id = "objectiveDetail";
    const grip = el("div", "objective-resize"); grip.tabIndex = 0;
    grip.setAttribute("role", "separator"); grip.setAttribute("aria-label", "Resize task detail");
    grip.setAttribute("aria-orientation", "vertical");
    const resize = width => {
      const max = root.getBoundingClientRect().width / 2;
      root.style.setProperty("--objective-detail-width", Math.min(max, Math.max(380, width)) + "px");
    };
    grip.onpointerdown = e => {
      if (e.button !== 0) return;
      e.preventDefault(); grip.setPointerCapture(e.pointerId);
      grip.onpointermove = ev => resize(root.getBoundingClientRect().right - ev.clientX);
      grip.onpointerup = grip.onpointercancel = () => { grip.onpointermove = null; };
    };
    grip.onkeydown = e => {
      if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
      e.preventDefault(); resize(pane.getBoundingClientRect().width + (e.key === "ArrowLeft" ? 20 : -20));
    };
    root.append(main, grip, pane);
  }
  $("objectiveDetail").hidden = !selected && !selectedWork;
  root.classList.remove("has-task-detail");
  if (selected || selectedWork) root.classList.add("has-task-detail");
  return $("objectiveDetail");
}

async function openObjective(id) {
  const seq = ++objectiveLoad;
  selectedObjective = id; selected = selectedWork = detail = null; tab = null;
  $("detail").replaceChildren(); detailTarget();
  try {
    await loadObjectiveData();
    const allWork = await api("/api/work?all=1");
    if (seq !== objectiveLoad || selectedObjective !== id) return;
    historyWork = allWork;
    renderObjectivePage();
  } catch (e) { toast(e.message); }
}

function objectiveItems(objective) {
  const tasksById = new Map(tasks.map(t => [t.id, t]));
  const liveById = new Map(workItems.map(w => [w.id, w]));
  const worksById = new Map([...historyWork, ...workItems.filter(w => w.kind !== "task")].map(w => [w.id, w]));
  return [...objective.tasks.map(t => ({...liveById.get("task:" + t.id), ...t, ...tasksById.get(t.id), status:t.status, criterion_index:t.criterion_index, kind:"task", objective_id:objective.id})),
    ...objective.work.map(w => ({...w, ...worksById.get(w.id), status:w.status, kind:"work", objective_id:objective.id}))];
}

function objectiveColumn(item) {
  if (["train_queued", "train_testing"].includes(item.status)) return "In review";
  if (["rejected", "discarded", "cancelled", "abandoned", "archived", "superseded", "reassigned"].includes(item.status)) return "Discarded";
  if (["merged", "done", "no_changes"].includes(item.status)) return "Done";
  if (item.status === "backlog") return "Backlog";
  if (item.status === "ready") return "Ready";
  if (["awaiting_approval", "merge_failed", "submitted"].includes(item.status) || /review|ready to merge|awaiting approval/.test(item.activity?.state || "")) return "In review";
  return "In progress";
}

const BOARD_FILTERS = ["running", "needs_you", "queued", "all"];
function readBoardFilter() {
  try {
    const v = localStorage.getItem("nexo.boardFilter");
    return BOARD_FILTERS.includes(v) ? v : "all";
  } catch (e) { return "all"; }
}
function saveBoardFilter(value) {
  boardFilter = BOARD_FILTERS.includes(value) ? value : "all";
  try { localStorage.setItem("nexo.boardFilter", boardFilter); } catch (e) {}
}
let boardFilter = readBoardFilter();

function renderObjectivePage() {
  if (!selectedObjective || objectiveDrag || document.activeElement?.closest("#objectiveMain input, #objectiveMain textarea, #objectiveMain select")) return;
  const objective = objectiveData.find(o => o.id === selectedObjective);
  if (!objective) return;
  detailTarget();
  const root = $("objectiveMain"), scroll = root.scrollTop; root.replaceChildren();
  colorObjective(root, objective);
  const project = projectData.find(p => p.id === objective.project_id), items = objectiveItems(objective);
  const button = (parent, text, action) => {
    const b = el("button", "btn sm", text); b.type = "button";
    b.onclick = async () => { b.disabled = true; try { await action(); } catch (e) { toast(e.message); } finally { b.disabled = false; } };
    parent.append(b); return b;
  };
  root.append(el("p", "muted", project?.name || "Project"), el("h2", null, objective.title), el("p", "muted", objective.why));
  const p = objectiveProgress(objective, items), progress = el("progress"); progress.max = 1; progress.value = p.ratio;
  progress.setAttribute("aria-label", "Objective progress");
  root.append(progress, el("p", "muted", `${p.done}/${p.total} tasks done · ${p.criteria_met}/${p.criteria_total} criteria met · Target: ${objective.target_date || "not set"}`));
  if (project) root.append(projectQueue(project, renderObjectivePage));
  const actions = el("div", "library-actions");
  button(actions, "Approve all ready", async () => {
    const result = await post(`/api/objectives/${objective.id}/approve_ready`, {});
    toast(`${result.queued.length} tasks added to merge train`); await refresh();
  });
  const unplanned = objective.criteria.map((c, i) => i).filter(i => !objective.criteria[i].met && !items.some(t => t.kind === "task" && t.criterion_index === i && objectiveColumn(t) !== "Discarded"));
  const plan = indices => startObjectivePlan(objective, indices);
  const planning = objectivePlans.get(objective.id), planningBusy = planning?.state === "running";
  button(actions, "Plan remaining criteria", () => plan(unplanned)).disabled = planningBusy || !unplanned.length;
  button(actions, "+ Task", async () => {
    await openComposer(); $("cRepo").value = project.repos[0];
    if (!$("cRepo").value) { $("cRepo").value = "__custom"; $("cRepoCustom").hidden = false; $("cRepoCustom").value = project.repos[0]; }
    await loadBranches(); prefillProject(); $("cObjective").value = objective.id;
  });
  button(actions, "Run next", async () => {
    const result = await post(`/api/objectives/${objective.id}/run_next`, {});
    toast(result.started.length ? "Next ready task started" : "No task started: mark a task Ready, resolve blockers, and wait for its repository to be idle."); await refresh();
  });
  button(actions, "Edit objective", () => { selectedObjective = null; $("detail").classList.remove("objective-layout"); return editObjective(project, objective); });
  root.append(actions);
  if (planning) {
    const row = el("div", "objective-planning"); row.setAttribute("role", "status");
    if (planningBusy) {
      const seconds = Math.floor(planning.elapsed || 0);
      row.append(el("span", null, `Planning ${planning.count} criteria with ${planning.planner}... ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`));
      button(row, "Cancel", () => cancelObjectivePlan(objective.id));
    } else if (planning.state === "discarded") row.append(el("span", "muted", "Planning results discarded."));
    if (planning.error) row.append(el("p", "err", planning.error));
    for (const message of planning.messages || []) row.append(el("p", "muted", message));
    root.append(row);
  }
  const matchBoardItem = (item, key) => {
    if (key === "all") return true;
    if (key === "running") return item.kind === "work" ? isRunningWork(item) : isRunningTask(item);
    if (key === "needs_you") return item.kind === "work" ? workNeedsYouItem(item) : taskNeedsYou(item);
    if (key === "queued") return item.kind !== "work" && !isRunningTask(item) && item.status === "ready";
    return true;
  };
  const filterBar = el("div", "board-filters");
  filterBar.setAttribute("role", "group");
  filterBar.setAttribute("aria-label", "Filter board items");
  for (const [key, title] of [["running", "Running"], ["needs_you", "Needs you"], ["queued", "Queued"], ["all", "All"]]) {
    const count = items.filter(it => matchBoardItem(it, key)).length;
    const btn = el("button", "board-filter" + (boardFilter === key ? " on" : ""));
    btn.type = "button";
    btn.dataset.filter = key;
    btn.setAttribute("aria-pressed", String(boardFilter === key));
    btn.append(title, " ", el("span", "board-filter-count", String(count)));
    btn.onclick = () => { saveBoardFilter(key); renderObjectivePage(); };
    filterBar.append(btn);
  }
  root.append(filterBar);
  const filteredItems = items.filter(it => matchBoardItem(it, boardFilter));
  const board = el("div", "objective-board");
  const pendingColumns = el("div", "objective-pending"); board.append(pendingColumns);
  for (const name of ["Backlog", "Ready", "In progress", "In review", "Done", "Discarded"]) {
    const group = el(name === "Discarded" ? "details" : "section", "objective-column"); group.dataset.column = name;
    const columnItems = filteredItems.filter(t => objectiveColumn(t) === name).sort((a,b) => (a.priority ?? Infinity) - (b.priority ?? Infinity) || a.id.localeCompare(b.id));
    group.append(el(name === "Discarded" ? "summary" : "h4", null, `${name} · ${columnItems.length}`));
    for (const item of columnItems) {
      const card = el("div", "objective-card"); card.dataset.id = item.id; card.tabIndex = 0;
      card.dataset.state = item.activity?.state || item.status;
      card.setAttribute("role", "button");
      card.append(el("b", "objective-card-title", item.title || item.intent || firstLine(item.task || "")));
      const meta = el("div", "meta"); if (item.agent) meta.append(logo(item.agent, "sm")); if (item.reviewer) meta.append(logo(item.reviewer, "sm"));
      meta.append(el("span", "pill " + (item.kind === "task" ? statusClass(item) : WORK_STATE_CLASS(item.activity?.state || item.status)), label(item.status)));
      if (item.estimate) meta.append(el("span", null, item.estimate));
      const seconds = item.worker_seconds || (item.running || item.status === "active" ? Math.max(0, (Date.now() - Date.parse(item.created_at)) / 1000) : 0);
      const files = item.files?.length ?? item.activity?.numstat?.length;
      meta.append(el("span", "muted", `${Math.floor(seconds / 60)} min · ${files ?? "—"} files`)); card.append(meta);
      if (item.readiness) card.append(el("span", "pill " + (item.readiness.ready ? "s-ok" : "s-wait"), item.readiness.ready ? "Ready to merge" : item.readiness.summary || "Needs checks"));
      else card.append(el("span", "pill " + (item.status === "ready" && !item.blocked_by?.length ? "s-ok" : "s-idle"), item.blocked_by?.length ? "Blocked" : item.status === "ready" ? "Ready to run" : item.status === "backlog" ? "Not marked Ready" : "Readiness pending"));
      for (const title of item.blocked_by || []) card.append(el("p", "muted", `🔒 blocked by ${title}`));
      if (item.kind === "task") appendQueuePlan(card, item);
      card.onclick = () => {
        if (objectiveDrag) return;
        if (item.kind === "task") { selected = item.id; selectedWork = null; tab = null; openLog = null; loadDetail(); }
        else { selected = null; selectedWork = item.id; renderWorkPanel(item); }
      };
      card.onkeydown = e => { if (e.key === "Enter") card.onclick(); };
      if (item.kind === "task" && pendingTask(item)) {
        card.onpointerdown = e => startObjectiveDrag(e, card, board, item);
        if (typeof startSplitButton === "function") card.append(startSplitButton(item));
        const ready = el("button", "btn sm", name === "Ready" ? "Move to Backlog" : "Mark Ready");
        ready.onclick = async e => { e.stopPropagation(); try { await post(`/api/tasks/${item.id}/${name === "Ready" ? "unready" : "ready"}`, {}); await refresh(); } catch (err) { toast(err.message); } };
        card.append(ready);
      }
      group.append(card);
    }
    if (["Backlog", "Ready"].includes(name)) pendingColumns.append(group);
    else board.append(group);
  }
  root.append(board, el("h3", null, "Success criteria"));
  objective.criteria.forEach((criterion, index) => {
    const row = el("div", "objective-criterion"); row.append(el("b", null, `${criterion.met ? "✓" : "○"} ${criterion.text}`));
    for (const task of items.filter(t => t.kind === "task" && t.criterion_index === index)) {
      button(row, `${task.title || firstLine(task.task)} · ${label(task.status)}`, () => { selected = task.id; selectedWork = null; tab = null; return loadDetail(); });
    }
    if (unplanned.includes(index)) button(row, "Plan", () => plan([index])).disabled = planningBusy; root.append(row);
  });
  for (const draft of objectiveDrafts.get(objective.id) || []) {
    const form = el("form", "objective-draft"); form.append(el("h4", null, `Draft · criterion ${draft.criterion_index + 1}`));
    const field = (label, tag, key) => { const wrapper = el("label", null, label), input = el(tag); input.value = draft[key]; input.required = true; input.oninput = () => draft[key] = input.value; wrapper.append(input); form.append(wrapper); return input; };
    field("Title", "input", "title"); field("Spec / context manifest", "textarea", "task");
    const size = field("Size", "select", "estimate"); size.append(new Option("S", "S"), new Option("M", "M")); size.value = draft.estimate;
    field("Acceptance", "textarea", "acceptance");
    const error = el("p", "err"); form.append(error);
    const accept = el("button", "btn primary", "Accept to backlog"); accept.type = "submit"; form.append(accept);
    button(form, "Dismiss", () => { objectiveDrafts.set(objective.id, objectiveDrafts.get(objective.id).filter(d => d !== draft)); renderObjectivePage(); });
    form.onsubmit = async e => {
      e.preventDefault(); if (draft.task.includes("TODO:")) { error.textContent = "Replace the TODO context manifest with the exact files this task needs."; return; }
      accept.disabled = true;
      try { await post("/api/tasks", {...draft, acceptance:draft.acceptance.split("\n").map(s => s.trim()).filter(Boolean), repo:project.repos[0], objective_id:objective.id, backlog:true});
        objectiveDrafts.set(objective.id, objectiveDrafts.get(objective.id).filter(d => d !== draft)); await refresh();
      } catch (err) { error.textContent = err.message; accept.disabled = false; }
    };
    root.append(form);
  }
  root.scrollTop = scroll;
}

function startObjectiveDrag(e, card, board, item) {
  if (e.button !== 0 || e.target.closest("button")) return;
  const rect = card.getBoundingClientRect(), x = e.clientX, y = e.clientY, pointer = e.pointerId;
  let clone = null;
  const move = ev => {
    if (ev.pointerId !== pointer) return;
    if (!clone && Math.hypot(ev.clientX-x, ev.clientY-y) < 5) return;
    if (!clone) { objectiveDrag = true; clone = card.cloneNode(true); clone.classList.add("agent-clone"); clone.style.width = rect.width + "px"; document.body.append(clone); card.classList.add("placeholder"); }
    ev.preventDefault(); clone.style.transform = `translate(${ev.clientX-(x-rect.left)}px, ${ev.clientY-(y-rect.top)}px) rotate(3deg)`;
    const over = document.elementFromPoint(ev.clientX, ev.clientY)?.closest(".objective-column");
    if (!over || !board.contains(over) || !["Backlog", "Ready"].includes(over.dataset.column)) return;
    const next = [...over.querySelectorAll(".objective-card")].find(c => c !== card && ev.clientY < c.getBoundingClientRect().top + c.offsetHeight/2);
    over.insertBefore(card, next || null);
  };
  const finish = async (ev, cancel = false) => {
    if (ev.pointerId != null && ev.pointerId !== pointer) return;
    document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up); document.removeEventListener("pointercancel", abort); document.removeEventListener("keydown", key);
    if (!clone) return;
    clone.remove(); card.classList.remove("placeholder");
    try {
      if (!cancel) {
        const state = card.parentElement.dataset.column === "Ready" ? "ready" : "backlog";
        // Order first: a Ready task may be picked up by the queue immediately.
        await post(`/api/tasks/${item.id}/priority`, card.nextElementSibling ? {before:card.nextElementSibling.dataset.id} : {position:"last"});
        if (state !== item.status) await post(`/api/tasks/${item.id}/${state === "ready" ? "ready" : "unready"}`, {});
      }
    } catch (err) { toast(err.message); }
    finally { setTimeout(() => { objectiveDrag = false; refresh().then(renderObjectivePage); }, 0); }
  };
  const up = ev => finish(ev), abort = ev => finish(ev, true), key = ev => { if (ev.key === "Escape") finish(ev, true); };
  document.addEventListener("pointermove", move, {passive:false}); document.addEventListener("pointerup", up); document.addEventListener("pointercancel", abort); document.addEventListener("keydown", key);
}

const repoName = (r) => String(r || "").split(/[\\/]/).filter(Boolean).pop() || "No repository";
const taskClosed = (t) => CLOSED_TASK.has(t.status) && !t.running;

async function loadHistory() {
  try { historyWork = (await api("/api/work?all=1")).filter(w => w.status !== "active" && w.status !== "submitted" && w.status !== "paused"); }
  catch (e) { historyWork = []; }
}

function workRow(item) {
  const st = item.activity.state;
  const row = el("button", "work-row" + (selectedWork === item.id ? " sel" : ""));
  row.dataset.state = st;
  const text = el("span", "work-text");
  text.append(el("span", "work-intent", item.intent));
  const meta = el("span", "work-meta");
  const act = item.activity;
  const bits = [`${act.commits.length} commit${act.commits.length === 1 ? "" : "s"}`,
                `${item.files.length} file${item.files.length === 1 ? "" : "s"}`];
  if (act.uncommitted) bits.push(`${act.uncommitted} uncommitted`);
  if (act.last_change) bits.push(ago(act.last_change));
  meta.append(bits.join(" · "));
  if (item.conflicts.length) meta.append(" ", el("span", "work-warn", "⚠ overlap"));
  if (act.reason) text.append(el("span", "work-meta", act.reason));
  text.append(meta);
  row.append(logo(item.agent, "sm"), text, el("span", "pill " + WORK_STATE_CLASS(st), st));
  if (item.readiness) {
    const r = item.readiness;
    const pill = el("span", "pill " + (r.ready ? "s-ok" : "s-bad"), r.already_merged ? "merged ✓" : r.ready ? "ready ✓" : "blocked");
    pill.title = r.summary; row.append(pill);
  }
  row.title = `${NAMES[item.agent] || item.agent} · ${item.branch}`;
  row.onclick = () => openWorkItem(item.id);
  const card = el("div"); card.append(row, workerControls(item));
  return card;
}

function taskRow(t) {
  const b = el("button", "task" + (t.id === selected ? " sel" : ""));
  b.dataset.state = t.status;
  b.append(el("span", "t", t.title || firstLine(t.task)));
  const m = el("span", "m");
  m.append(el("span", "pill " + statusClass(t), label(t.status)), agentPair(t));
  if (t.group_id) m.append(el("span", "chip", "compare"));
  if (t.check_status) m.append(el("span", "pill " + (t.check_status === "passed" ? "s-ok" : "s-bad"), "checks " + t.check_status));
  m.append(el("span", null, ago(t.updated_at)));
  b.append(m);
  if (typeof appendTaskPulse === "function") appendTaskPulse(b, t);
  if (t.attention) b.append(el("span", "attention-reason", t.attention.text));
  appendQueuePlan(b, t);
  b.onclick = () => select(t.id);
  return b;
}

function appendQueuePlan(row, task) {
  if (task.files_unknown) row.append(el("div", "muted", "files unknown"));
  if (task.queue_waiting) row.append(el("div", "muted", task.queue_waiting));
  if (task.rebase_state === "needs conflict resolution") row.append(el("div", "muted", "needs conflict resolution"));
  for (const hit of task.may_conflict || []) {
    row.append(el("div", "muted", `may conflict with ${hit.title} on ${hit.files.join(", ")}`));
  }
}

const pendingTask = t => ["backlog", "ready"].includes(t.status);
const priorityOrder = (a, b) => (a.priority ?? Infinity) - (b.priority ?? Infinity)
  || (a.created_at || "").localeCompare(b.created_at || "") || String(a.id).localeCompare(String(b.id));

// These helpers accept API records and never read UI state.
function backlogArray(value) {
  if (Array.isArray(value)) return value;
  try { const parsed = JSON.parse(value || "[]"); return Array.isArray(parsed) ? parsed : []; } catch { return []; }
}

function queuePosition(task, taskList) {
  const repo = value => String(value || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  const sameProject = t => task.project_id && t.project_id ? t.project_id === task.project_id : repo(t.repo) === repo(task.repo);
  const ready = taskList.filter(t => t.status === "ready" && sameProject(t)).sort(priorityOrder);
  const index = ready.findIndex(t => t.id === task.id);
  return index < 0 ? null : index + 1;
}

function rowAction(task, taskList) {
  if (task.status === "awaiting_approval") return {kind:"review", label:"Review", action:"open"};
  if (task.running || /^(queued|preparing|working|committing|checking|reviewing|auto-resolving|merging)/.test(task.status || "")) {
    const text = task.status === "checking" ? "Checking" : task.status === "reviewing" ? "Reviewing" : "Working";
    return {kind:"running", label:text, action:null};
  }
  if (task.status === "ready") {
    const deps = backlogArray(task.depends_on).filter(id => taskList.find(t => t.id === id)?.status !== "merged");
    const blocked = task.blocked_by?.length ? task.blocked_by : deps.map(id => {
      const dep = taskList.find(t => t.id === id); return dep?.title || dep?.task?.split("\n")[0] || id;
    });
    return blocked.length ? {kind:"blocked", label:`Waiting for ${blocked.join(", ")}`, action:"unready"}
      : {kind:"queued", label:`Queued · #${queuePosition(task, taskList) ?? "?"}`, action:"unready"};
  }
  if (task.status === "backlog") return {kind:"start", label:"Start", action:"ready"};
  return {kind:"open", label:String(task.status || "Open").replace(/_/g, " "), action:"open"};
}

function estimateFor(task, history) {
  const median = values => {
    const sorted = values.filter(n => typeof n === "number" && Number.isFinite(n) && n >= 0).sort((a,b) => a-b);
    const i = Math.floor(sorted.length / 2);
    return sorted.length ? sorted.length % 2 ? sorted[i] : (sorted[i-1] + sorted[i]) / 2 : null;
  };
  const samples = history.filter(t => t.status === "merged" && t.agent === task.agent && t.estimate === task.estimate)
    .map(t => ({worker:t.worker_seconds,
      total:t.total_seconds ?? (Date.parse(t.finished_at || t.updated_at) - Date.parse(t.created_at)) / 1000,
      quota:t.quota_delta ?? t.cost?.quota_delta ?? t.quota_percent}))
    .filter(t => typeof t.worker === "number" && Number.isFinite(t.worker) && t.worker >= 0 && Number.isFinite(t.total) && t.total > 0);
  if (!task.estimate || samples.length < 3) return {text:"~?", samples:samples.length, workerSeconds:null, totalSeconds:null, quotaPercent:null};
  const workerSeconds = median(samples.map(t => t.worker)), totalSeconds = median(samples.map(t => t.total));
  const quotaPercent = median(samples.map(t => t.quota));
  const agent = {codex:"Codex", claude:"Claude", kimi:"Kimi", antigravity:"Antigravity"}[task.agent] || task.agent || "agent";
  return {text:`~${Math.max(1, Math.round(totalSeconds / 60))} min` + (quotaPercent == null ? "" : ` · ~${Math.round(quotaPercent)}% ${agent}`),
    samples:samples.length, workerSeconds, totalSeconds, quotaPercent};
}

function backlogTooltip(task, taskList, estimate) {
  const files = backlogArray(task.manifest_files || task.context_manifest?.files || task.context_manifest || task.files);
  const manifest = /CONTEXT MANIFEST[^\n:]*:\s*([\s\S]*?)(?:\n(?:DO|RULES|ACCEPTANCE|TESTS)\b|$)/i.exec(task.task || "")?.[1] || task.task || "";
  const paths = manifest.match(/(?:[\w.-]+[\/])*[\w*-]+\.[\w*]+/g) || [];
  const count = files.length || new Set(paths).size;
  const deps = backlogArray(task.depends_on).map(id => taskList.find(t => t.id === id)?.title || id);
  return `Size ${task.estimate || "?"} · Manifest: ${count} files · Dependencies: ${deps.join(", ") || "none"}`
    + (estimate.totalSeconds == null ? " · Fewer than 3 timing samples" : ` · ${estimate.samples} merged samples · Median worker ${Math.round(estimate.workerSeconds / 60)} min / total ${Math.round(estimate.totalSeconds / 60)} min`)
    + (task.queue_waiting ? ` · ${task.queue_waiting}` : "");
}

function backlogRow(t, pending) {
  pending = pending.filter(item => (item.objective_id || null) === (t.objective_id || null));
  const row = el("div", "backlog-row" + (t.id === selected ? " sel" : ""));
  row.dataset.id = t.id; row.tabIndex = 0;
  row.setAttribute("aria-label", t.title || firstLine(t.task));
  const scope = tasks.map(item => ({...item, project_id:projectData.find(p => p.repos.some(r => sameRepo(r, item.repo)))?.id}));
  const task = {...scope.find(item => item.id === t.id), ...t};
  const estimate = estimateFor(task, tasks), action = rowAction(task, scope);
  row.title = backlogTooltip(task, tasks, estimate);
  const act = async (name, body = {}) => {
    try {
      await post(`/api/tasks/${t.id}/${name}`, body); await loadObjectiveData(); await refresh();
      const replacement = $("workBoard").querySelector?.(`[data-id="${t.id}"]`); replacement?.focus();
    } catch (e) { toast(e.message); renderLevels(); }
  };
  const grip = el("span", "backlog-grip");
  grip.setAttribute("aria-hidden", "true");
  for (let i = 0; i < 6; i++) grip.append(el("i"));
  const title = el("button", "backlog-title", t.title || firstLine(t.task));
  title.onclick = () => { if (!suppressAgentClick) select(t.id); };
  row.append(grip, logo(t.agent, "sm"), title, el("span", "backlog-estimate", estimate.text));
  const controls = el("span", "backlog-actions");
  const focusAfterStart = () => {
    const replacement = $("workBoard").querySelector?.(`[data-id="${t.id}"]`); replacement?.focus();
  };
  if (action.kind === "start" && typeof startSplitButton === "function") {
    controls.append(startSplitButton(task, { onStarted: focusAfterStart }));
  } else if (["start", "review", "open"].includes(action.kind)) {
    const button = el("button", "btn sm" + (action.kind === "review" ? " primary" : ""), (action.kind === "start" ? "▶ " : "") + action.label);
    button.onclick = () => action.action === "open" ? select(t.id) : act(action.action);
    if (action.kind === "start") button.title = "Queue this task; it starts when a slot is free";
    controls.append(button);
  } else {
    const state = el("span", "backlog-state " + action.kind, (action.kind === "blocked" ? "🔒 " : action.kind === "running" ? "● " : "") + action.label);
    state.title = action.label;
    if (action.kind === "running" && action.label === "Working") {
      const seconds = t.current_round_seconds ?? (Number.isFinite(Date.parse(t.updated_at))
        ? Math.max(0, (Date.now() - Date.parse(t.updated_at)) / 1000) : t.worker_seconds || 0);
      const timer = el("span", "backlog-elapsed", formatElapsed(seconds));
      timer.dataset.since = String(Date.now() - seconds * 1000);
      state.append(" ", timer);
    }
    controls.append(state);
    if (["queued", "blocked"].includes(action.kind) && typeof startSplitButton === "function") {
      controls.append(startSplitButton(task, { onStarted: focusAfterStart }));
    }
    if (action.action === "unready") {
      const remove = el("button", "btn sm backlog-unqueue", "×"); remove.setAttribute("aria-label", "Unqueue task");
      remove.onclick = () => act("unready"); controls.append(remove);
    }
  }
  row.append(controls);
  if (pendingTask(t)) {
    row.setAttribute("aria-keyshortcuts", "Alt+ArrowUp Alt+ArrowDown");
    row.onpointerdown = e => {
      if (!e.target.closest(".backlog-grip, .backlog-title") && e.target !== row) return;
      if (e.target.closest(".backlog-grip")) e.preventDefault();
      startAgentPointer(e, row, row.parentElement, t.id, {selector:".backlog-row[data-reorder]", onDrop:() => {
        const ordered = [...row.parentElement.querySelectorAll(".backlog-row[data-reorder]")];
        const next = ordered[ordered.indexOf(row) + 1];
        act("priority", next ? {before:next.dataset.id} : {position:"last"});
      }, onCancel:() => renderLevels()});
    };
    row.dataset.reorder = "true";
    row.onkeydown = e => {
      if (!e.altKey || !["ArrowUp", "ArrowDown"].includes(e.key)) return;
      e.preventDefault();
      const index = pending.findIndex(item => item.id === t.id), offset = e.key === "ArrowUp" ? -1 : 1;
      if (index + offset < 0 || index + offset >= pending.length) return;
      const before = offset < 0 ? pending[index-1] : pending[index+2];
      act("priority", before ? {before:before.id} : {position:"last"});
    };
  }
  return row;
}

function historyRow(w) {
  const row = el("button", "work-row" + (selectedWork === w.id ? " sel" : ""));
  row.dataset.state = w.status;
  const text = el("span", "work-text");
  text.append(el("span", "work-intent", w.intent), el("span", "work-meta", `agent work · ${w.status} ${ago(w.updated_at)}`));
  row.append(logo(w.agent, "sm"), text, el("span", "pill " + (w.status === "merged" ? "s-ok" : "s-idle"), w.status));
  row.onclick = () => { selectedWork = w.id; selected = null; detail = null; renderLevels(); renderHistoryPanel(w); };
  return row;
}

function renderHistoryPanel(w) {
  const box = $("detail"); box.replaceChildren();
  const head = el("div", "d-head");
  head.append(logo(w.agent, "md"), el("h2", null, w.intent), el("span", "id", w.id),
              el("span", "pill " + (w.status === "merged" ? "s-ok" : "s-idle"), w.status));
  box.append(head);
  const meta = el("div", "meta");
  meta.append(el("b", null, NAMES[w.agent] || w.agent), el("span", "mono", `${w.base} ← ${w.branch}`));
  box.append(meta);
  const chips = el("div", "chips");
  chips.append(el("span", "chip", `started ${ago(w.created_at)}`), el("span", "chip", `${w.status} ${ago(w.updated_at)}`));
  box.append(chips);
  if (w.note) { box.append(el("h5", "sec", "Handoff")); box.append(el("div", "tasktext", w.note)); }
  const acts = el("div", "library-actions");
  const open = el("button", "btn", "Open the repository");
  open.onclick = () => openWorkspaceTarget({ repo: w.repo });
  acts.append(open);
  box.append(acts);
  box.append(el("p", "muted", w.status === "merged"
    ? "This work is in the repository's history; its worktree was removed."
    : "This work was closed without merging."));
}

function sortedObjectives(project) {
  return objectiveData.filter(o => project && o.project_id === project.id)
    .sort((a, b) => a.title.localeCompare(b.title, undefined, {numeric:true, sensitivity:"base"}));
}

function projectQueue(project, rerender) {
  const row = el("div", "project-queue muted");
  const enabled = project.queue_enabled !== false;
  const control = el("label", "project-queue");
  const toggle = el("input"); toggle.type = "checkbox"; toggle.checked = project.queue_enabled !== false;
  toggle.setAttribute("role", "switch"); toggle.setAttribute("aria-label", "Enable project queue");
  toggle.onchange = async () => {
    toggle.disabled = true;
    try { await post(`/api/projects/${project.id}/queue`, {queue_enabled:toggle.checked}); await loadObjectiveData(); rerender(); }
    catch (e) { toggle.checked = project.queue_enabled !== false; toast(e.message); }
    finally { toggle.disabled = false; }
  };
  const state = el("span", `pill ${enabled ? "s-ok" : "s-idle"}`, `Queue ${enabled ? "ON" : "OFF"}`);
  control.append(toggle, state); row.append(control);
  const parallelLabel = el("label", "project-queue", "Workers ");
  const parallel = el("select"); parallel.setAttribute("aria-label", "Maximum parallel tasks");
  for (const n of [1, 2, 3, 4]) { const option = el("option", null, String(n)); option.value = String(n); parallel.append(option); }
  parallel.value = String(project.max_parallel || 2);
  parallel.onchange = async () => {
    parallel.disabled = true;
    try { await post(`/api/projects/${project.id}/queue`, {max_parallel:Number(parallel.value)}); await loadObjectiveData(); rerender(); }
    catch (e) { parallel.value = String(project.max_parallel || 2); toast(e.message); }
    finally { parallel.disabled = false; }
  };
  parallelLabel.append(parallel); row.append(parallelLabel);
  const next = project.queue_next;
  const overlap = next?.may_conflict?.[0];
  const waiting = next?.queue_waiting || (overlap
    ? `waiting: shares ${overlap.files.map(f => f.split("/").pop()).join(", ")} with ${overlap.title}` : "");
  row.append(el("span", null, `Running ${project.queue_running || 0}/${project.max_parallel || 2} · next: ${next?.title || "none"}${waiting ? ` (${waiting})` : ""}`));
  if (!enabled && project.queue_ready_count > 0) {
    const hint = el("span", "queue-waiting", `Queue is off: ${project.queue_ready_count} ready tasks waiting · `);
    const turnOn = el("button", "btn sm", "Turn on");
    turnOn.onclick = async () => { turnOn.disabled = true; toggle.checked = true; await toggle.onchange(); turnOn.disabled = false; };
    hint.append(turnOn); row.append(hint);
  }
  return row;
}

const URGENCY_RUNNING_RE = /^(queued|preparing|working|committing|checking|reviewing|auto-resolving|merging|approve…|reject…|revise…)/;
const URGENCY_CLOSED = new Set(["merged", "rejected", "cancelled", "discarded"]);
const URGENCY_NEEDS_YOU = new Set(["awaiting_approval", "failed", "error", "merge_failed", "no_changes", "interrupted"]);
const WORK_RUNNING_STATES = new Set(["editing", "starting", "working", "checking", "reviewing"]);
const WORK_NEEDS_YOU_STATES = new Set(["submitted", "ready to merge", "in review", "stalled", "orphaned", "missing"]);

function isRunningTask(t) {
  if (!t || URGENCY_CLOSED.has(t.status)) return false;
  return Boolean(t.running) || URGENCY_RUNNING_RE.test(t.status || "");
}

function taskNeedsYou(t) {
  if (!t || URGENCY_CLOSED.has(t.status) || isRunningTask(t)) return false;
  return URGENCY_NEEDS_YOU.has(t.status)
    || Boolean(t.merge_conflicts && t.merge_conflicts.length)
    || t.rebase_state === "needs conflict resolution";
}

function isRunningWork(w) {
  if (!w) return false;
  const st = w.activity?.state || "";
  if (st) return WORK_RUNNING_STATES.has(st);
  return w.status === "active";
}

function workNeedsYouItem(w) {
  if (!w || isRunningWork(w)) return false;
  if (["merged", "done", "abandoned", "archived", "superseded", "reassigned"].includes(w.status)) return false;
  const st = w.activity?.state || w.status || "";
  return w.status === "submitted" || WORK_NEEDS_YOU_STATES.has(st) || Boolean(w.conflicts && w.conflicts.length);
}

function formatElapsed(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const s = Math.floor(seconds);
  if (s >= 3600) {
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return `${h}h ${String(m).padStart(2, "0")}m`;
  }
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function urgencyGroups(taskList) {
  const running = [], needsYou = [], queued = [], rest = [];
  for (const t of taskList || []) {
    if (!t || (t.group_id || "").startsWith("bench-") || URGENCY_CLOSED.has(t.status)) continue;
    if (isRunningTask(t)) running.push(t);
    else if (taskNeedsYou(t)) needsYou.push(t);
    else if (t.status === "ready") queued.push(t);
    else rest.push(t);
  }
  const byUpdated = (a, b) => (b.updated_at || b.created_at || "").localeCompare(a.updated_at || a.created_at || "");
  running.sort(byUpdated);
  needsYou.sort(byUpdated);
  queued.sort((a, b) => (a.priority ?? Infinity) - (b.priority ?? Infinity)
    || (a.created_at || "").localeCompare(b.created_at || "")
    || String(a.id || "").localeCompare(String(b.id || "")));
  return { running, needsYou, queued, rest };
}

function runningSummary(taskList, workList, options = {}) {
  const now = Number.isFinite(options.now) ? options.now : Date.now();
  const groups = urgencyGroups(taskList || []);
  const externalWork = (workList || []).filter(w => w && w.kind !== "task");
  const workRunning = externalWork.filter(isRunningWork);
  const workNeedsYou = externalWork.filter(workNeedsYouItem);
  const shortTitle = (t) => t.title || String(t.task || "").trim().split(/\r?\n/)[0] || t.id || "";
  const taskStep = (t) => {
    if (typeof stepState === "function") return stepState(t).current;
    const map = { working: "Work", preparing: "Work", queued: "Work", committing: "Commit", checking: "Checks",
      reviewing: "Review", awaiting_approval: "Approval", merging: "Merged" };
    return map[t.status] || t.status || "Work";
  };
  const elapsedFor = (item) => {
    if (Number.isFinite(item.current_round_seconds)) return Math.max(0, item.current_round_seconds);
    const ts = Date.parse(item.updated_at || item.created_at || "");
    return Number.isFinite(ts) ? Math.max(0, (now - ts) / 1000) : 0;
  };
  const runningItems = [
    ...groups.running.map(t => ({
      kind: "task", id: t.id, agent: t.agent, title: shortTitle(t),
      step: taskStep(t), elapsedSeconds: elapsedFor(t),
      since: Number.isFinite(t.current_round_seconds) ? now - t.current_round_seconds * 1000 : Date.parse(t.updated_at || t.created_at || "") || now,
      item: t,
    })),
    ...workRunning.map(w => ({
      kind: "work", id: w.id, agent: w.agent, title: w.intent || w.branch || w.id,
      step: w.activity?.state || w.status || "active", elapsedSeconds: elapsedFor(w),
      since: Date.parse(w.activity?.last_change || w.updated_at || w.created_at || "") || now,
      item: w,
    })),
  ];
  const needsYouItems = [
    ...groups.needsYou.map(t => ({ kind: "task", id: t.id, title: shortTitle(t), item: t })),
    ...workNeedsYou.map(w => ({ kind: "work", id: w.id, title: w.intent || w.branch || w.id, item: w })),
  ];
  let maxParallel = options.maxParallel;
  if (!Number.isFinite(maxParallel) || maxParallel <= 0) {
    const activeProjects = (options.projects || []).filter(p => p && !p.archived);
    const enabledProjects = activeProjects.filter(p => p.queue_enabled !== false);
    const pool = enabledProjects.length ? enabledProjects : activeProjects;
    maxParallel = pool.length ? pool.reduce((sum, p) => sum + (Number(p.max_parallel) || 2), 0) : 2;
  }
  const next = groups.queued[0] ? { id: groups.queued[0].id, title: shortTitle(groups.queued[0]) } : null;
  return {
    runningCount: runningItems.length,
    maxParallel,
    runningItems,
    needsYouCount: needsYouItems.length,
    needsYouItems,
    queuedCount: groups.queued.length,
    queued: groups.queued,
    nextQueued: next,
    visible: runningItems.length > 0 || needsYouItems.length > 0 || groups.queued.length > 0,
  };
}

function renderLevels() {
  if (typeof agentDrag !== "undefined" && agentDrag?.active) return;
  const box = $("workBoard"); if (!box) return;
  box.replaceChildren();
  const visibleTasks = tasks.filter(t => !(t.group_id || "").startsWith("bench-"));
  const archivedRepo = repo => projectData.some(p => p.archived && p.repos.some(r => sameRepo(r, repo)));
  const currentTasks = visibleTasks.filter(t => !taskClosed(t) && !archivedRepo(t.repo)), closedTasks = visibleTasks.filter(taskClosed);
  const currentWork = workItems.filter(w => w.kind !== "task" && !archivedRepo(w.repo));
  const urgency = listMode === "current" ? urgencyGroups(currentTasks) : { running: [], needsYou: [], queued: [], rest: [] };
  const runningWork = listMode === "current" ? currentWork.filter(isRunningWork) : [];
  const needsYouWork = listMode === "current" ? currentWork.filter(workNeedsYouItem) : [];
  const urgencyTaskIds = new Set([...urgency.running, ...urgency.needsYou].map(t => t.id));
  const urgencyWorkIds = new Set([...runningWork, ...needsYouWork].map(w => w.id));

  const bar = el("div", "level-bar");
  const tab = (mode, text, n) => {
    const b = el("button", "level-tab" + (listMode === mode ? " on" : ""), text);
    if (n !== null) b.append(el("span", "level-n", String(n)));
    b.onclick = async () => {
      listMode = mode; prefSet("nexo.listMode", mode);
      if (mode === "history") await loadHistory();
      renderLevels();
    };
    bar.append(b);
  };
  const preferences = el("button", "btn sm", "Recovery & idle settings");
  preferences.onclick = openRecoverySettings; bar.append(preferences);
  tab("current", "Current", currentWork.length + currentTasks.length);
  tab("history", "History", listMode === "history" ? historyWork.length + closedTasks.length : null);
  box.append(bar);

  if (typeof projectLoadError !== "undefined" && projectLoadError) {
    const error = el("div", "err"); error.setAttribute("role", "status");
    const retry = el("button", "btn sm", "Retry");
    retry.onclick = async () => {
      retry.disabled = true;
      try { await loadObjectiveData(); renderLevels(); }
      catch (e) { /* loadObjectiveData reports the error inline and in the console. */ }
      finally { retry.disabled = false; }
    };
    error.append(`Could not load projects: ${projectLoadError.message} · `, retry);
    box.append(error);
  }

  if (listMode === "history") {
    const archived = el("div", "level-project");
    archived.append(el("h3", "level-sub", "Archived projects"));
    const projects = projectData.filter(p => p.archived);
    if (!projects.length) archived.append(el("p", "muted", "No archived projects."));
    for (const project of projects) {
      const row = el("div", "project-actions");
      const settings = el("button", "btn sm", project.name); settings.onclick = () => editProject(project);
      const restore = el("button", "btn sm", "Restore project");
      restore.onclick = async () => {
        restore.disabled = true;
        try { await post(`/api/projects/${project.id}/restore`, {}); await loadObjectiveData(); renderLevels(); }
        catch (e) { toast(e.message); restore.disabled = false; }
      };
      row.append(settings, restore); archived.append(row);
      for (const objective of sortedObjectives(project)) {
        const link = el("button", "objective-row", objective.title); link.onclick = () => openObjective(objective.id);
        archived.append(link);
      }
    }
    box.append(archived);
  }

  if (listMode === "current" && workSummary && workSummary.total) {
    const sm = workSummary, chips = el("div", "work-summary");
    const chip = (n, text, cls) => { if (n) chips.append(el("span", "pill " + cls, `${n} ${text}`)); };
    chip(sm.working, "working", "s-run"); chip(sm.idle, "idle", "s-idle"); chip(sm.stalled, "stalled", "s-bad"); chip(sm.orphaned, "orphaned", "s-bad"); chip(sm.review, "in review", "s-wait"); chip(sm.ready, "ready", "s-ok"); chip(sm.overlaps, "⚠ overlap", "s-bad");
    if (chips.children.length) box.append(chips);
  }

  const runningTotal = urgency.running.length + runningWork.length;
  if (runningTotal) {
    const sec = el("div", "level-urgency level-running");
    sec.append(el("div", "level-urgency-head running", `Running · ${runningTotal}`));
    urgency.running.forEach(t => sec.append(backlogRow(t, [])));
    runningWork.forEach(w => sec.append(workRow(w)));
    box.append(sec);
  }

  const needsYouTotal = urgency.needsYou.length + needsYouWork.length;
  if (needsYouTotal) {
    const sec = el("div", "level-urgency level-needs-you level-attention");
    sec.append(el("div", "level-urgency-head warn level-attention-head", `Needs you · ${needsYouTotal}`));
    urgency.needsYou.forEach(t => sec.append(t.status === "awaiting_approval" ? backlogRow(t, []) : taskRow(t)));
    needsYouWork.forEach(w => sec.append(workRow(w)));
    box.append(sec);
  }

  const groups = new Map();
  const add = (repo, kind, obj) => {
    const project = projectData.find(p => p.repos.some(r => sameRepo(r, repo)));
    if (listMode === "current" && project?.archived) return;
    const k = project ? project.id : repo;
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push({ kind, obj, when: obj.updated_at || obj.created_at || "" });
  };
  if (listMode === "history") {
    historyWork.forEach(w => add(w.repo, "history", w)); closedTasks.forEach(t => add(t.repo, "task", t));
  } else {
    currentWork.filter(w => !urgencyWorkIds.has(w.id)).forEach(w => add(w.repo, "work", w));
    currentTasks.filter(t => !urgencyTaskIds.has(t.id)).forEach(t => add(t.repo, "task", t));
  }
  projectData.filter(p => !p.archived).forEach(p => { if (!groups.has(p.id)) groups.set(p.id, []); });
  if (!groups.size && !runningTotal && !needsYouTotal) {
    if (!(typeof projectLoadError !== "undefined" && projectLoadError))
      box.append(el("div", "empty", listMode === "history" ? "Nothing closed yet." : "Nothing in progress. Start a new task, or look in History."));
    if (typeof renderLiveStrip === "function") renderLiveStrip();
    return;
  }
  const latest = (rows) => rows.reduce((m, r) => (r.when > m ? r.when : m), "");
  for (const [name, rows] of [...groups].sort((a, b) => latest(b[1]).localeCompare(latest(a[1])))) {
    const project = projectData.find(p => p.id === name);
    rows.sort((a, b) => pendingTask(a.obj) && pendingTask(b.obj) ? priorityOrder(a.obj, b.obj) :
      Number(pendingTask(b.obj)) - Number(pendingTask(a.obj)) || b.when.localeCompare(a.when));
    const open = !collapsedProjects.has(name);
    const sec = el("div", "level-project");
    const head = el("button", "level-head");
    head.append(el("span", "level-caret", open ? "▾" : "▸"), el("span", "level-name", project ? project.name : repoName(name)),
                el("span", "level-kind", "project"), el("span", "level-n", String(rows.length)));
    head.onclick = () => {
      open ? collapsedProjects.add(name) : collapsedProjects.delete(name);
      prefSet("nexo.collapsedProjects", JSON.stringify([...collapsedProjects])); renderLevels();
    };
    sec.append(head);
    if (project && listMode === "current") sec.append(projectQueue(project, renderLevels));
    if (open) {
      const items = el("div", "level-items");
      const pending = rows.filter(r => r.kind === "task" && pendingTask(r.obj)).map(r => r.obj).sort(priorityOrder);
      if (project) {
        const actions = el("div", "project-actions");
        const settings = el("button", "btn sm", "Project settings"); settings.onclick = () => editProject(project);
        const add = el("button", "btn sm", "+ Objective"); add.onclick = () => editObjective(project);
        actions.append(settings, add); items.append(actions);
      }
      const appendRow = (r, host) => host.append(r.kind === "work" ? workRow(r.obj) : r.kind === "history" ? historyRow(r.obj) :
        listMode === "current" ? backlogRow(r.obj, pending) : taskRow(r.obj));
      for (const objective of sortedObjectives(project)) {
        const p = objective.progress;
        const button = el("button", "objective-row");
        colorObjective(button, objective);
        button.append(el("span", "objective-row-title", objective.title), el("span", "objective-row-count", `${p.done}/${p.total}`));
        button.title = `${objective.title} · criteria ${p.criteria_met}/${p.criteria_total} · ${objective.status}`;
        button.onclick = () => openObjective(objective.id); items.append(button);
        const progress = el("progress"); progress.max = 1; progress.value = p.ratio;
        progress.setAttribute("aria-label", `${objective.title} progress`); button.append(progress);
        const group = el("div", "objective-task-rows"); items.append(group);
        rows.filter(r => r.obj.objective_id === objective.id).forEach(r => appendRow(r, group));
      }
      items.append(el("div", "level-sub", "Unplanned"));
      const unplanned = el("div", "objective-task-rows"); items.append(unplanned);
      rows.filter(r => !r.obj.objective_id).forEach(r => appendRow(r, unplanned));
      sec.append(items);
    }
    box.append(sec);
  }
  if (typeof renderLiveStrip === "function") renderLiveStrip();
}

function openWorkItem(id) {
  selectedObjective = null;
  selectedWork = id; selected = null; detail = null;
  renderList();
  const item = workItems.find(w => w.id === id);
  if (item) renderWorkPanel(item);
  loadWorkBoard().catch(() => {});
}

// ---------------------------------------------------------------- live strip, tab badge & desktop notifications
function updateTasksTabBadge(summary) {
  const nav = $("navTasks");
  if (!nav) return;
  const s = summary || runningSummary(
    typeof tasks !== "undefined" ? tasks : [],
    typeof workItems !== "undefined" ? workItems : [],
    { projects: typeof projectData !== "undefined" ? projectData : [] }
  );
  let host = nav.querySelector ? nav.querySelector(".nav-badges") : null;
  if (!host) {
    host = el("span", "nav-badges");
    host.id = "navTasksBadges";
    const entry = nav.querySelector && nav.querySelector(".nav-entry");
    (entry || nav).append(host);
  }
  host.replaceChildren();
  if (s.runningCount > 0) {
    const b = el("span", "nav-badge run", `●${s.runningCount}`);
    b.title = `${s.runningCount} running`;
    host.append(b);
  }
  if (s.needsYouCount > 0) {
    const b = el("span", "nav-badge warn", `⚠${s.needsYouCount}`);
    b.title = `${s.needsYouCount} need you`;
    host.append(b);
  }
  host.hidden = !host.children.length;
}

function renderLiveStrip() {
  const summary = runningSummary(
    typeof tasks !== "undefined" ? tasks : [],
    typeof workItems !== "undefined" ? workItems : [],
    { projects: typeof projectData !== "undefined" ? projectData : [] }
  );
  updateTasksTabBadge(summary);
  const strip = $("liveStrip");
  if (!strip) return;
  if (!summary.visible) {
    strip.hidden = true;
    strip.replaceChildren();
    return;
  }
  strip.hidden = false;
  strip.replaceChildren();
  const lbl = el("span", "live-label" + (summary.runningCount ? " active" : ""), `RUNNING ${summary.runningCount}/${summary.maxParallel}`);
  strip.append(lbl);
  for (const r of summary.runningItems) {
    const chip = el("button", "live-chip live-chip-run");
    chip.type = "button";
    chip.title = `${r.title} · ${r.step}`;
    if (r.agent && typeof logo === "function") chip.append(logo(r.agent, "sm"));
    chip.append(el("span", "live-chip-title", r.title));
    const meta = el("span", "live-chip-meta");
    meta.append(r.step + " · ");
    const elapsed = el("span", "live-elapsed", formatElapsed(r.elapsedSeconds));
    elapsed.dataset.since = String(r.since);
    meta.append(elapsed);
    chip.append(meta);
    chip.onclick = () => {
      if (typeof setView === "function" && typeof view !== "undefined" && view !== "tasks") setView("tasks");
      if (r.kind === "work") openWorkItem(r.id);
      else if (typeof select === "function") select(r.id);
    };
    strip.append(chip);
  }
  if (summary.needsYouCount > 0) {
    const warn = el("button", "live-chip live-chip-warn", `${summary.needsYouCount} need you`);
    warn.type = "button";
    warn.title = "Open tasks needing your attention";
    warn.onclick = () => {
      if (typeof setView === "function" && typeof view !== "undefined" && view !== "tasks") setView("tasks");
      if (listMode !== "current") { listMode = "current"; prefSet("nexo.listMode", "current"); renderLevels(); }
      const first = summary.needsYouItems[0];
      if (first) {
        if (first.kind === "work") openWorkItem(first.id);
        else if (typeof select === "function") select(first.id);
      }
    };
    strip.append(warn);
  }
  if (summary.queuedCount > 0) {
    const nextText = summary.nextQueued ? ` · next: ${summary.nextQueued.title}` : "";
    const q = el("button", "live-queued", `${summary.queuedCount} queued${nextText}`);
    q.type = "button";
    if (summary.nextQueued) {
      q.title = `Next queued: ${summary.nextQueued.title}`;
      q.onclick = () => {
        if (typeof setView === "function" && typeof view !== "undefined" && view !== "tasks") setView("tasks");
        if (typeof select === "function") select(summary.nextQueued.id);
      };
    }
    strip.append(q);
  }
}

function updateLiveStripTimers() {
  const now = Date.now();
  for (const node of $("workBoard")?.querySelectorAll?.(".backlog-elapsed") || []) {
    const since = Number(node.dataset.since);
    if (Number.isFinite(since)) node.textContent = formatElapsed(Math.max(0, (now - since) / 1000));
  }
  const strip = $("liveStrip");
  if (!strip || strip.hidden || !strip.querySelectorAll) return;
  for (const node of strip.querySelectorAll(".live-elapsed")) {
    const since = Number(node.dataset.since);
    if (Number.isFinite(since)) node.textContent = formatElapsed(Math.max(0, (now - since) / 1000));
  }
}

const NOTIFY_STATUSES = new Set(["awaiting_approval", "merge_failed", "failed"]);
const lastTaskStatuses = new Map();
let taskNotificationsSeeded = false;

function desktopNotificationsEnabled() {
  return prefGet("nexo.desktopNotifications", "off") === "on";
}

function updateDesktopNotifyStatus() {
  const note = $("desktopNotifyStatus");
  if (!note) return;
  if (!desktopNotificationsEnabled()) { note.textContent = ""; return; }
  if (typeof Notification === "undefined") {
    note.textContent = "Desktop notifications are not supported in this browser; in-app toasts will be used instead.";
  } else if (Notification.permission === "denied") {
    note.textContent = "Notifications are blocked by browser/webview permissions; in-app toasts will be used instead.";
  } else if (Notification.permission === "default") {
    note.textContent = "Allow notifications when prompted, or in-app toasts will be used as a fallback.";
  } else {
    note.textContent = "Desktop notifications enabled.";
  }
}

function sendDesktopNotification(task) {
  const titleMap = { awaiting_approval: "Nexo · Needs approval", merge_failed: "Nexo · Merge failed", failed: "Nexo · Task failed" };
  const title = titleMap[task.status] || "Nexo · Task update";
  const body = task.title || String(task.task || "").trim().split(/\r?\n/)[0] || task.id || "Task needs attention";
  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    try {
      const n = new Notification(title, { body, tag: `nexo-task-${task.id}` });
      n.onclick = () => {
        try { if (typeof window !== "undefined" && window.focus) window.focus(); } catch (e) {}
        if (typeof setView === "function") setView("tasks");
        if (typeof select === "function") select(task.id);
      };
      return "notification";
    } catch (e) { /* fall through to toast */ }
  }
  if (typeof toast === "function") toast(`${title}: ${body}`);
  return "fallback";
}

function checkTaskNotifications(taskList) {
  const list = (taskList || []).filter(t => t && !(t.group_id || "").startsWith("bench-"));
  if (!taskNotificationsSeeded) {
    for (const t of list) lastTaskStatuses.set(t.id, t.status);
    taskNotificationsSeeded = true;
    return [];
  }
  const fired = [];
  for (const t of list) {
    const prev = lastTaskStatuses.get(t.id);
    lastTaskStatuses.set(t.id, t.status);
    if (prev !== t.status && NOTIFY_STATUSES.has(t.status) && desktopNotificationsEnabled()) {
      fired.push({ id: t.id, status: t.status, via: sendDesktopNotification(t) });
    }
  }
  return fired;
}

function renderWorkPanel(item) {
  const box = detailTarget(); box.replaceChildren();
  const act = item.activity || {state: item.status, commits: [], numstat: [], uncommitted: 0, last_change: null}, st = act.state;
  const head = el("div", "d-head");
  head.append(logo(item.agent, "md"), el("h2", null, item.intent), el("span", "id", item.id), el("span", "pill " + WORK_STATE_CLASS(st), st));
  box.append(head);

  const meta = el("div", "meta");
  meta.append(el("b", null, NAMES[item.agent] || item.agent), el("span", "mono", `${item.base} ← ${item.branch}`));
  box.append(meta);
  const chips = el("div", "chips");
  const chip = (t) => chips.append(el("span", "chip", t));
  const objective = objectiveData.find(o => o.id === item.objective_id);
  if (objective) chip(`objective: ${objective.title}`);
  chip(`started ${ago(item.created_at)}`);
  chip(act.last_change ? `last change ${ago(act.last_change)}` : "no changes yet");
  chip(`${act.commits.length} commit${act.commits.length === 1 ? "" : "s"}`);
  const added = act.numstat.reduce((n, f) => n + f.added, 0), removed = act.numstat.reduce((n, f) => n + f.removed, 0);
  chip(`+${added} −${removed} lines`);
  if (act.uncommitted) chip(`${act.uncommitted} uncommitted file${act.uncommitted === 1 ? "" : "s"}`);
  box.append(chips);
  if (act.reason) box.append(el("p", "muted", act.reason));
  box.append(workerControls(item));
  box.append(el("div", "path", item.worktree));
  box.append(summaryBox({...item, activity:act}));

  if (item.note) { box.append(el("h5", "sec", "Handoff")); box.append(el("div", "tasktext", item.note)); }
  for (const c of item.conflicts) {
    box.append(el("div", "work-conflict",
      `⚠ Also being changed by ${NAMES[c.agent] || c.agent} ("${c.intent}"): ${c.files.join(", ")}. Merge one first, then have the other rebase.`));
  }

  box.append(readinessCard(item));
  const acts = el("div", "library-actions");
  const button = (text, cls, fn, disabled) => { const b = el("button", "btn " + cls, text); b.onclick = fn; b.disabled = !!disabled; acts.append(b); return b; };
  const result = el("div", "merge-result");
  const run = async (action, confirmText) => {
    if (confirmText) {
      result.replaceChildren(el("p", null, confirmText));
      const proceed = el("button", "btn bad", "Delete worktree and branch");
      proceed.onclick = () => run(action); result.append(proceed); return;
    }
    result.className = "merge-result busy"; result.textContent = { merge: "Merging…", reopen: "Sending back…", abandon: "Removing…" }[action] || "Working…";
    try {
      await post(`/api/work/${item.id}/${action}`); toast(`${action} done`);
      if (action !== "reopen") selectedWork = null;
      delete workReadiness[item.id];
      await loadWorkBoard();
      if (!selectedWork) renderDetail();
    } catch (e) {
      // Keep the error in the panel (not only a toast) and re-check readiness.
      result.className = "merge-result err"; result.textContent = e.message; delete workReadiness[item.id];
    }
  };
  const rd = workReadiness[item.id];
  if (item.status === "submitted") {
    const label = rd && rd.data && rd.data.already_merged ? "Close (already merged)" : `Merge into ${item.base}`;
    const blocked = rd && rd.data && !rd.data.ready;
    const b = button(label, "ok", () => run("merge"), blocked);
    if (blocked) b.title = "Fix the blockers in the checklist above first";
  }
  if (item.exists === false) {
    // Merged or removed: the worktree is gone (maybe a locked leftover folder). Offer the repo instead.
    button("Open the repository instead", "", async () => { try { await openWorkspaceTarget({ repo: item.repo }); } catch (e) { toast(e.message); } });
    box.append(el("div", "muted", "This worker's worktree no longer exists (its work was merged or removed)."));
  } else {
    button("Open in Workspace", "", async () => { try { await openWorkspaceTarget(workspaceWorkTarget(item)); } catch (e) { toast(e.message); } });
  }
  if (item.status === "submitted") button("Send back", "", () => run("reopen"));
  box.append(acts, result);

  const hot = new Set(item.conflicts.flatMap(c => c.files));
  box.append(el("h5", "sec", `Files changed (${act.numstat.length || item.files.length}) · click a file for its diff`));
  const table = el("div", "work-numstat");
  const stats = Object.fromEntries(act.numstat.map(f => [f.file, f]));
  const files = item.files.length ? item.files : act.numstat.map(f => f.file);
  const open = workExpanded[item.id] || (workExpanded[item.id] = new Set());
  for (const file of files) {
    const st = stats[file];
    const r = el("button", "ns-row" + (hot.has(file) ? " hot" : "") + (open.has(file) ? " open" : ""));
    r.append(el("span", "ns-caret", open.has(file) ? "▾" : "▸"), el("code", null, file));
    if (st) r.append(el("span", "ns-add", `+${st.added}`), el("span", "ns-del", `−${st.removed}`));
    else r.append(el("span", "muted", "new / uncommitted"));
    r.onclick = () => { open.has(file) ? open.delete(file) : open.add(file); renderWorkPanel(item); };
    table.append(r);
    if (open.has(file)) table.append(fileDetail(item, file, hot.has(file)));
  }
  if (!files.length) table.append(el("span", "muted", "No changes yet."));
  box.append(table);

  box.append(el("h5", "sec", `Commits (${act.commits.length})`));
  if (!act.commits.length) box.append(el("div", "muted", "No commits yet on this branch."));
  for (const c of act.commits) {
    const line = el("div", "work-commit");
    line.append(el("code", null, c.hash), el("span", null, c.subject), el("span", "muted", ago(c.at)));
    box.append(line);
  }

  const claims = workCoord.claims.filter(c => c.work_id === item.id || (c.agent === item.agent && c.repo === item.repo));
  box.append(el("h5", "sec", `Claimed files (${claims.length})`));
  if (!claims.length) box.append(el("div", "muted", "No claims. Agents claim files before editing them (MCP claim or nexo work claim)."));
  for (const c of claims) box.append(el("div", "work-commit", `🔒 ${c.path}${c.reason ? " · " + c.reason : ""} · until ${new Date(c.expires_at).toLocaleTimeString()}`));

  const msgs = workCoord.messages.filter(m => m.sender === item.agent || m.recipient === item.agent || m.work_id === item.id);
  box.append(el("h5", "sec", `Messages (${msgs.length})`));
  if (!msgs.length) box.append(el("div", "muted", "No messages from or to this worker yet."));
  for (const m of msgs) {
    const line = el("div", "work-msg");
    line.append(el("b", null, `${NAMES[m.sender] || m.sender} → ${m.recipient === "*" ? "everyone" : NAMES[m.recipient] || m.recipient}`),
                el("span", "pill s-idle", m.kind), el("span", "muted", ago(m.created_at)), el("div", null, m.body));
    box.append(line);
  }
}

// ---------------------------------------------------------------- worker review: summary + per-file diffs
const workExpanded = {};      // work id -> Set of expanded files (survives the 3 s refresh)
const workDiffs = {};         // "id:file" -> diff payload
const workSummaries = {};     // work id -> AI summary payload (or {loading})

function briefSummary(item) {
  const act = item.activity, name = NAMES[item.agent] || item.agent;
  const added = act.numstat.reduce((n, f) => n + f.added, 0), removed = act.numstat.reduce((n, f) => n + f.removed, 0);
  const folders = {};
  for (const f of item.files) { const dir = f.includes("/") ? f.slice(0, f.lastIndexOf("/")) : "(repo root)"; folders[dir] = (folders[dir] || 0) + 1; }
  const top = Object.entries(folders).sort((a, b) => b[1] - a[1])[0];
  const parts = [];
  if (!item.files.length) parts.push(`${name} has started but has not changed any file yet.`);
  else parts.push(`${name} has made ${act.commits.length} commit${act.commits.length === 1 ? "" : "s"} touching ${item.files.length} file${item.files.length === 1 ? "" : "s"} (+${added}/−${removed})` +
                  (top ? `, mostly in ${top[0]}` : "") + ".");
  if (act.commits[0]) parts.push(`Latest: “${act.commits[0].subject}” ${ago(act.commits[0].at)}.`);
  if (act.uncommitted) parts.push(`${act.uncommitted} file${act.uncommitted === 1 ? " is" : "s are"} not committed yet.`);
  for (const c of item.conflicts) parts.push(`Overlaps with ${NAMES[c.agent] || c.agent} on ${c.files.join(", ")}.`);
  if (item.status === "submitted") parts.push("Submitted: ready for your review and merge.");
  return parts.join(" ");
}

function summaryBox(item) {
  const box = el("div", "work-summary-box");
  box.append(el("p", "work-brief", briefSummary(item)));
  const ai = workSummaries[item.id];
  const row = el("div", "ai-summary");
  if (ai && ai.loading) row.append(el("span", "muted pulse", "Writing a summary of the diff…"));
  else if (ai && ai.summary) {
    const head = el("div", "ai-head");
    head.append(el("b", null, "✨ AI summary"), el("span", "muted", `${ai.model}${ai.cached ? " · cached" : ""}`));
    const again = el("button", "btn sm ghost", "Refresh"); again.onclick = () => requestSummary(item, true); head.append(again);
    row.append(head, el("div", "ai-text", ai.summary));
  } else {
    if (ai && ai.error) row.append(el("div", "err", ai.error));
    const b = el("button", "btn sm", "✨ AI summary of the diff");
    b.title = "A fast model (the advisor role) reads the diff and writes a few bullets. Cached until the work changes.";
    b.onclick = () => requestSummary(item, false); row.append(b);
  }
  box.append(row);
  if (!ai) api(`/api/work/${item.id}/summary`).then(s => { if (s && s.summary) { workSummaries[item.id] = s; if (selectedWork === item.id) renderWorkPanel(item); } }).catch(() => {});
  return box;
}

async function requestSummary(item, force) {
  if (force) delete workSummaries[item.id];
  workSummaries[item.id] = { loading: true }; renderWorkPanel(item);
  try { workSummaries[item.id] = await post(`/api/work/${item.id}/summary`, {}); }
  catch (e) { workSummaries[item.id] = { error: e.message }; }
  if (selectedWork === item.id) renderWorkPanel(workItems.find(w => w.id === item.id) || item);
}

function workspaceWorkTarget(item) {
  return item.id.startsWith("task:") ? { task_id: item.id.slice(5) } : { work_id: item.id };
}

function fileDetail(item, file, isHot) {
  const key = `${item.id}:${file}`, wrap = el("div", "ns-detail");
  const acts = el("div", "ns-actions");
  const btn = (text, fn) => { const b = el("button", "btn sm", text); b.onclick = (e) => { e.stopPropagation(); fn(); }; acts.append(b); };
  btn("Open in Workspace", async () => {
    setView("workspace");
    try { await openWorkspaceTarget(workspaceWorkTarget(item)); await wsOpenDiff(file); } catch (e) { toast(e.message); }
  });
  btn("Open in VS Code", async () => {
    try { await post("/api/workspace/vscode", { repo: item.worktree, path: file }); toast("Opened in VS Code"); } catch (e) { toast(e.message); }
  });
  btn("Copy path", async () => {
    const full = item.worktree + "\\" + file.replace(/\//g, "\\");
    try { await navigator.clipboard.writeText(full); toast("Path copied"); } catch (e) { toast(full); }
  });
  btn("Reload diff", () => { delete workDiffs[key]; renderWorkPanel(item); });
  if (isHot) acts.append(el("span", "work-warn", "⚠ another worker is changing this file too"));
  wrap.append(acts);
  const d = workDiffs[key];
  if (!d) {
    wrap.append(el("div", "muted", "Loading diff…"));
    api(`/api/work/${item.id}/diff?file=${encodeURIComponent(file)}`)
      .then(r => { workDiffs[key] = r; if (selectedWork === item.id) renderWorkPanel(item); })
      .catch(e => { workDiffs[key] = { error: e.message }; if (selectedWork === item.id) renderWorkPanel(item); });
  } else if (d.error) wrap.append(el("div", "err", d.error));
  else if (d.binary) wrap.append(el("div", "muted", "Binary file: open it in VS Code."));
  else {
    wrap.append(diffView(d.diff));
    if (d.truncated) wrap.append(el("div", "muted", "Diff truncated: open the file to see all of it."));
  }
  return wrap;
}

// ---------------------------------------------------------------- merge readiness (live checklist)
// Like Conductor's Checks tab: before merging, show what is ready and what blocks,
// with one-click fixes (rebase onto main, ask the agent to fix). Rechecked every 10 s
// while the panel is open, and immediately after any action.
const workReadiness = {};   // work id -> { at, data } | { at, loading }
const READY_ICON = { ok: "✓", warn: "⚠", fail: "✕" };

function readinessCard(item) {
  const card = el("div", "readiness");
  const task = !!item.task;
  const entry = workReadiness[item.id];
  if (!task && (!entry || (Date.now() - entry.at > 10000 && !entry.loading))) {
    workReadiness[item.id] = { ...(entry || {}), at: Date.now(), loading: true };
    api(`/api/work/${item.id}/readiness`)
      .then(data => { workReadiness[item.id] = { at: Date.now(), data }; if (selectedWork === item.id) renderWorkPanel(workItems.find(w => w.id === item.id) || item); })
      .catch(e => { workReadiness[item.id] = { at: Date.now(), data: { ready: false, summary: e.message, checks: [] } }; });
  }
  const data = task ? item.readiness : (workReadiness[item.id] || {}).data;
  const head = el("div", "readiness-head");
  head.append(el("b", null, "Merge readiness"));
  if (!data) { head.append(el("span", "muted pulse", "checking…")); card.append(head); return card; }
  head.append(el("span", "pill " + (data.ready ? "s-ok" : data.checks.some(c => c.state === "fail") ? "s-bad" : "s-wait"), data.summary));
  const recheck = el("button", "btn sm ghost", "Re-check");
  recheck.onclick = () => { if (task) { loadDetail(); return; } delete workReadiness[item.id]; renderWorkPanel(item); };
  head.append(recheck);
  card.append(head);
  const note = el("div", "readiness-note");
  for (const c of data.checks) {
    const row = el("div", "readiness-row " + c.state);
    row.append(el("span", "ri", READY_ICON[c.state] || "·"), el("span", "rl", c.label));
    if (c.detail) row.append(el("span", "rd", c.detail));
    const acts = el("span", "ra");
    if (!task && c.action === "rebase") {
      const rb = el("button", "btn sm", `Rebase onto ${item.base}`);
      rb.onclick = async () => {
        rb.disabled = true; note.textContent = "Rebasing…";
        try {
          const r = await post(`/api/work/${item.id}/rebase`, {});
          note.textContent = r.message + (r.conflicts && r.conflicts.length ? ` Conflicting: ${r.conflicts.join(", ")}` : "");
          note.className = "readiness-note " + (r.ok ? "ok" : "err");
        } catch (e) { note.textContent = e.message; note.className = "readiness-note err"; }
        delete workReadiness[item.id]; loadWorkBoard().catch(() => {});
      };
      acts.append(rb);
    }
    if (!task && c.action === "retarget") {
      const rt = el("button", "btn sm primary", `Re-target to ${data.suggested_base || "main"}`);
      rt.onclick = async () => {
        try {
          const r = await post(`/api/work/${item.id}/retarget`, {});
          note.textContent = r.message; note.className = "readiness-note ok";
        } catch (e) { note.textContent = e.message; note.className = "readiness-note err"; }
        delete workReadiness[item.id]; loadWorkBoard().catch(() => {});
      };
      acts.append(rt);
    }
    if (!task && (c.action === "rebase" || c.action === "ask_commit")) {
      const ask = el("button", "btn sm ghost", `Ask ${NAMES[item.agent] || item.agent} to fix`);
      ask.onclick = async () => {
        try {
          await post(`/api/work/${item.id}/ask`, { problem: c.action, detail: c.detail });
          note.textContent = `Message sent to ${NAMES[item.agent] || item.agent}; the work goes back to "working" until it resubmits.`;
          note.className = "readiness-note ok"; delete workReadiness[item.id]; loadWorkBoard().catch(() => {});
        } catch (e) { note.textContent = e.message; note.className = "readiness-note err"; }
      };
      acts.append(ask);
    }
    if (acts.children.length) row.append(acts);
    card.append(row);
  }
  card.append(note);
  return card;
}

// ---------------------------------------------------------------- "Nexo was updated" banner
// After a merge changes Nexo's own code, the running app still has the old code in
// memory until it restarts. Compare the running version with the one on disk.
async function checkForUpdate() {
  try {
    const h = await api("/api/health");
    const state = await api("/api/restart");
    let bar = document.getElementById("updateBanner");
    if (state.draining || state.restarting || h.stale || (h.installed && h.installed !== h.version)) {
      if (!bar) {
        bar = el("div", "update-banner"); bar.id = "updateBanner";
        document.body.insertBefore(bar, document.body.firstChild);
      }
      const message = state.restarting ? "Restarting Nexo…" : state.draining
        ? `Restarting when idle · ${state.running} running${state.terminals ? ` · ${state.terminals} terminal(s) open` : ""}`
        : "Nexo's code changed since this window started: restart to load it";
      bar.replaceChildren(el("span", null, message));
      const restart = el("button", "btn", state.draining ? "Cancel" : "Restart Nexo");
      restart.disabled = !!state.restarting || h.restart_available === false;
      restart.onclick = async () => {
        restart.disabled = true;
        try { await post("/api/restart", { when: state.draining ? "cancel" : "idle" }); await checkForUpdate(); }
        catch (e) { toast(e.message); restart.disabled = false; }
      };
      bar.append(restart);
    } else if (bar) bar.remove();
  } catch (e) { /* server restarting */ }
}
// Only in a real page: tests load this file in Node, where a timer would keep the process alive.
if (typeof window !== "undefined" && typeof document !== "undefined" && document.body) {
  setTimeout(() => { checkForUpdate(); setInterval(checkForUpdate, 2000); }, 4000);
}


async function openRecoverySettings() {
  try {
    const settings = await api("/api/settings");
    const dlg = el("dialog"), form = el("div", "decide");
    form.append(el("h2", null, "Recovery & idle settings"));
    form.append(el("div", "muted", "Updates from main try Git conflict recovery automatically without tokens. Resolve conflicts allows one agent attempt."));
    const inputs = {};
    const autoRestart = el("input"); autoRestart.type = "checkbox"; autoRestart.checked = settings.auto_restart !== false;
    const autoLabel = el("label", null, "Restart automatically when Nexo's code changed and nothing is running");
    autoLabel.append(autoRestart); form.append(autoLabel);
    for (const [key, title] of [["idle_minutes", "Idle after (minutes)"], ["stalled_minutes", "Stalled after (minutes)"], ["orphaned_minutes", "Orphaned after (minutes)"]]) {
      const input = el("input"); input.type = "number"; input.min = "1"; input.value = settings[key];
      const label = el("label", null, title); label.append(input); form.append(label); inputs[key] = input;
    }
    const error = el("div", "err"), save = el("button", "btn primary", "Save"), close = el("button", "btn", "Close");
    close.onclick = () => dlg.close();
    save.onclick = async () => {
      try {
        const values = { auto_restart: autoRestart.checked };
        for (const [key, input] of Object.entries(inputs)) values[key] = Number(input.value);
        await post("/api/settings", values); dlg.close(); await loadWorkBoard();
      } catch (e) { error.textContent = e.message; }
    };
    form.append(error, save, close); dlg.append(form); document.body.append(dlg);
    dlg.onclose = () => dlg.remove(); dlg.showModal();
  } catch (e) { toast(e.message); }
}

function workerControls(item) {
  const wrap = el("div", "library-actions");
  if (item.kind === "task" || !["active", "submitted", "paused"].includes(item.status)) return wrap;
  const note = el("div", "muted");
  const run = async (action, body = {}) => {
    try { await post(`/api/work/${item.id}/${action}`, body); selectedWork = null; await loadWorkBoard(); renderDetail(); }
    catch (e) { note.textContent = e.message; }
  };
  for (const [action, title] of [["nudge", "Nudge"], ["pause", "Pause"], ["archive", "Archive"]]) {
    const button = el("button", "btn sm", title); button.onclick = () => run(action); wrap.append(button);
  }
  const reassign = el("button", "btn sm", "Reassign");
  reassign.onclick = async () => {
    reassign.disabled = true;
    try {
      const roles = await api("/api/roles"), catalog = await api("/api/catalog");
      const agent = el("select"), handoff = el("textarea"); handoff.placeholder = "Handoff instructions";
      const names = [...new Set([...Object.values(roles).map(r => r.agent), ...catalog.map(a => a.name)])].filter(a => a !== item.agent);
      for (const name of names) { const option = el("option", null, NAMES[name] || name); option.value = name; agent.append(option); }
      const dialog = el("dialog"), form = el("div", "decide"), error = el("div", "err");
      const transfer = el("button", "btn sm", "Send handoff"), cancel = el("button", "btn sm", "Cancel");
      transfer.onclick = async () => {
        transfer.disabled = true;
        try {
          await post(`/api/work/${item.id}/reassign`, {agent: agent.value, note: handoff.value});
          dialog.close(); selectedWork = null; await loadWorkBoard(); renderDetail();
        } catch (e) { error.textContent = e.message; transfer.disabled = false; }
      };
      cancel.onclick = () => dialog.close();
      form.append(el("h2", null, "Reassign worker"),
        el("p", "muted", `Starts a Nexo task on this worktree. Stop any external ${NAMES[item.agent] || item.agent} session still editing it to avoid collisions.`),
        agent, handoff, error, transfer, cancel);
      dialog.append(form); document.body.append(dialog);
      dialog.onclose = () => { dialog.remove(); reassign.disabled = false; }; dialog.showModal();
    } catch (e) { note.textContent = e.message; reassign.disabled = false; }
  };
  wrap.append(reassign);
  if (item.status === "paused") { const resume = el("button", "btn sm", "Resume"); resume.onclick = () => run("reopen"); wrap.append(resume); }
  const abandon = el("button", "btn sm bad", "Abandon");
  abandon.onclick = () => {
    abandon.disabled = true;
    const remove = el("button", "btn sm bad", "Delete worktree and branch"); remove.onclick = () => run("abandon");
    wrap.append(el("span", "muted", "This deletes the changes permanently."), remove);
  };
  wrap.append(abandon);
  for (const task of item.superseded_by || []) {
    const close = el("button", "btn sm", `Superseded by ${task.id}: close work`);
    close.title = task.title;
    close.onclick = () => run("supersede", {task_id: task.id}); wrap.append(close);
  }
  wrap.append(note); return wrap;
}
