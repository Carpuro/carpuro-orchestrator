/* Docked Advisor chat panel (Part 1: threads, plain-text messages, model picker). */

const CHAT_OPEN_KEY = "nexo.chatOpen";
let chatOpen = false;
let chatThreads = [];
let chatThreadId = null;
let chatMessages = [];
let chatRoles = null;
let chatSending = false;
let chatPending = null;
let chatTick = null;
let chatDraftNew = false;
let chatChoice = { agent: "auto", model: "", effort: "" };
let chatPickerSig = null;

function chatLoadOpen() {
  try { return localStorage.getItem(CHAT_OPEN_KEY) === "1"; }
  catch { return false; }
}

function chatSaveOpen(open) {
  try { localStorage.setItem(CHAT_OPEN_KEY, open ? "1" : "0"); }
  catch {}
}

function chatShowError(msg) {
  const box = $("chatErr");
  if (box) box.textContent = msg || "";
}

function chatAgentName(name) {
  return (typeof NAMES !== "undefined" && NAMES && NAMES[name]) || name;
}

function chatModelShort(m) {
  if (typeof modelLabel === "function") return modelLabel(m);
  return m ? String(m).replace(/^kimi-code\//, "") : "default";
}

function chatAgentDisableReason(name) {
  const info = (typeof agentInfo !== "undefined" && agentInfo) ? agentInfo[name] : null;
  const st = info ? info.state : "";
  if (st === "signed_out") return "signed out";
  if (st === "missing") return "missing";
  const u = (typeof usageData !== "undefined" && usageData && usageData.agents) ? usageData.agents[name] : null;
  if (u && u.level === "limited") return "limited";
  return "";
}

function chatEncodeChoice(agent, model) {
  return (!agent || agent === "auto") ? "auto" : `${agent}::${model || ""}`;
}

function chatDecodeChoice(value) {
  if (!value || value === "auto") return { agent: "auto", model: "" };
  const idx = value.indexOf("::");
  if (idx < 0) return { agent: value, model: "" };
  return { agent: value.slice(0, idx), model: value.slice(idx + 2) };
}

function chatAdvisorSpec() {
  return (typeof rolesCfg !== "undefined" && rolesCfg && rolesCfg.advisor) || (chatRoles && chatRoles.advisor) || null;
}

function chatActiveModelLabel() {
  if (chatChoice.agent === "auto") {
    const adv = chatAdvisorSpec();
    return adv ? `${adv.agent} ${chatModelShort(adv.model)}` : "advisor";
  }
  return `${chatChoice.agent} ${chatModelShort(chatChoice.model)}`;
}

function chatSyncEffort() {
  const effSel = $("chatEffort");
  if (!effSel) return;
  const modelsDict = (typeof models !== "undefined" && models) || {};
  const efforts = chatChoice.agent !== "auto" && modelsDict[chatChoice.agent]
    ? (modelsDict[chatChoice.agent].efforts || [])
    : [];
  if (!efforts.length) {
    effSel.hidden = true;
    effSel.replaceChildren();
    effSel.value = "";
    chatChoice.effort = "";
    return;
  }
  effSel.hidden = false;
  const def = el("option", null, "Default effort");
  def.value = "";
  const opts = [def];
  for (const e of efforts) {
    const o = el("option", null, e);
    o.value = e;
    opts.push(o);
  }
  effSel.replaceChildren(...opts);
  effSel.value = efforts.includes(chatChoice.effort) ? chatChoice.effort : "";
  chatChoice.effort = effSel.value;
}

function refreshChatPicker(force = false) {
  const sel = $("chatModel");
  if (!sel) return;
  const modelsDict = (typeof models !== "undefined" && models) || {};
  const knownAgents = (typeof AGENTS !== "undefined" && Array.isArray(AGENTS) && AGENTS.length)
    ? [...AGENTS.filter(a => modelsDict[a]), ...Object.keys(modelsDict).filter(a => !AGENTS.includes(a))]
    : Object.keys(modelsDict);
  const adv = chatAdvisorSpec();
  const targetVal = chatEncodeChoice(chatChoice.agent, chatChoice.model);
  const sig = JSON.stringify([
    adv,
    targetVal,
    knownAgents.map(a => [a, (modelsDict[a] || {}).models, (modelsDict[a] || {}).efforts, chatAgentDisableReason(a)]),
  ]);
  if (!force && sig === chatPickerSig) return;
  chatPickerSig = sig;

  const autoLabel = adv
    ? `Auto (advisor: ${adv.agent} ${chatModelShort(adv.model)})`
    : "Auto (advisor)";
  const autoOpt = el("option", null, autoLabel);
  autoOpt.value = "auto";
  const children = [autoOpt];

  let foundTarget = targetVal === "auto";
  for (const agentName of knownAgents) {
    const info = modelsDict[agentName] || {};
    const reason = chatAgentDisableReason(agentName);
    const group = el("optgroup");
    group.label = reason ? `${chatAgentName(agentName)} (${reason})` : chatAgentName(agentName);
    if (reason) group.disabled = true;

    const rawModels = (info.models && info.models.length) ? info.models : [""];
    const seenIds = new Set();
    for (const raw of rawModels) {
      const id = typeof raw === "string" ? raw : (raw.id || raw.name || "");
      seenIds.add(id);
      const opt = el("option", null, chatModelShort(id) + (reason ? ` (${reason})` : ""));
      opt.value = chatEncodeChoice(agentName, id);
      if (reason) opt.disabled = true;
      if (opt.value === targetVal) foundTarget = true;
      group.append(opt);
    }
    if (chatChoice.agent === agentName && !seenIds.has(chatChoice.model || "")) {
      const extra = el("option", null, chatModelShort(chatChoice.model) + (reason ? ` (${reason})` : ""));
      extra.value = chatEncodeChoice(agentName, chatChoice.model || "");
      if (reason) extra.disabled = true;
      foundTarget = true;
      group.append(extra);
    }
    children.push(group);
  }

  sel.replaceChildren(...children);
  if (!foundTarget) {
    chatChoice = { agent: "auto", model: "", effort: "" };
    sel.value = "auto";
  } else {
    sel.value = targetVal;
  }
  chatSyncEffort();
}

function chatRenderThreadSelect() {
  const sel = $("chatThreads"), del = $("chatDelete");
  if (!sel) return;
  const opts = [];
  if (!chatThreadId || !chatThreads.length) {
    const draft = el("option", null, "New chat");
    draft.value = "";
    opts.push(draft);
  }
  for (const t of chatThreads) {
    const opt = el("option", null, t.title || "Untitled chat");
    opt.value = t.id;
    opts.push(opt);
  }
  sel.replaceChildren(...opts);
  sel.value = chatThreadId || "";
  if (del) del.hidden = !chatThreadId;
}

function chatRenderMessages() {
  const box = $("chatMessages");
  if (!box) return;
  if (!chatMessages.length && !chatPending) {
    box.replaceChildren(el("div", "chat-empty muted", "Ask Nexo's advisor a question."));
    return;
  }
  const nodes = [];
  for (const m of chatMessages) {
    const row = el("div", "chat-msg " + (m.role === "user" ? "user" : "assistant"));
    row.append(el("div", "chat-bubble", m.text || ""));
    if (m.role === "assistant" && m.agent) {
      const parts = [m.agent, chatModelShort(m.model)];
      if (m.seconds) parts.push(`${m.seconds}s`);
      row.append(el("div", "chat-meta muted", parts.join(" · ")));
    }
    nodes.push(row);
  }
  if (chatPending) {
    const userRow = el("div", "chat-msg user");
    userRow.append(el("div", "chat-bubble", chatPending.userText));
    nodes.push(userRow);
    const secs = Math.max(0, Math.floor((Date.now() - chatPending.startedAt) / 1000));
    const waitRow = el("div", "chat-msg assistant pending");
    const waitBubble = el("div", "chat-bubble", `thinking... (${chatPending.modelName} · ${secs}s)`);
    waitBubble.id = "chatThinking";
    chatPending.bubble = waitBubble;
    waitRow.append(waitBubble);
    nodes.push(waitRow);
  }
  box.replaceChildren(...nodes);
  box.scrollTop = box.scrollHeight;
}

function chatUpdateThinking() {
  if (!chatPending) return;
  const node = chatPending.bubble || $("chatThinking");
  if (!node) return;
  const secs = Math.max(0, Math.floor((Date.now() - chatPending.startedAt) / 1000));
  node.textContent = `thinking... (${chatPending.modelName} · ${secs}s)`;
}

async function chatLoadThreads() {
  chatThreads = await api("/api/chat/threads");
  chatRenderThreadSelect();
}

async function chatSelectThread(id) {
  chatShowError("");
  if (!id) {
    chatNewThread();
    return;
  }
  const data = await api(`/api/chat/threads/${id}`);
  chatDraftNew = false;
  chatThreadId = data.id;
  chatMessages = data.messages || [];
  chatChoice = {
    agent: data.agent || "auto",
    model: data.agent === "auto" ? "" : (data.model || ""),
    effort: data.effort || "",
  };
  refreshChatPicker(true);
  chatRenderThreadSelect();
  chatRenderMessages();
}

function chatNewThread() {
  chatShowError("");
  chatDraftNew = true;
  chatThreadId = null;
  chatMessages = [];
  chatRenderThreadSelect();
  chatRenderMessages();
  const input = $("chatInput");
  if (input && typeof input.focus === "function") input.focus();
}

async function chatDeleteCurrent() {
  if (!chatThreadId || chatSending) return;
  const id = chatThreadId;
  chatShowError("");
  try {
    await post(`/api/chat/threads/${id}/delete`, {});
    chatThreadId = null;
    chatMessages = [];
    await chatLoadThreads();
    if (chatThreads.length) await chatSelectThread(chatThreads[0].id);
    else chatNewThread();
  } catch (e) {
    chatShowError(e.message);
  }
}

async function chatSendMessage() {
  if (chatSending) return;
  const input = $("chatInput"), sendBtn = $("chatSend");
  const text = (input ? input.value : "").trim();
  if (!text) return;

  chatShowError("");
  chatSending = true;
  if (input) { input.value = ""; input.disabled = true; }
  if (sendBtn) sendBtn.disabled = true;

  chatPending = {
    userText: text,
    modelName: chatActiveModelLabel(),
    startedAt: Date.now(),
  };
  chatRenderMessages();
  clearInterval(chatTick);
  chatTick = setInterval(chatUpdateThinking, 1000);

  try {
    const res = await api("/api/chat/send", {
      method: "POST",
      timeout: 130000,
      body: JSON.stringify({
        thread_id: chatThreadId,
        text,
        agent: chatChoice.agent || "auto",
        model: chatChoice.agent === "auto" ? "" : (chatChoice.model || ""),
        effort: chatChoice.effort || "",
      }),
    });
    chatPending = null;
    chatDraftNew = false;
    chatThreadId = res.thread_id;
    await chatLoadThreads();
    await chatSelectThread(res.thread_id);
  } catch (e) {
    chatPending = null;
    chatRenderMessages();
    if (input && !input.value) input.value = text;
    chatShowError(e.message);
  } finally {
    clearInterval(chatTick);
    chatTick = null;
    chatSending = false;
    if (input) {
      input.disabled = false;
      if (chatOpen && typeof input.focus === "function") input.focus();
    }
    if (sendBtn) sendBtn.disabled = false;
  }
}

async function chatBootstrap() {
  const tasks = [];
  if (typeof models !== "undefined" && !Object.keys(models || {}).length) {
    tasks.push(api("/api/models").then(m => { models = m; }).catch(() => {}));
  }
  if (!chatRoles) {
    tasks.push(api("/api/roles").then(r => { chatRoles = r; }).catch(() => {}));
  }
  if (typeof agentInfo !== "undefined" && !Object.keys(agentInfo || {}).length && typeof loadAgents === "function") {
    tasks.push(loadAgents().catch(() => {}));
  }
  if ((typeof usageData === "undefined" || !usageData) && typeof loadUsage === "function") {
    tasks.push(loadUsage().catch(() => {}));
  }
  await Promise.all(tasks);
  refreshChatPicker(true);
  await chatLoadThreads();
  if (!chatThreadId && !chatDraftNew && chatThreads.length) {
    await chatSelectThread(chatThreads[0].id);
  } else {
    chatRenderMessages();
  }
}

function setChatOpen(open) {
  chatOpen = Boolean(open);
  const panel = $("chatPanel"), toggle = $("chatToggle");
  if (panel) panel.hidden = !chatOpen;
  if (toggle) {
    toggle.classList.toggle("on", chatOpen);
    toggle.setAttribute("aria-expanded", String(chatOpen));
  }
  chatSaveOpen(chatOpen);
  if (chatOpen) {
    chatBootstrap().catch(e => chatShowError(e.message));
    const input = $("chatInput");
    if (input && typeof input.focus === "function") input.focus();
  }
}

function initChat() {
  const toggle = $("chatToggle");
  if (toggle) toggle.onclick = () => setChatOpen(!chatOpen);
  const close = $("chatClose");
  if (close) close.onclick = () => setChatOpen(false);
  const fresh = $("chatNew");
  if (fresh) fresh.onclick = () => chatNewThread();
  const del = $("chatDelete");
  if (del) del.onclick = () => chatDeleteCurrent();
  const threads = $("chatThreads");
  if (threads) threads.onchange = () => chatSelectThread(threads.value).catch(e => chatShowError(e.message));
  const modelSel = $("chatModel");
  if (modelSel) modelSel.onchange = () => {
    const parsed = chatDecodeChoice(modelSel.value);
    chatChoice.agent = parsed.agent;
    chatChoice.model = parsed.model;
    chatSyncEffort();
  };
  const effSel = $("chatEffort");
  if (effSel) effSel.onchange = () => { chatChoice.effort = effSel.value || ""; };
  const sendBtn = $("chatSend");
  if (sendBtn) sendBtn.onclick = () => chatSendMessage();
  const input = $("chatInput");
  if (input) input.onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      chatSendMessage();
    }
  };
  if (chatLoadOpen()) setChatOpen(true);
}
