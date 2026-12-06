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
}

let libraryItems = [], librarySelected = null, libraryTab = "account", libraryHarnesses = {}, libraryModels = {};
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
    const head = el("div", "ws-toolbar"); head.append(el("h2", null, `Agents · ${libraryItems.length - 1}`));
    const search = el("input"); search.type = "search"; search.placeholder = "Search agents…"; search.setAttribute("aria-label", "Search agents");
    search.oninput = () => renderLibraryList(search.value);
    const add = el("button", "btn", "Custom CLI"); add.onclick = () => { librarySelected = "__custom"; libraryTab = "setup"; renderLibraryList(search.value); renderLibraryDetail(); };
    head.append(search, el("span", "spacer"), add); root.append(head);
    const layout = el("div", "agent-library"), list = el("div", "agent-library-list"), detail = el("div", "agent-library-detail");
    list.id = "libraryList"; detail.id = "libraryDetail"; layout.append(list, detail); root.append(layout);
    renderLibraryList(""); renderLibraryDetail();
  } catch (e) {
    const retry = el("button", "btn", "Retry agents"); retry.onclick = loadAgentLibrary;
    root.replaceChildren(el("div", "err", e.message), retry);
  }
}
function libraryLogo(item) {
  const tile = el("span", "logo");
  if (item.logo) { const image = el("img"); image.src = item.logo; image.alt = ""; tile.append(image); }
  return tile;
}
function renderLibraryList(query) {
  const list = $("libraryList"); list.replaceChildren();
  for (const item of libraryItems.filter(a => a.display.toLowerCase().includes(query.toLowerCase()))) {
    const button = el("button", item.name === librarySelected ? "on" : "");
    const text = el("span"); text.append(el("b", null, item.display), el("small", "muted", item.registered ? " · configured" : " · available"));
    text.style.flex = "1";
    const state = item.registered ? agentState(item.health) : item.installed ? "signed_in" : "missing";
    const dot = el("span", "dot a-" + state); dot.title = item.registered ? STATE_TEXT[state] || "Not checked" : item.installed ? "Detected" : "Not installed";
    button.append(libraryLogo(item), text, dot);
    button.onclick = () => { librarySelected = item.name; renderLibraryList(query); renderLibraryDetail(); };
    list.append(button);
  }
  if (!list.children.length) list.append(el("p", "small", "No matching agents"));
}
function renderLibraryDetail() {
  restoreAgentSetup();
  const item = libraryItems.find(a => a.name === librarySelected), root = $("libraryDetail"); root.replaceChildren();
  if (!item) return;
  if (item.builtin && libraryTab === "setup") libraryTab = "account";
  const title = el("div", "meta"); title.append(libraryLogo(item), el("h3", null, item.display)); root.append(title);
  const tabs = el("div", "actions library-tabs");
  for (const [id, label] of [["account", "Account"], ["models", "Models"], ["health", "Health"], ["harness", "Harness"], ...(!item.builtin ? [["setup", "Configuration"]] : [])]) {
    const button = el("button", "btn sm" + (libraryTab === id ? " primary" : ""), label);
    button.onclick = () => { libraryTab = id; renderLibraryDetail(); }; tabs.append(button);
  }
  root.append(tabs);
  const h = item.health || {}, harness = libraryHarnesses[item.name];
  if (libraryTab === "setup" && !item.builtin) { beginAgentSetup(item, root); return; }
  if (libraryTab === "account" || libraryTab === "health") {
    root.append(el("h4", null, item.registered ? STATE_TEXT[agentState(h)] || "Not checked" : "Available to add"),
      el("p", "small", item.registered ? h.path || "CLI not detected on PATH" : item.installed ? "CLI detected on this machine" : "Not installed on this machine"));
    if (h.version) root.append(el("pre", null, h.version));
    if (h.login_hint) root.append(el("p", "small", h.login_hint));
    if (h.verify_detail) root.append(el("p", "small", `Last connection check: ${h.verify_detail}`));
    if (item.install && !item.installed) root.append(el("h4", null, "Installation"), el("pre", null, item.install));
    if (usageData && usageData.agents[item.name]) root.append(usageBars(item.name));
  } else if (libraryTab === "models") {
    const configured = (libraryModels[item.name] || {}).models || [];
    root.append(el("h4", null, "Configured models"), el("p", "small", configured.length ? configured.join(" · ") : "Uses the CLI's configured default model. Add and sign in to read its model configuration."));
    const effort = (libraryModels[item.name] || {}).efforts || [];
    if (effort.length) root.append(el("p", "small", "Reasoning effort: " + effort.join(" · ")));
  } else {
    root.append(el("p", "small", "The harness is Nexo's execution adapter: it sends prompts to the CLI and coordinates tools, checks, review and approval."));
    const spec = harness || item;
    root.append(el("h4", null, "Worker command"), el("pre", null, (spec.worker || []).join(" ")),
      el("h4", null, "Reviewer command"), el("pre", null, (spec.reviewer || []).join(" ")),
      el("p", "small", "Prompt input: " + (spec.prompt_via || "CLI default")),
      el("p", "small", harness ? harness.restrictions : "Preset template: verify flags and reviewer restrictions with your installed CLI version."));
    if (harness) root.append(el("p", "small", harness.workflow), el("p", "small", harness.tools));
  }
  const actions = el("div", "actions"), configure = el("button", "btn primary", item.registered ? item.builtin ? "View status" : "Edit configuration" : "Add this agent");
  configure.onclick = () => {
    if (item.registered && item.builtin) { openAgent = item.name; renderAgentDialog(); $("agentDlg").showModal(); }
    else { libraryTab = "setup"; renderLibraryDetail(); }
  };
  actions.append(configure); root.append(actions);
}
