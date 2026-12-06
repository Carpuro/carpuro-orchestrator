/* Navigation preferences and the streamlined agent setup dialog. */
const NAV_IDS = { tasks: "navTasks", workspace: "navWorkspace", context: "navContext", models: "navModels",
  connections: "navConn", new_task: "menuNewTask", new_terminal: "menuTerminal", add_agent: "menuAddAgent" };
const NAV_LABELS = { tasks: "Tasks", workspace: "Workspace", context: "Context", models: "Models & usage",
  connections: "Connections", new_task: "New task", new_terminal: "New terminal", add_agent: "Add agent" };
let navigationSettings = { items: Object.entries(NAV_LABELS).map(([id, label]) => ({ id, label, visible: true })) };
let navigationDefaults = navigationSettings.items.map(item => ({ ...item }));
let navigationDraft = [], navigationButtons = {};
let agentPresets = [], agentEditing = null;

function navigationLabel(id) { return (navigationSettings.items.find(i => i.id === id) || {}).label || NAV_LABELS[id] || id; }

function applyNavigation(settings) {
  navigationSettings = settings;
  const host = $("menuLinks");
  for (const item of settings.items) {
    const button = navigationButtons[item.id];
    if (!button) continue;
    const description = button.querySelector("small");
    button.replaceChildren(document.createTextNode(item.label));
    if (description) button.append(description);
    host.append(button);
  }
  $("menuCurrent").textContent = navigationLabel(view);
  $("workspaceShortcut").textContent = "</> " + navigationLabel("workspace");
  $("workspaceShortcut").hidden = !settings.items.find(i => i.id === "workspace").visible;
  $("newBtn").textContent = "+ " + navigationLabel("new_task");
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

async function openAddAgent(name = null) {
  agentEditing = typeof name === "string" ? name : null;
  resetAgentForm();
  $("aTitle").textContent = agentEditing ? "Edit agent" : "Add an agent";
  const select = $("aPreset"); select.replaceChildren(new Option("Choose an agent…", "")); select.disabled = !!agentEditing;
  $("aSave").disabled = true; $("aSave").textContent = agentSaveLabel();
  $("addAgentDlg").showModal();
  try {
    agentPresets = await api("/api/agent-presets");
    for (const [installed, title] of [[true, "Detected on this machine"], [false, "Available CLIs"]]) {
      const group = el("optgroup"); group.label = title;
      for (const preset of agentPresets.filter(p => p.installed === installed)) {
        const option = new Option(preset.display + (preset.added ? " · already added" : ""), preset.key);
        option.disabled = preset.added; group.append(option);
      }
      if (group.children.length) select.append(group);
    }
  } catch (e) { $("aErr").textContent = `Presets unavailable: ${e.message}. You can still configure a custom CLI.`; }
  select.append(new Option("Custom CLI…", "__custom"));
  if (agentEditing) {
    const entry = catalog[agentEditing];
    if (!entry || entry.builtin) { $("aErr").textContent = "Only custom agents have editable command settings."; return; }
    select.append(new Option(entry.display, "__editing")); select.value = "__editing";
    populateAgent(entry.spec, agentEditing); $("aName").readOnly = true;
    previewAgent({ ...entry.spec, installed: !!(agentInfo[agentEditing] || {}).installed });
    if (!(agentInfo[agentEditing] || {}).installed) { $("aTest").checked = false; $("aTest").disabled = true; }
    $("aAdvanced").open = true; $("aSave").disabled = false;
  }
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
    await loadCatalog(); $("addAgentDlg").close(); toast(`${NAMES[name] || name} saved`);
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
  $("aCancel").onclick = () => $("addAgentDlg").close();
  $("aSave").onclick = saveAgentSetup;
}
