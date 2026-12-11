/* ---------------- start / start-with split button & menu ---------------- */
function antigravityPool(model) {
  const m = String(model || "").toLowerCase();
  if (m.startsWith("gemini-")) return "Gemini";
  if (m.startsWith("claude-") || m.startsWith("gpt-")) return "Claude/GPT";
  return null;
}

function fmtClock(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(11, 16);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

function startContext(overrides) {
  return {
    agents: (overrides && overrides.agents) || (typeof AGENTS !== "undefined" ? AGENTS : []),
    agentInfo: (overrides && overrides.agentInfo) || (typeof agentInfo !== "undefined" ? agentInfo : {}),
    models: (overrides && overrides.models) || (typeof models !== "undefined" ? models : {}),
    usageData: (overrides && overrides.usageData) || (typeof usageData !== "undefined" ? usageData : null),
    board: (overrides && overrides.board) || (typeof board !== "undefined" ? board : null),
    names: (overrides && overrides.names) || (typeof NAMES !== "undefined" ? NAMES : {}),
  };
}

function candidateUsage(agent, model, ctx) {
  const c = startContext(ctx);
  const info = c.agentInfo[agent];
  const state = info ? (info.verifying ? "verifying" : info.state) : "unverified";
  if (state === "missing") {
    return { status: "unavailable", reason: "Not installed", used: null, headroom: null, resetAt: null, resetText: "" };
  }
  if (state === "signed_out") {
    return { status: "unavailable", reason: "Signed out", used: null, headroom: null, resetAt: null, resetText: "" };
  }
  const st = c.usageData && c.usageData.agents ? c.usageData.agents[agent] : null;
  const reservePct = c.usageData && c.usageData.policy && typeof c.usageData.policy.reserve_percent === "number"
    ? c.usageData.policy.reserve_percent : 20;
  const reserveAt = 100 - reservePct;
  if (!st) {
    return { status: "available", reason: "", used: null, headroom: null, resetAt: null, resetText: "" };
  }
  if (st.level === "limited" || st.limited) {
    const until = st.limited && st.limited.until;
    const resetText = fmtClock(until);
    return {
      status: "unavailable",
      reason: "Limit reached" + (resetText ? ` · resets ${resetText}` : ""),
      used: 100, headroom: 0, resetAt: until || null, resetText,
    };
  }
  const pool = agent === "antigravity" ? antigravityPool(model) : null;
  const windows = (st.windows || []).filter(w => !pool || String(w.name || "").startsWith(pool + " "));
  const vals = windows.filter(w => typeof w.used === "number" && Number.isFinite(w.used)).map(w => w.expired ? 0 : w.used);
  const used = vals.length ? Math.round(Math.max(...vals))
    : (pool ? null : (typeof st.used === "number" && Number.isFinite(st.used) ? Math.round(st.used) : null));
  const headroom = used == null ? null : Math.max(0, 100 - used);
  const hotResets = windows
    .filter(w => !w.expired && typeof w.used === "number" && w.used >= reserveAt && w.resets_at)
    .map(w => w.resets_at)
    .sort();
  const resetAt = hotResets.length ? hotResets[hotResets.length - 1] : null;
  const resetText = fmtClock(resetAt);
  if (used != null && used >= 100) {
    return {
      status: "unavailable",
      reason: "Quota exhausted" + (resetText ? ` · resets ${resetText}` : ""),
      used, headroom: 0, resetAt, resetText,
    };
  }
  if (used != null && used >= reserveAt) {
    return {
      status: "reserve",
      reason: `In reserve (${used}%${resetText ? `, resets ${resetText}` : ""})`,
      used, headroom, resetAt, resetText,
    };
  }
  return { status: "available", reason: "", used, headroom, resetAt: null, resetText: "" };
}

function startCandidates(role, ctx) {
  const c = startContext(ctx);
  const names = c.agents.length ? c.agents : Object.keys(c.models || {});
  const sbList = (c.board && c.board[role]) || [];
  const fmtModel = typeof modelLabel === "function" ? modelLabel : (m => m ? m.replace(/^kimi-code\//, "") : "default");
  const out = [];
  for (const agent of names) {
    const listed = (c.models && c.models[agent] && c.models[agent].models) || [];
    const seen = new Set();
    const modelList = ["", ...listed].filter(m => {
      const k = m || "";
      if (seen.has(k)) return false;
      seen.add(k);
      return true;
    });
    for (const model of modelList) {
      const key = `${agent}:${model || "default"}`;
      const sb = sbList.find(r => r.candidate === key);
      const u = candidateUsage(agent, model, c);
      const display = c.names[agent] || agent;
      out.push({
        agent,
        model,
        key,
        label: model ? `${display} · ${fmtModel(model)}` : display,
        shortLabel: model ? `${display} · ${fmtModel(model)}` : display,
        status: u.status,
        reason: u.reason,
        used: u.used,
        headroom: u.headroom,
        resetAt: u.resetAt,
        resetText: u.resetText,
        score: sb && typeof sb.score === "number" ? sb.score : null,
        samples: sb ? (sb.n || 0) : 0,
        recommended: Boolean(sb && sb.recommended),
      });
    }
  }
  return out;
}

function rankCandidates(list, preferAgentNot = null) {
  return [...list].sort((a, b) => {
    if (preferAgentNot) {
      const aDiff = a.agent !== preferAgentNot ? 1 : 0;
      const bDiff = b.agent !== preferAgentNot ? 1 : 0;
      if (aDiff !== bDiff) return bDiff - aDiff;
    }
    const aScored = a.score != null ? 1 : 0;
    const bScored = b.score != null ? 1 : 0;
    if (aScored !== bScored) return bScored - aScored;
    if (aScored && bScored && a.score !== b.score) return b.score - a.score;
    if (aScored && bScored && a.samples !== b.samples) return b.samples - a.samples;
    const aRoom = a.headroom != null ? a.headroom : 50;
    const bRoom = b.headroom != null ? b.headroom : 50;
    if (aRoom !== bRoom) return bRoom - aRoom;
    const aDef = a.model === "" ? 1 : 0;
    const bDef = b.model === "" ? 1 : 0;
    if (aDef !== bDef) return bDef - aDef;
    return a.label.localeCompare(b.label);
  });
}

function samePair(a, b) {
  if (!a || !b) return false;
  return a.agent === b.agent && (a.model || "") === (b.model || "");
}

function pickDefaultReviewer(task, worker, reviewerCandidates, ctx) {
  const candidates = reviewerCandidates || [];
  if (!worker) return null;
  if (task && !task.reviewer) return null;
  const taskRev = task && task.reviewer ? { agent: task.reviewer, model: task.reviewer_model || "" } : null;
  if (taskRev && !samePair(taskRev, worker)) {
    const match = candidates.find(c => samePair(c, taskRev));
    if (match && match.status === "available") return match;
    if (!match && ctx) {
      const u = candidateUsage(taskRev.agent, taskRev.model, ctx);
      if (u.status === "available") {
        const display = (ctx.names && ctx.names[taskRev.agent]) || taskRev.agent;
        return {
          ...taskRev, ...u,
          key: `${taskRev.agent}:${taskRev.model || "default"}`,
          label: taskRev.model ? `${display} · ${taskRev.model}` : display,
          shortLabel: taskRev.model ? `${display} · ${taskRev.model}` : display,
        };
      }
    }
  }
  const avail = candidates.filter(c => c.status === "available" && !samePair(c, worker));
  if (avail.length) return rankCandidates(avail, worker.agent)[0];
  const res = candidates.filter(c => c.status === "reserve" && !samePair(c, worker));
  if (res.length) return rankCandidates(res, worker.agent)[0];
  return null;
}

function reviewerOverrides(task, reviewer) {
  if (!task || !task.reviewer) return {};
  const taskRev = { agent: task.reviewer, model: task.reviewer_model || "" };
  if (samePair(reviewer, taskRev)) return {};
  return {
    reviewer: reviewer ? reviewer.agent : "",
    reviewer_model: reviewer ? (reviewer.model || "") : "",
  };
}

function suggestStart(task, ctx) {
  const c = startContext(ctx);
  const workers = startCandidates("worker", c);
  const reviewers = startCandidates("reviewer", c);
  const defAgent = task && task.agent;
  const defModel = (task && task.model) || "";
  const defDisplay = c.names[defAgent] || defAgent || "Default";
  let defCand = workers.find(w => w.agent === defAgent && (w.model || "") === defModel);
  if (!defCand && defAgent) {
    const u = candidateUsage(defAgent, defModel, c);
    defCand = {
      agent: defAgent, model: defModel, key: `${defAgent}:${defModel || "default"}`,
      label: defModel ? `${defDisplay} · ${defModel}` : defDisplay,
      shortLabel: defModel ? `${defDisplay} · ${defModel}` : defDisplay,
      ...u, score: null, samples: 0, recommended: false,
    };
  }
  if (!defCand || defCand.status === "available") {
    const worker = defCand || rankCandidates(workers.filter(w => w.status === "available"))[0] || null;
    const reviewer = pickDefaultReviewer(task, worker, reviewers, c);
    const overrides = reviewerOverrides(task, reviewer);
    const baseTip = worker ? `Start now with ${worker.label}` : "Start now";
    const tooltip = "reviewer" in overrides
      ? `${baseTip} (${reviewer ? `reviewer: ${reviewer.label}` : "no reviewer"})`
      : baseTip;
    return {
      canRunDefault: true,
      defaultCandidate: defCand || null,
      worker,
      reviewer,
      reason: "",
      buttonLabel: "Start",
      tooltip,
      disabled: false,
      overrides,
    };
  }
  const reason = `${defCand.label}: ${defCand.reason}`;
  const available = rankCandidates(workers.filter(w => w.status === "available"));
  if (available.length) {
    const best = available[0];
    const reviewer = pickDefaultReviewer(task, best, reviewers, c);
    const overrides = { agent: best.agent, model: best.model || "", ...reviewerOverrides(task, reviewer) };
    return {
      canRunDefault: false,
      defaultCandidate: defCand,
      worker: best,
      reviewer,
      reason,
      buttonLabel: `Start with ${best.shortLabel}`,
      tooltip: `${reason} — click to start with ${best.label}`,
      disabled: false,
      overrides,
    };
  }
  if (defCand.status === "reserve") {
    const reviewer = pickDefaultReviewer(task, defCand, reviewers, c);
    const overrides = reviewerOverrides(task, reviewer);
    return {
      canRunDefault: false,
      defaultCandidate: defCand,
      worker: defCand,
      reviewer,
      reason,
      buttonLabel: "Start (reserve)",
      tooltip: `${reason} — no other agents available; click to start anyway`,
      disabled: false,
      overrides,
    };
  }
  const reserve = rankCandidates(workers.filter(w => w.status === "reserve"));
  if (reserve.length) {
    const best = reserve[0];
    const reviewer = pickDefaultReviewer(task, best, reviewers, c);
    const overrides = { agent: best.agent, model: best.model || "", ...reviewerOverrides(task, reviewer) };
    return {
      canRunDefault: false,
      defaultCandidate: defCand,
      worker: best,
      reviewer,
      reason,
      buttonLabel: `Start with ${best.shortLabel}`,
      tooltip: `${reason} — click to start with ${best.label} (in reserve)`,
      disabled: false,
      overrides,
    };
  }
  return {
    canRunDefault: false,
    defaultCandidate: defCand,
    worker: null,
    reviewer: null,
    reason,
    buttonLabel: "Start",
    tooltip: `${reason} — no agents available`,
    disabled: true,
    overrides: {},
  };
}

let activeStartMenu = null;
let activeStartConfirm = null;
function closeStartMenu() {
  if (!activeStartMenu) return;
  const { node, cleanup } = activeStartMenu;
  activeStartMenu = null;
  if (cleanup) cleanup();
  if (node && node.remove) node.remove();
}

function confirmParallelLimit(message) {
  return new Promise(resolve => {
    const dialog = el("dialog", "start-confirm-dlg");
    const box = el("div", "decide");
    box.append(el("p", null, message));
    const row = el("div", "row");
    const cancel = el("button", "btn", "Cancel"); cancel.type = "button";
    const accept = el("button", "btn primary", "Start anyway"); accept.type = "button";
    let ok = false;
    accept.onclick = e => { if (e && e.stopPropagation) e.stopPropagation(); ok = true; dialog.close(); };
    cancel.onclick = e => { if (e && e.stopPropagation) e.stopPropagation(); dialog.close(); };
    dialog.onclose = () => {
      if (activeStartConfirm === dialog) activeStartConfirm = null;
      dialog.remove();
      resolve(ok);
    };
    row.append(cancel, accept);
    box.append(row);
    dialog.append(box);
    document.body.append(dialog);
    activeStartConfirm = dialog;
    dialog.showModal();
  });
}

async function startTaskNow(task, payload = {}, opts = {}) {
  try {
    await post(`/api/tasks/${task.id}/start`, payload);
  } catch (e) {
    if (e && (e.status === 409 || (e.data && e.data.code === "parallel_limit"))) {
      const confirmed = await confirmParallelLimit(e.message || "Parallel limit reached · start anyway?");
      if (!confirmed) return false;
      await post(`/api/tasks/${task.id}/start`, { ...payload, force: true });
    } else {
      throw e;
    }
  }
  closeStartMenu();
  if (typeof loadObjectiveData === "function") await loadObjectiveData().catch(() => {});
  if (typeof refresh === "function") await refresh();
  if (opts.onStarted) opts.onStarted();
  return true;
}

function candidateBadgeText(cand) {
  if (cand.status === "unavailable") return cand.reason;
  const parts = [];
  if (cand.status === "reserve") {
    parts.push(`⚠ ${cand.used}%${cand.resetText ? ` · resets ${cand.resetText}` : ""}`);
  } else if (cand.used != null) {
    parts.push(`${cand.used}%`);
  }
  if (cand.score != null) parts.push(`★ ${Math.round(cand.score)}`);
  return parts.join(" · ") || "available";
}

function openStartMenu(task, anchor, opts = {}) {
  if (activeStartMenu && activeStartMenu.taskId === task.id && activeStartMenu.anchor === anchor) {
    closeStartMenu();
    return;
  }
  closeStartMenu();
  const ctx = startContext(opts.ctx);
  const workers = startCandidates("worker", ctx);
  const reviewers = startCandidates("reviewer", ctx);
  const suggestion = suggestStart(task, ctx);
  let chosenWorker = suggestion.worker || workers.find(w => w.status !== "unavailable") || null;
  let chosenReviewer = suggestion.reviewer;
  let chosenEffort = (task.options && task.options.effort) || "";

  const pop = el("div", "start-popover");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "Start with agent and reviewer");

  const render = () => {
    pop.replaceChildren();
    const head = el("div", "start-pop-head");
    head.append(el("b", null, "Start with…"));
    const close = el("button", "btn sm ghost", "✕"); close.type = "button"; close.setAttribute("aria-label", "Close");
    close.onclick = closeStartMenu;
    head.append(close);
    pop.append(head);

    if (suggestion.reason) {
      pop.append(el("div", "start-pop-note", suggestion.reason));
    }

    const wSec = el("div", "start-pop-sec");
    wSec.append(el("div", "start-pop-lbl", "Worker"));
    const wList = el("div", "start-pop-list");
    for (const cand of workers) {
      const on = samePair(chosenWorker, cand);
      const btn = el("button", "start-opt" + (on ? " on" : "") + (cand.status === "reserve" ? " warn" : "") + (cand.status === "unavailable" ? " disabled" : ""));
      btn.type = "button";
      btn.disabled = cand.status === "unavailable";
      btn.dataset.agent = cand.agent;
      btn.dataset.model = cand.model || "";
      const left = el("span", "start-opt-name");
      if (typeof logo === "function") left.append(logo(cand.agent, "sm"));
      left.append(el("span", null, cand.label));
      const right = el("span", "start-opt-meta " + cand.status, candidateBadgeText(cand));
      btn.append(left, right);
      if (cand.reason) btn.title = cand.reason;
      btn.onclick = () => {
        chosenWorker = cand;
        const efforts = (ctx.models[cand.agent] && ctx.models[cand.agent].efforts) || [];
        if (chosenEffort && !efforts.includes(chosenEffort)) chosenEffort = "";
        if (chosenReviewer && samePair(chosenReviewer, chosenWorker)) {
          chosenReviewer = pickDefaultReviewer({ reviewer: chosenReviewer.agent, reviewer_model: chosenReviewer.model }, chosenWorker, reviewers);
        }
        render();
      };
      wList.append(btn);
    }
    wSec.append(wList);
    pop.append(wSec);

    const efforts = chosenWorker && ctx.models[chosenWorker.agent] ? (ctx.models[chosenWorker.agent].efforts || []) : [];
    if (efforts.length) {
      const eSec = el("div", "start-pop-effort");
      eSec.append(el("label", null, "Effort"));
      const sel = el("select");
      sel.append(new Option("Default", ""));
      for (const ef of efforts) sel.append(new Option(ef, ef));
      sel.value = efforts.includes(chosenEffort) ? chosenEffort : "";
      sel.onchange = () => { chosenEffort = sel.value; };
      eSec.append(sel);
      pop.append(eSec);
    }

    const rSec = el("div", "start-pop-sec");
    rSec.append(el("div", "start-pop-lbl", "Reviewer"));
    const rList = el("div", "start-pop-list");
    const noneBtn = el("button", "start-opt" + (!chosenReviewer ? " on" : ""));
    noneBtn.type = "button";
    noneBtn.append(el("span", "start-opt-name", "No reviewer"), el("span", "start-opt-meta", "you review the diff"));
    noneBtn.onclick = () => { chosenReviewer = null; render(); };
    rList.append(noneBtn);
    for (const cand of reviewers) {
      const on = samePair(chosenReviewer, cand);
      const isSame = samePair(chosenWorker, cand);
      const btn = el("button", "start-opt" + (on ? " on" : "") + (cand.status === "reserve" ? " warn" : "") + (cand.status === "unavailable" ? " disabled" : ""));
      btn.type = "button";
      btn.disabled = cand.status === "unavailable";
      btn.dataset.agent = cand.agent;
      btn.dataset.model = cand.model || "";
      const left = el("span", "start-opt-name");
      if (typeof logo === "function") left.append(logo(cand.agent, "sm"));
      left.append(el("span", null, cand.label + (isSame ? " (same as worker)" : "")));
      const right = el("span", "start-opt-meta " + cand.status, candidateBadgeText(cand));
      btn.append(left, right);
      if (cand.reason) btn.title = cand.reason;
      btn.onclick = () => { chosenReviewer = cand; render(); };
      rList.append(btn);
    }
    rSec.append(rList);
    pop.append(rSec);

    const err = el("div", "err");
    const foot = el("div", "start-pop-foot");
    const go = el("button", "btn sm primary", chosenWorker ? `▶ Start with ${chosenWorker.shortLabel}` : "▶ Start");
    go.type = "button";
    go.disabled = !chosenWorker;
    go.onclick = async () => {
      go.disabled = true; err.textContent = "";
      const payload = {
        agent: chosenWorker.agent,
        model: chosenWorker.model || "",
        reviewer: chosenReviewer ? chosenReviewer.agent : "",
        reviewer_model: chosenReviewer ? (chosenReviewer.model || "") : "",
      };
      if (chosenEffort) payload.effort = chosenEffort;
      try {
        if (!(await startTaskNow(task, payload, opts))) go.disabled = !chosenWorker;
      } catch (e) {
        err.textContent = e.message;
        go.disabled = !chosenWorker;
      }
    };
    foot.append(err, go);
    pop.append(foot);
  };

  render();
  document.body.append(pop);
  if (anchor && typeof anchor.getBoundingClientRect === "function") {
    const r = anchor.getBoundingClientRect();
    const w = Math.min(340, window.innerWidth - 16);
    pop.style.width = w + "px";
    const left = Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w));
    const spaceBelow = window.innerHeight - r.bottom - 12;
    if (spaceBelow >= 260 || spaceBelow >= r.top) {
      pop.style.top = Math.min(window.innerHeight - 100, r.bottom + 4) + "px";
      pop.style.maxHeight = Math.max(200, window.innerHeight - r.bottom - 16) + "px";
    } else {
      pop.style.bottom = (window.innerHeight - r.top + 4) + "px";
      pop.style.maxHeight = Math.max(200, r.top - 16) + "px";
    }
    pop.style.left = left + "px";
  }
  const onDocClick = e => {
    if (activeStartConfirm) return;
    if (e && e.target && typeof e.target.closest === "function" && e.target.closest(".start-confirm-dlg")) return;
    if (!pop.contains(e.target) && (!anchor || !anchor.contains(e.target))) closeStartMenu();
  };
  const onKey = e => {
    if (activeStartConfirm) return;
    if (e.key === "Escape") closeStartMenu();
  };
  setTimeout(() => {
    document.addEventListener("click", onDocClick);
    document.addEventListener("keydown", onKey);
  }, 0);
  activeStartMenu = {
    taskId: task.id,
    anchor,
    node: pop,
    cleanup: () => {
      document.removeEventListener("click", onDocClick);
      document.removeEventListener("keydown", onKey);
    },
  };
}

function startSplitButton(task, opts = {}) {
  const suggestion = suggestStart(task, opts.ctx);
  const wrap = el("span", "split-start");
  const primaryCls = opts.primary ? " primary" : "";
  const sizeCls = opts.size === "md" ? "" : " sm";
  const main = el("button", `btn${sizeCls}${primaryCls} split-start-main`, `▶ ${suggestion.buttonLabel}`);
  main.type = "button";
  main.title = suggestion.tooltip;
  main.disabled = suggestion.disabled;
  main.onclick = async e => {
    if (e && e.stopPropagation) e.stopPropagation();
    main.disabled = true;
    try {
      if (!(await startTaskNow(task, suggestion.overrides, opts))) main.disabled = suggestion.disabled;
    } catch (err) {
      if (typeof toast === "function") toast(err.message);
      main.disabled = suggestion.disabled;
    }
  };
  const toggle = el("button", `btn${sizeCls}${primaryCls} split-start-toggle`, "▾");
  toggle.type = "button";
  toggle.title = "Start with another agent or reviewer";
  toggle.setAttribute("aria-label", "Start with another agent or reviewer");
  toggle.setAttribute("aria-haspopup", "dialog");
  toggle.onclick = e => {
    if (e && e.stopPropagation) e.stopPropagation();
    openStartMenu(task, toggle, opts);
  };
  wrap.append(main, toggle);
  return wrap;
}
