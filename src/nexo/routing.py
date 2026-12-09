"""Automatic agent routing: pick the agent/model for a role when a task starts.

`route()` is a pure function (no IO): it ranks candidates from the scoreboard,
quota levels and relative costs, and explains its choice in one sentence.
`resolve()` and `preview()` gather the live data and call it.

Scoring (higher wins), per candidate agent:model:
- quality:  scoreboard score for the task's kind (ui, backend, tests, refactor,
            git), else the role's overall score; 0.5 when it has < MIN_SAMPLES
- quota:    limited/signed out -> never chosen; reserve x0.5; conserve x0.8
- value:    quality x cost^k. Small tasks use k=-1 (cheapest good model),
            medium k=-0.5, large or git/merge/queue work k=+0.3 (stronger);
            each escalation (a failed or CHANGES round) adds +0.8 and
            penalises the candidate that just failed
- reviewer: never the worker's agent+model; another agent is preferred
When no candidate has enough results, the role preference is used.
"""

from __future__ import annotations

import math
import re

MIN_SAMPLES = 3
KINDS = ("ui", "backend", "tests", "refactor", "git")
KIND_HINTS = {
    "git": r"\b(git|merge|merges|merging|rebase|conflicts?|branch(es)?|worktrees?|queue|queueing|gitops|mergeflow)\b",
    "ui": r"(\b(ui|ux|dashboard|css|html|button|layout|frontend|header|dialog|view|page|composer)\b|\.(js|css|html)\b)",
    "tests": r"\b(tests?|pytest|coverage|fixtures?|pruebas?)\b",
    "refactor": r"\b(refactor\w*|rename|clean ?up|simplif\w*|split|reorganiz\w*|extract)\b",
    "backend": r"(\b(api|server|endpoint|database|sqlite|backend|cli|graph)\b|\.py\b)",
}
RISKY = re.compile(r"\b(merge|rebase|conflicts?|queue|gitops|mergeflow|queueing|_queue_tick)\b", re.IGNORECASE)
CHEAP = re.compile(r"(haiku|mini|flash|lite|nano|small|fast|-low\b|low$)", re.IGNORECASE)
STRONG = re.compile(r"(opus|fable|ultra|xhigh|-max\b|-high\b|high$|\bpro\b)", re.IGNORECASE)
LEVEL_FACTOR = {"ok": 1.0, "unknown": 0.9, "conserve": 0.8, "reserve": 0.5}
BLOCKED = {"limited", "unavailable"}
SIZE_EXPONENT = {"S": -1.0, "M": -0.5, "L": 0.3}
EFFORT_FOR = {"S": "low", "M": "medium", "L": "high"}
EFFORT_LADDER = ("minimal", "low", "medium", "high", "xhigh", "max")


def classify(text: str) -> str:
    """The task's kind, from its spec/manifest text."""
    low = (text or "").lower()
    counts = {kind: len(re.findall(rx, low)) for kind, rx in KIND_HINTS.items()}
    best = max(KINDS, key=lambda k: counts[k])
    return best if counts[best] else "backend"


def size_of(text: str, estimate: str | None = None) -> str:
    if estimate in ("S", "M", "L"):
        return estimate
    words = len((text or "").split())
    return "S" if words <= 60 else "L" if words > 300 else "M"


def model_cost(model: str | None) -> float:
    """Relative cost/strength tier when no measured cost is known: 1 cheap, 2 default, 3 strong."""
    name = model or ""
    if CHEAP.search(name):
        return 1.0
    if STRONG.search(name):
        return 3.0
    return 2.0


def key(agent: str, model: str | None) -> str:
    return f"{agent}:{model or 'default'}"


def _split(candidate: str) -> tuple[str, str]:
    agent, _, model = candidate.partition(":")
    return agent, "" if model in ("", "default") else model


def _level(usage: dict, agent: str, model: str) -> str:
    entry = usage.get(key(agent, model), usage.get(agent, "unknown"))
    return (entry.get("level") if isinstance(entry, dict) else entry) or "unknown"


def _cost_info(costs: dict, candidate: str) -> tuple[float, list[str]]:
    value = costs.get(candidate)
    if isinstance(value, dict):
        return float(value.get("cost") or model_cost(_split(candidate)[1])), list(value.get("efforts") or [])
    if value is None:
        return model_cost(_split(candidate)[1]), []
    return float(value), []


def _quality(scoreboard: dict, role: str, kind: str, candidate: str) -> tuple[float | None, str]:
    if role not in ("worker", "reviewer"):
        return None, "speed first"
    for rows, label in (((scoreboard.get("by_kind") or {}).get(role, {}).get(kind, []), kind),
                        (scoreboard.get(role) or [], "all tasks")):
        for row in rows:
            if row.get("candidate") == candidate and row.get("n", 0) >= MIN_SAMPLES:
                return row["score"] / 100.0, f"{row['score']:.0f}% on {label} (n={row['n']})"
    return None, "no history yet"


def _label(agent: str, model: str) -> str:
    from .agents import DISPLAY_NAMES

    return f"{DISPLAY_NAMES.get(agent, agent)} · {model or 'default'}"


def _effort(size: str, escalate: int, efforts: list[str], pref: dict | None, agent: str, model: str) -> str:
    if pref and escalate == 0 and (pref.get("agent"), pref.get("model") or "") == (agent, model) and pref.get("effort"):
        return pref["effort"]
    if not efforts:
        return ""
    want = EFFORT_FOR[size]
    if escalate:
        i = EFFORT_LADDER.index(want) + escalate
        want = EFFORT_LADDER[min(i, len(EFFORT_LADDER) - 1)]
    if want in efforts:
        return want
    order = [e for e in EFFORT_LADDER if e in efforts]
    below = [e for e in order if EFFORT_LADDER.index(e) <= EFFORT_LADDER.index(want)]
    return below[-1] if below else ""


def route(task: dict, role: str, scoreboard: dict, usage: dict, costs: dict, exclude=(), *,
          preference: dict | None = None) -> dict:
    """Choose {agent, model, effort, reason, alternatives} for one role of one task.

    task:       {"text", "estimate"?, "kind"?, "escalate"? (failed rounds so far),
                 "current"? {agent, model} (the profile that just failed),
                 "worker"? {agent, model} (the reviewer must differ from it)}
    scoreboard: insights.scoreboard() shape, with optional "by_kind"
    usage:      {"agent" or "agent:model": level or {"level": ...}}; level is
                ok | conserve | reserve | limited | unavailable | unknown
    costs:      {"agent:model": cost or {"cost", "efforts"}}; its keys are the candidates
    exclude:    agent/model pairs that must not be chosen
    preference: the role's saved {agent, model, effort} (used with too little data)
    """
    text = task.get("text") or ""
    kind = task.get("kind") or classify(text)
    risky = kind == "git" or bool(RISKY.search(text))
    size = "S" if role == "advisor" else size_of(text, task.get("estimate"))
    escalate = int(task.get("escalate") or 0)
    exponent = SIZE_EXPONENT[size]
    if risky and role != "advisor":
        exponent = max(exponent, SIZE_EXPONENT["L"])
    exponent += 0.8 * escalate
    blocked = {(a, m or "") for a, m in exclude}
    worker = task.get("worker") or {}
    if role == "reviewer" and worker.get("agent"):
        blocked.add((worker["agent"], worker.get("model") or ""))
    current = task.get("current") or {}
    pref = preference or {}
    pref_pair = (pref.get("agent"), pref.get("model") or "") if pref.get("agent") else None

    universe = list(costs)
    if pref_pair and key(*pref_pair) not in costs:
        universe.append(key(*pref_pair))
    rows, skipped = [], []
    for candidate in dict.fromkeys(universe):
        agent, model = _split(candidate)
        level = _level(usage, agent, model)
        if (agent, model) in blocked:
            continue
        if level in BLOCKED:
            skipped.append(f"{_label(agent, model)} ({'limit reached' if level == 'limited' else 'not available'})")
            continue
        cost, efforts = _cost_info(costs, candidate)
        quality, quality_text = _quality(scoreboard, role, kind, candidate)
        score = (quality if quality is not None else 0.5) * LEVEL_FACTOR.get(level, 0.9) * math.pow(cost, exponent)
        if (agent, model) == pref_pair:
            score *= 1.05  # ties go to the owner's preference
        if escalate and (agent, model) == (current.get("agent"), current.get("model") or ""):
            score *= 0.7
        if role == "reviewer" and agent == worker.get("agent"):
            score *= 0.8  # another agent catches different mistakes
        rows.append({"agent": agent, "model": model, "score": round(score, 4), "level": level, "cost": cost,
                     "quality": quality, "quality_text": quality_text, "efforts": efforts})

    def finish(choice: dict, reason: str) -> dict:
        alternatives = [{k: r[k] for k in ("agent", "model", "score", "level", "quality_text")}
                        for r in rows if r is not choice][:5]
        if skipped:
            reason += "; skipped " + ", ".join(skipped[:3])
        return {"agent": choice["agent"], "model": choice["model"],
                "effort": _effort(size, escalate, choice.get("efforts") or [], pref, choice["agent"], choice["model"]),
                "reason": reason, "alternatives": alternatives, "kind": kind, "size": size, "available": True}

    if not rows:
        reason = "no candidate available" + ("; skipped " + ", ".join(skipped[:3]) if skipped else "")
        return {"agent": pref.get("agent"), "model": pref.get("model") or "", "effort": pref.get("effort") or "",
                "reason": reason + "; kept the role preference", "alternatives": [], "kind": kind,
                "size": size, "available": False}
    rows.sort(key=lambda r: (r["score"], -r["cost"] if exponent < 0 else r["cost"]), reverse=True)
    pref_row = next((r for r in rows if (r["agent"], r["model"]) == pref_pair), None)
    if role != "advisor" and not escalate and pref_row and all(r["quality"] is None for r in rows):
        return finish(pref_row, f"{size} {kind} task; too little history (<{MIN_SAMPLES} results) to compare, "
                                f"so using the {role} preference; quota {pref_row['level']}")
    best = rows[0]
    cheapest = min(r["cost"] for r in rows)
    parts = [f"{size} {kind} task" + (" touching git/merge/queue code" if risky and kind != "git" else "")]
    if escalate:
        parts.append(f"escalated after {escalate} failed round{'s' if escalate > 1 else ''}")
    parts.append(f"quality {best['quality_text']}")
    if best["cost"] == cheapest and exponent < 0:
        parts.append("cheapest good option")
    elif best["cost"] > cheapest:
        parts.append("stronger model")
    parts.append(f"quota {best['level']}")
    return finish(best, "; ".join(parts))


# ------------------------------------------------------------------ live data

def costs_for(role_cfg: dict) -> dict:
    """Candidate universe: every usable agent with each listed model (plus its default)."""
    from . import agents

    out = {}
    for name in agents.names():
        try:
            agent = agents.get(name)
            models = agent.models() or []
        except Exception:
            continue
        for model in ["", *models]:
            out[key(name, model)] = {"cost": model_cost(model), "efforts": list(agent.efforts)}
    for entry in [role_cfg, *role_cfg.get("fallback", [])]:
        if entry.get("agent") and key(entry["agent"], entry.get("model")) not in out:
            try:
                efforts = list(agents.get(entry["agent"]).efforts)
            except ValueError:
                continue
            out[key(entry["agent"], entry.get("model"))] = {"cost": model_cost(entry.get("model")), "efforts": efforts}
    return out


def usage_levels(costs: dict) -> dict:
    """Quota level per agent (and per Antigravity pool); signed-out agents are unavailable."""
    from . import availability, usage

    snap = availability.snapshot()
    out = {}
    for candidate in costs:
        agent, model = _split(candidate)
        entry = snap.get(agent)
        if entry is not None and entry.get("state") in ("missing", "signed_out"):
            out[candidate] = "unavailable"
            continue
        pool_key = (agent, usage.antigravity_pool(model) if agent == "antigravity" else None)
        if pool_key not in out:
            try:
                out[pool_key] = usage.status(agent, model=model or None)["level"]
            except Exception:
                out[pool_key] = "unknown"
        out[candidate] = out[pool_key]
    return {k: v for k, v in out.items() if isinstance(k, str)}


def live(role: str, task: dict, exclude=()) -> dict:
    from . import insights, roles

    cfg = roles.load()[role]
    costs = costs_for(cfg)
    return route(task, role, insights.scoreboard(), usage_levels(costs), costs, exclude,
                 preference={k: cfg.get(k, "") for k in ("agent", "model", "effort")})


def advisor_profile(think_harder: bool = False) -> dict:
    """The advisor's agent/model/effort: fixed role, or the fastest model with ok quota."""
    from . import roles

    cfg = roles.load()["advisor"]
    if roles.mode("advisor", cfg) != "auto":
        return {**cfg, "reason": "fixed advisor"}
    try:
        choice = live("advisor", {"text": "", "escalate": 2 if think_harder else 0})
    except Exception:
        return {**cfg, "reason": "routing unavailable"}
    if not choice.get("available"):
        return {**cfg, "reason": choice["reason"]}
    return {"agent": choice["agent"], "model": choice["model"], "effort": choice["effort"], "reason": choice["reason"]}


def preview(role: str) -> dict:
    """What the next generic task would use for this role (Models & roles view)."""
    from . import roles

    cfg = roles.load()[role]
    if roles.mode(role, cfg) != "auto":
        return {"agent": cfg["agent"], "model": cfg.get("model", ""), "effort": cfg.get("effort", ""),
                "reason": "fixed: always the saved choice", "mode": "fixed"}
    if role == "advisor":
        return {**advisor_profile(), "mode": "auto"}
    task = {"text": "", "estimate": "M", "kind": "backend"}
    if role == "reviewer":
        worker = preview("worker")
        task["worker"] = {"agent": worker["agent"], "model": worker["model"]}
    return {**live(role, task), "mode": "auto"}
