/* ---------------- view switching ---------------- */
function setView(v) {
  if (v !== "agents") restoreAgentSetup();
  view = v;
  $("tasksView").hidden = v !== "tasks"; $("modelsView").hidden = v !== "models"; $("contextView").hidden = v !== "context";
  $("connView").hidden = v !== "connections";
  $("workspaceView").hidden = v !== "workspace";
  $("agentsView").hidden = v !== "agents";
  document.body.classList.toggle("workspace-open", v === "workspace");
  document.body.classList.toggle("agents-open", v === "agents");
  renderNavigationTitle(v);
  $("appMenu").open = false;
  for (const [id, name] of [["navTasks", "tasks"], ["navAgents", "agents"], ["navWorkspace", "workspace"], ["navModels", "models"], ["navContext", "context"], ["navConn", "connections"]]) $(id).classList.toggle("on", v === name);
  if (["tasks", "workspace", "agents", "context", "models", "connections"].includes(v) && location.hash.slice(1).split("/")[0] !== v) history.replaceState(null, "", "#" + v);
  if (v === "agents") loadAgentLibrary().catch(e => toast(e.message));
  if (v === "workspace") loadWorkspace().catch(e => toast(e.message));
  if (v === "connections") loadConnections();
  if (v === "models") loadBoard();
  if (v === "context") loadContext();
}
$("navTasks").onclick = () => setView("tasks");
$("navAgents").onclick = () => setView("agents");
$("navModels").onclick = () => setView("models");
$("navContext").onclick = () => setView("context");
$("navConn").onclick = () => setView("connections");
$("navWorkspace").onclick = $("workspaceShortcut").onclick = () => setView("workspace");
$("menuNewTask").onclick = () => { $("appMenu").open = false; openComposer(); };
$("menuAddAgent").onclick = () => { $("appMenu").open = false; openAddAgent(); };
$("menuTerminal").onclick = () => { setView("workspace"); newWorkspaceTerminal().catch(e => toast(e.message)); };
$("menuSearch").oninput = e => {
  const query = e.target.value.toLowerCase();
  filterNavigation(query);
};
$("appMenu").addEventListener("toggle", () => {
  if (!$("appMenu").open) return;
  $("menuSearch").value = "";
  filterNavigation("");
  $("menuSearch").focus();
});
document.addEventListener("click", e => { if (!$("appMenu").contains(e.target)) $("appMenu").open = false; });
document.addEventListener("keydown", e => { if (e.key === "Escape") $("appMenu").open = false; });
$("newBtn").onclick = openComposer;
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() === "n" && !e.ctrlKey && !e.metaKey && !e.altKey && !document.querySelector("dialog[open]")
      && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) { e.preventDefault(); openComposer(); }
});

initComposer();
initWorkspace();
initInterface();
if (typeof initChat === "function") initChat();
initContextCanvas();
loadCatalog();
// Direct links: #agents, #workspace … and #agents/<name> to open one agent.
const LINKABLE_VIEWS = ["tasks", "workspace", "agents", "context", "models", "connections"];
function openFromHash() {
  const [v, item, ...rest] = decodeURIComponent(location.hash.slice(1)).split("/");
  if (v === "work" && item) {  // #work/<id>[/<file>] opens one worker's panel, optionally with a file expanded
    setView("tasks");
    loadWorkBoard().then(() => {
      const w = workItems.find(x => x.id.startsWith(item)); if (!w) return;
      if (rest.length) (workExpanded[w.id] || (workExpanded[w.id] = new Set())).add(rest.join("/"));
      openWorkItem(w.id);
    }).catch(() => {});
    return;
  }
  if (!LINKABLE_VIEWS.includes(v)) return;
  if (v === "agents" && item) { librarySelected = item; libraryTab = "account"; }
  if (v !== view || item) setView(v);
}
openFromHash();
window.addEventListener("hashchange", openFromHash);
api("/api/models").then(m => models = m).catch(() => {});
api("/api/scoreboard").then(b => board = b).catch(() => {});
refresh();
setInterval(refresh, 3000);
setInterval(() => { if (!document.hidden) loadUsage().catch(() => {}); }, 60000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { refresh(); loadUsage().catch(() => {}); }
});
