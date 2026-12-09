/* Local editor and real PTY terminals. Uses the dashboard's authenticated API. */
let wsTarget = null, wsFile = null, wsOriginal = "", wsEpoch = 0, wsFileRequest = 0;
const wsSessions = new Map();
let wsActiveTerminal = null, wsLoading = null;
let wsChanges = [], wsReview = false, wsSelectedPath = null;

function wsMessage(message) { $("wsStatus").textContent = message; }
function wsParams(extra = {}) { return new URLSearchParams({ ...wsTarget, ...extra }).toString(); }
function wsDirty() { return wsFile && $("wsCode").value !== wsOriginal; }
function wsCanDiscard() { if (!wsDirty()) return true; wsMessage("Save your changes before opening another file or workspace."); return false; }
function wsTargetValue(target) { return target.work_id ? "work:" + target.work_id : target.task_id ? "task:" + target.task_id : "repo:" + target.repo; }
function wsParseTarget(value) { return value.startsWith("work:") ? { work_id: value.slice(5) } : value.startsWith("task:") ? { task_id: value.slice(5) } : { repo: value.slice(5) }; }

async function loadWorkspace() {
  if (wsLoading) return wsLoading;
  wsLoading = (async () => {
    const [repos, runs, sessions] = await Promise.all([api("/api/repos"), api("/api/tasks"), api("/api/terminals")]);
    const sel = $("wsTarget"), current = wsTarget ? wsTargetValue(wsTarget) : "";
    sel.replaceChildren(new Option("Select a repository or task…", ""));
    const group = el("optgroup"); group.label = "Repositories";
    for (const repo of repos.all) group.append(new Option(repo.split(/[\\/]/).pop(), "repo:" + repo));
    sel.append(group);
    const worktrees = el("optgroup"); worktrees.label = "Task worktrees";
    for (const t of runs.filter(t => !["queued", "merged", "rejected", "no_changes"].includes(t.status)))
      worktrees.append(new Option(`${t.title || firstLine(t.task)} · ${t.id}`, "task:" + t.id));
    sel.append(worktrees);
    if (current && ![...sel.options].some(o => o.value === current)) sel.append(new Option(current, current));
    sel.value = current;
    const profiles = $("wsProfile"), previous = profiles.value;
    profiles.replaceChildren(new Option("PowerShell", "shell"));
    for (const name of AGENTS) profiles.append(new Option(NAMES[name] || name, name));
    if ([...profiles.options].some(o => o.value === previous)) profiles.value = previous;
    for (const session of sessions) if (!wsSessions.has(session.id)) wsAttachTerminal(session);
    wsRenderTerminalTabs();
    if (wsActiveTerminal) wsSelectTerminal(wsActiveTerminal, false);
  })();
  try { await wsLoading; } finally { wsLoading = null; }
}

async function openWorkspaceTarget(target) {
  if (!wsCanDiscard()) return;
  wsTarget = target; wsEpoch++; wsFile = null; wsOriginal = "";
  wsChanges = []; wsReview = false; wsSelectedPath = null;
  wsShowMode(false); $("wsDiffToggle").hidden = true; $("wsFileToggle").hidden = true;
  $("wsCode").value = ""; $("wsCode").disabled = true;
  $("wsFilename").textContent = "No file open"; $("wsLines").textContent = "1";
  setView("workspace");
  await loadWorkspace();
  await wsLoadTree();
}

async function wsLoadTree() {
  const epoch = wsEpoch;
  if (!wsTarget) { wsMessage("Select a repository or task first"); return; }
  try {
    const [result, changes] = await Promise.all([api("/api/workspace/tree?" + wsParams()), api("/api/workspace/changes?" + wsParams())]);
    if (epoch !== wsEpoch) return;
    wsChanges = changes.files; wsReview = changes.review;
    $("wsLocation").textContent = `${wsReview ? "PR worktree" : "Repository"} · ${result.root}`;
    const explorer = $("wsExplorer"); explorer.replaceChildren();
    if (wsReview) {
      explorer.append(el("b", "ws-changes-heading", `Changes (${wsChanges.length})`));
      if (!wsChanges.length) explorer.append(el("p", "muted", "No changes in this PR yet"));
      for (const change of wsChanges) {
        const button = el("button", "ws-change", `${change.status} ${change.file}  +${change.added} / -${change.removed}`);
        button.onclick = () => wsOpenDiff(change.file).catch(e => wsMessage(e.message)); explorer.append(button);
      }
      explorer.append(el("hr"));
    }
    wsRenderTree(result.entries, explorer, epoch);
    wsMessage(result.truncated ? "Showing the first 1,000 entries. Open a folder to browse further." : "Files refreshed");
    if (wsReview && !wsSelectedPath) {
      if (wsChanges.length) await wsOpenDiff(wsChanges[0].file);
      else { $("wsDiff").replaceChildren(el("p", "muted", "No changes in this PR yet")); wsShowMode(true); }
    }
  } catch (e) {
    // Never leave the previous target's files on screen next to an error.
    if (epoch === wsEpoch) { $("wsExplorer").replaceChildren(); $("wsLocation").textContent = ""; }
    wsMessage(e.message);
  }
}

function wsRenderTree(entries, host, epoch) {
  for (const entry of entries) {
    const item = el("div"), button = el("button", null, `${entry.directory ? "▸" : "·"} ${entry.name}`);
    button.title = entry.path; item.append(button); host.append(item);
    const change = wsChanges.find(f => f.file === entry.path);
    if (change) { button.classList.add("ws-change"); button.append(el("span", null, `  ${change.status}`)); }
    if (entry.directory) {
      button.setAttribute("aria-expanded", "false");
      const children = el("div"); children.style.paddingLeft = "12px"; children.hidden = true; item.append(children);
      let loaded = false;
      button.onclick = async () => {
        try {
          if (!loaded) {
            const result = await api("/api/workspace/tree?" + wsParams({ path: entry.path }));
            if (epoch !== wsEpoch) return;
            wsRenderTree(result.entries, children, epoch); loaded = true;
            if (result.truncated) children.append(el("small", "muted", "First 1,000 entries"));
          }
          children.hidden = !children.hidden;
          button.textContent = `${children.hidden ? "▸" : "▾"} ${entry.name}`;
          button.setAttribute("aria-expanded", String(!children.hidden));
        } catch (e) { wsMessage(e.message); }
      };
    } else button.onclick = () => (change ? wsOpenDiff(entry.path) : wsOpenFile(entry.path)).catch(e => wsMessage(e.message));
  }
}

function wsShowMode(diff) {
  $("wsDiff").hidden = !diff; $("wsEditBody").hidden = diff;
  $("wsDiffToggle").classList.toggle("on", diff); $("wsFileToggle").classList.toggle("on", !diff);
  $("wsSave").hidden = diff; $("wsReload").hidden = diff;
}

async function wsOpenDiff(path) {
  if (!wsCanDiscard()) return;
  const epoch = wsEpoch, request = ++wsFileRequest;
  const result = await api("/api/workspace/changes?" + wsParams({ path }));
  if (epoch !== wsEpoch || request !== wsFileRequest) return;
  wsSelectedPath = path; wsFile = null; wsOriginal = ""; $("wsCode").value = "";
  $("wsFilename").textContent = path;
  $("wsDiff").replaceChildren(diffView(result.diff || (result.binary ? "Binary file changed" : "No diff yet.")));
  if (result.truncated) $("wsDiff").append(el("p", "muted", "Diff truncated"));
  $("wsDiffToggle").hidden = false;
  $("wsFileToggle").hidden = wsChanges.find(f => f.file === path)?.status === "D";
  wsShowMode(true); wsMessage(`${path} · Diff`);
}

async function wsOpenFile(path) {
  if (!wsCanDiscard()) return;
  const epoch = wsEpoch, request = ++wsFileRequest;
  const file = await api("/api/workspace/file?" + wsParams({ path }));
  if (epoch !== wsEpoch || request !== wsFileRequest) return;
  wsSelectedPath = path; wsShowMode(false);
  $("wsDiffToggle").hidden = !wsChanges.some(f => f.file === path); $("wsFileToggle").hidden = $("wsDiffToggle").hidden;
  wsFile = file; wsOriginal = file.content.replace(/\r\n/g, "\n");
  $("wsCode").value = file.content; $("wsCode").disabled = false;
  $("wsCode").scrollTop = 0; wsEditorChanged();
  wsMessage(`${path} · UTF-8 · ${file.content.split("\n").length} lines`);
}

function wsEditorChanged() {
  const editor = $("wsCode");
  $("wsFilename").textContent = wsFile ? wsFile.path + (wsDirty() ? " ●" : "") : "No file open";
  $("wsSave").disabled = !wsDirty(); $("wsReload").disabled = !wsFile;
  $("wsLines").textContent = Array.from({ length: editor.value.split("\n").length }, (_, i) => i + 1).join("\n");
  $("wsLines").scrollTop = editor.scrollTop;
}

async function wsSaveFile() {
  if (!wsFile || !wsDirty()) return;
  const target = { ...wsTarget }, path = wsFile.path, content = $("wsCode").value, epoch = wsEpoch;
  try {
    const saved = await post("/api/workspace/save", { ...target, path, content, version: wsFile.version });
    if (epoch !== wsEpoch || !wsFile || wsFile.path !== path) return;
    wsFile = saved; wsOriginal = saved.content.replace(/\r\n/g, "\n"); wsEditorChanged();
    await wsLoadTree();
    wsMessage(`Saved ${path}`);
  } catch (e) { wsMessage(e.message); }
}

async function newWorkspaceTerminal() {
  if (!wsTarget) { wsMessage("Select a repository or task before opening a terminal"); $("wsTarget").focus(); return; }
  if (typeof Terminal === "undefined") throw new Error("The terminal component did not load. Reload Nexo");
  const session = await post("/api/terminals", { ...wsTarget, profile: $("wsProfile").value || "shell" });
  wsAttachTerminal(session); wsSelectTerminal(session.id); wsRenderTerminalTabs();
}

function wsTerminalTheme() {
  const css = getComputedStyle(document.documentElement);
  const color = token => css.getPropertyValue(token).trim();
  return { background: color('--surface-1'), foreground: color('--text'),
    cursor: color('--accent-text'), selectionBackground: color('--indigo-a5') };
}

function wsAttachTerminal(session) {
  const pane = el("div", "ws-term-pane"); pane.hidden = true; $("wsTermHost").append(pane);
  const terminal = new Terminal({ cursorBlink: true, fontSize: 13, lineHeight: 1.2,
    fontFamily: '"Cascadia Code", Consolas, monospace', scrollback: 5000,
    theme: wsTerminalTheme() });
  const tab = { ...session, pane, terminal, cursor: 0, queue: Promise.resolve(), stopped: false, size: "" };
  wsSessions.set(session.id, tab); terminal.open(pane);
  terminal.onData(data => {
    tab.queue = tab.queue.then(() => post(`/api/terminals/${session.id}/input`, { data }))
      .catch(e => wsMessage(e.message));
  });
  // Size is measured from the actual font; no network/CDN fit addon is needed.
  terminal.attachCustomKeyEventHandler(e => {
    if (e.ctrlKey && e.shiftKey && e.code === "KeyC") { navigator.clipboard.writeText(terminal.getSelection()).catch(() => {}); return false; }
    return true;
  });
  tab.observer = new ResizeObserver(() => { if (!pane.hidden && view === "workspace") wsFitTerminal(tab); });
  tab.observer.observe(pane);
  if (!wsActiveTerminal) wsActiveTerminal = session.id;
  wsPollTerminal(tab);
}

function wsFitTerminal(tab) {
  if (tab.pane.hidden || !tab.pane.clientWidth || !tab.pane.clientHeight) return;
  const canvas = document.createElement("canvas"), ctx = canvas.getContext("2d");
  ctx.font = `${tab.terminal.options.fontSize}px ${tab.terminal.options.fontFamily}`;
  const width = Math.ceil(ctx.measureText("W").width);
  const cols = Math.max(20, Math.min(400, Math.floor((tab.pane.clientWidth - 16) / width)));
  const rows = Math.max(4, Math.min(200, Math.floor(tab.pane.clientHeight / Math.ceil(tab.terminal.options.fontSize * 1.2))));
  if (tab.size === `${cols}:${rows}`) return;
  tab.size = `${cols}:${rows}`; tab.terminal.resize(cols, rows);
  post(`/api/terminals/${tab.id}/resize`, { rows, cols }).catch(e => wsMessage(e.message));
}

async function wsPollTerminal(tab) {
  if (tab.stopped) return;
  try {
    const result = await api(`/api/terminals/${tab.id}?cursor=${tab.cursor}`);
    if (tab.stopped) return;
    if (result.truncated) tab.terminal.write("\r\n[Older terminal output was truncated]\r\n");
    if (result.data) tab.terminal.write(result.data);
    tab.cursor = result.cursor;
    if (tab.alive !== result.alive) { tab.alive = result.alive; wsRenderTerminalTabs(); }
    if (!result.alive) {
      tab.terminal.write(`\r\n[Session ended${result.error ? ": " + result.error : ""}]\r\n`); return;
    }
  } catch (e) {
    wsMessage(`Terminal connection: ${e.message}`);
    if (e.message.includes("Terminal not found")) { tab.alive = false; tab.stopped = true; wsRenderTerminalTabs(); return; }
  }
  tab.timer = setTimeout(() => wsPollTerminal(tab), view === "workspace" ? 350 : 1500);
}

function wsSelectTerminal(id, focus = true) {
  wsActiveTerminal = id;
  for (const [key, tab] of wsSessions) tab.pane.hidden = key !== id;
  $("wsTermEmpty").hidden = wsSessions.size > 0;
  wsRenderTerminalTabs();
  const tab = wsSessions.get(id);
  if (tab) requestAnimationFrame(() => { wsFitTerminal(tab); if (focus) tab.terminal.focus();
    wsMessage(`Terminal · ${NAMES[tab.profile] || "PowerShell"} · ${tab.root}${tab.task_id ? " · task " + tab.task_id : ""}`); });
}

function wsRenderTerminalTabs() {
  const host = $("wsTermTabs"); host.replaceChildren();
  $("wsTermEmpty").hidden = wsSessions.size > 0;
  for (const [id, tab] of wsSessions) {
    const wrap = el("span", "ws-termtab"), button = el("button", id === wsActiveTerminal ? "on" : "",
      `${tab.alive ? "●" : "○"} ${NAMES[tab.profile] || "PowerShell"} · ${tab.root.split(/[\\/]/).pop()}`);
    button.title = tab.root; button.onclick = () => wsSelectTerminal(id);
    const close = el("button", null, "×"); close.setAttribute("aria-label", "Close terminal");
    close.onclick = async () => {
      if (tab.alive && !confirm("Close this terminal and stop its session?")) return;
      try {
        if (!tab.stopped) await post(`/api/terminals/${id}/close`);
        tab.stopped = true; clearTimeout(tab.timer); tab.observer.disconnect();
        tab.terminal.dispose(); tab.pane.remove(); wsSessions.delete(id);
        if (wsActiveTerminal === id) wsActiveTerminal = wsSessions.keys().next().value || null;
        wsSelectTerminal(wsActiveTerminal, false);
      } catch (e) { wsMessage(e.message); }
    };
    wrap.append(button, close); host.append(wrap);
  }
}

function initWorkspace() {
  window.addEventListener('nexo-theme-change', () => {
    for (const tab of wsSessions.values()) tab.terminal.options.theme = wsTerminalTheme();
  });
  $("wsDiffToggle").onclick = () => { if (wsSelectedPath) wsOpenDiff(wsSelectedPath).catch(e => wsMessage(e.message)); };
  $("wsFileToggle").onclick = () => { if (wsSelectedPath) wsOpenFile(wsSelectedPath).catch(e => wsMessage(e.message)); };
  $("wsTarget").onchange = async e => {
    if (!e.target.value) return;
    if (!wsCanDiscard()) { e.target.value = wsTarget ? wsTargetValue(wsTarget) : ""; return; }
    await openWorkspaceTarget(wsParseTarget(e.target.value));
  };
  $("wsCode").oninput = wsEditorChanged;
  $("wsCode").onscroll = () => { $("wsLines").scrollTop = $("wsCode").scrollTop; };
  $("wsCode").onkeydown = e => {
    if (e.key === "Tab") { e.preventDefault(); const t = e.target; t.setRangeText("    ", t.selectionStart, t.selectionEnd, "end"); wsEditorChanged(); }
  };
  $("wsSave").onclick = wsSaveFile;
  $("wsReload").onclick = () => { if (wsFile) wsOpenFile(wsFile.path).catch(e => wsMessage(e.message)); };
  $("wsRefresh").onclick = wsLoadTree;
  $("wsNewTerm").onclick = () => newWorkspaceTerminal().catch(e => wsMessage(e.message));
  $("wsVSCode").onclick = async () => {
    if (!wsTarget) { wsMessage("Select a repository or task first"); return; }
    try { await post("/api/workspace/vscode", { ...wsTarget, path: wsFile ? wsFile.path : "" }); wsMessage("Opened in VS Code"); }
    catch (e) { wsMessage(e.message); }
  };
  document.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s" && view === "workspace") { e.preventDefault(); wsSaveFile(); }
    if (e.ctrlKey && e.code === "Backquote") {
      e.preventDefault(); setView("workspace");
      if (wsActiveTerminal) wsSelectTerminal(wsActiveTerminal);
      else newWorkspaceTerminal().catch(err => wsMessage(err.message));
    }
  });
  window.addEventListener("beforeunload", e => { if (wsDirty()) { e.preventDefault(); e.returnValue = ""; } });
  const splitter = $("wsSplit");
  splitter.onpointerdown = e => { splitter.setPointerCapture(e.pointerId); };
  splitter.onpointermove = e => {
    if (!splitter.hasPointerCapture(e.pointerId)) return;
    const rect = $("wsCenter").getBoundingClientRect();
    $("wsCenter").style.setProperty("--terminal-height", `${Math.min(rect.height - 110, Math.max(130, rect.bottom - e.clientY))}px`);
  };
  splitter.onkeydown = e => {
    if (!["ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    const current = $("wsCenter").getBoundingClientRect(), height = $("wsTermHost").parentElement.clientHeight;
    $("wsCenter").style.setProperty("--terminal-height", `${Math.min(current.height - 110, Math.max(130, height + (e.key === "ArrowUp" ? 30 : -30)))}px`);
  };
  wsEditorChanged();
}
