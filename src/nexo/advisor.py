"""Task advisor: recommend every New-task setting from what the owner wrote.

Two layers:
- local(): instant rules, no tokens. Task type and complexity (English and
  Spanish keywords), the repo's real stack and check commands, the scoreboard,
  agent availability and the owner's current choices.
- ai(): the advisor role (default Claude Haiku) refines the local advice for the
  specific wording of the task. It runs in an empty temp dir with the repo facts
  in the prompt, so it cannot wander the repo, and every value it returns is
  validated against real agents, models and efforts before reaching the UI.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
from pathlib import Path

from . import agents, availability, insights, repofacts, roles

TYPES = ("bug", "feature", "tests", "docs", "refactor", "investigate")
KEYWORDS = {
    "bug": r"\b(bug|fix|error|crash|fail|broken|issue|wrong|incorrect|duplicat|twice|arregl|falla|corrig|"
           r"no funciona|truena|duplicad|dos veces|incorrect[oa]|repetid)",
    "tests": r"\b(tests?|pytest|unit test|coverage|pruebas?|cobertura)\b",
    "docs": r"\b(docs?|documentation|readme|guide|document|documenta|gu[ií]a|manual)",
    "refactor": r"\b(refactor|clean ?up|rename|simplif|reorganiz|limpi|reestructur)",
    "investigate": r"\b(investigate|why|explain|analy[sz]e|root cause|investiga|por qu[eé]|analiza|diagn)",
}
HIGH_HINTS = r"\b(migrat|architecture|across|entire|whole|rewrite|redesign|multiple|several|integrat|auth|security|database|migra|arquitectura|todo el|varios|completo|seguridad|base de datos)"
CRITERIA_HINTS = r"\b(should|must|expected|when|acceptance|returns?|so that|debe|deber[ií]a|esperado|cuando|criterio|regresa|devuelve)\b"
SECRET_HINTS = r"\b(password|passwd|secret|api[ _-]?key|token|\.env|credential|contraseña|credencial|clave)\b"
PUSH_HINTS = r"\b(push|deploy|publish|release|merge to prod|producci[oó]n|despliega|publica)\b"

AI_TEMPLATE = """\
You are the advisor of a local multi-agent coding orchestrator. Recommend the
settings for ONE task. Do not use tools and do not read files: everything you
need is below. Base every reason only on the data given here; never claim what
code or tests contain. Write reasons, warnings and questions in the language
of the task. Answer with ONE JSON object only, no prose, no code fences.

Task title: {title}
Task text:
<<<
{task}
>>>

Repository facts (from disk): {facts}

Agents you may choose (state, models, efforts). Never pick an agent whose state
is signed_out or missing. model "" means the agent's default.
{agents}

Scoreboard (real outcomes, higher is better; n = samples): {board}

Owner's current settings: {current}

Rule-based draft (improve it, keep what is right): {draft}

JSON schema:
{{"task_type": one of {types}, "complexity": "low"|"medium"|"high",
  "title": short imperative title (max 60 chars, same language as the task),
  "workers": [{{"agent":..., "model":..., "effort":...}}]  (1 normally, 2 only if a comparison is worth the cost),
  "reviewer": {{"agent":..., "model":..., "effort":...}} or null,
  "check_cmd": shell command or "",
  "permission": "edit"|"auto",
  "max_rounds": 1-5, "timeout_min": 5-120, "auto_merge": true|false,
  "use_planner": true|false,
  "reasons": {{"<field>": "one short sentence", ...}},
  "warnings": ["..."], "questions": ["missing detail the owner should add", ...]}}
"""

_ai_cache: dict[str, dict] = {}


def _label(agent: str, model: str = "", effort: str = "") -> str:
    parts = [agents.DISPLAY_NAMES.get(agent, agent), (model or "default").replace("kimi-code/", "")]
    if effort:
        parts.append(f"effort {effort}")
    return " · ".join(parts)


def _usable(snap: dict, name: str | None) -> bool:
    return bool(name) and snap.get(name, {}).get("state") not in ("signed_out", "missing", None)


def classify(task: str) -> tuple[str, str]:
    text = task.lower()
    scores = {t: len(re.findall(rx, text)) for t, rx in KEYWORDS.items()}
    task_type = max(scores, key=scores.get) if max(scores.values()) else "feature"
    words = len(text.split())
    files = len(re.findall(r"[\w/\\.-]+\.(py|ts|tsx|js|jsx|astro|md|json|sql|cs|go|rs|java|html|css)\b", text))
    high = len(re.findall(HIGH_HINTS, text))
    if high >= 2 or words > 250 or files >= 5:
        complexity = "high"
    elif high == 1 or words > 80 or files >= 2:
        complexity = "medium"
    else:
        complexity = "low"
    return task_type, complexity


def _effort_for(agent: str, complexity: str) -> str:
    efforts = agents.AGENTS[agent].efforts
    want = {"low": "low", "medium": "medium", "high": "high"}[complexity]
    return want if want in efforts else ""


def _title(task: str) -> str:
    line = re.split(r"[.\n]", task.strip(), maxsplit=1)[0].strip(" -#*:")
    line = re.sub(r"^(goal|objetivo)\s*:\s*", "", line, flags=re.IGNORECASE)
    return (line[:1].upper() + line[1:])[:60] if line else ""


def local(task: str, repo: str, title: str = "", current: dict | None = None) -> dict:
    current = current or {}
    snap = availability.snapshot()
    board = insights.scoreboard()
    role = roles.load()
    task_type, complexity = classify(task)
    try:
        facts = repofacts.facts(Path(repo))
    except Exception as exc:  # not a repo yet: still advise on the text
        facts = {"stack": ["unknown"], "checks": {}, "dirty": False, "branch": "", "error": str(exc)}

    usable = [a for a in agents.names() if _usable(snap, a)]
    items, warnings = [], []

    def add(field, value, label, reason):
        items.append({"field": field, "value": value, "label": label, "reason": reason})

    # Worker(s)
    best = next((c for c in board["worker"] if c["recommended"] and _usable(snap, c["agent"])), None)
    if best:
        worker = {"agent": best["agent"], "model": best["model"]}
        why = f"best worker on the scoreboard ({best['score']} over {best['n']} runs)"
    elif _usable(snap, role["worker"]["agent"]):
        worker = {"agent": role["worker"]["agent"], "model": role["worker"]["model"]}
        why = "your default worker; not enough results yet to rank workers"
    elif usable:
        worker = {"agent": usable[0], "model": ""}
        why = "first available agent"
    else:
        worker = None
        warnings.append("No agent is available: sign one in from the header.")
    if worker:
        from . import usage

        st = usage.status(worker["agent"])
        if st["level"] in ("reserve", "limited"):
            fallback = usage.pick_fallback(worker["agent"], usable)
            if fallback:
                why = (f"{agents.DISPLAY_NAMES.get(worker['agent'], worker['agent'])} is at {usage.describe(st)} "
                       f"(keeping {usage.policy()['reserve_percent']}% for you), so using "
                       f"{agents.DISPLAY_NAMES.get(fallback, fallback)} ({usage.describe(usage.status(fallback))})")
                worker = {"agent": fallback, "model": ""}
            else:
                warnings.append(f"{worker['agent']} is near its usage limit ({usage.describe(st)}) and no other agent has headroom.")
        worker["effort"] = _effort_for(worker["agent"], complexity)
        if usage.status(worker["agent"])["level"] == "conserve" and worker["effort"] in ("medium", "high"):
            worker["effort"] = "low" if worker["effort"] == "medium" else "medium"
            why += f"; usage {usage.describe(usage.status(worker['agent']))} → lighter effort"
        workers = [worker]
        if complexity == "high" and not best and len(usable) >= 2:
            other = next(a for a in usable if a != worker["agent"])
            workers.append({"agent": other, "model": "", "effort": _effort_for(other, complexity)})
            why += "; high complexity and no clear winner yet, so compare two workers"
        else:
            why += f"; {complexity} complexity → effort {worker['effort'] or 'default'}"
        add("workers", workers, " + ".join(_label(w["agent"], w["model"], w["effort"]) for w in workers), why)

    # Reviewer: the owner's default reviewer role wins (it may deliberately be the
    # same agent as the worker, e.g. to save another subscription's tokens). The
    # scoreboard's best reviewer is used only when that role agent is unavailable.
    worker_agent = workers[0]["agent"] if worker else None
    best_rev = next((c for c in board["reviewer"] if c["recommended"] and _usable(snap, c["agent"])), None)
    role_rev = role["reviewer"]
    if _usable(snap, role_rev["agent"]):
        rev = {"agent": role_rev["agent"], "model": role_rev["model"], "effort": role_rev.get("effort", "")}
        reason = "your default reviewer"
        if rev["agent"] == worker_agent:
            reason += " (same agent as the worker; a different agent would catch different mistakes)"
    elif best_rev:
        rev = {"agent": best_rev["agent"], "model": best_rev["model"], "effort": ""}
        reason = f"best reviewer on the scoreboard ({best_rev['score']}% agreement); your default reviewer is unavailable"
    else:
        other = next((a for a in usable if a != worker_agent), None) or worker_agent
        rev = {"agent": other, "model": "", "effort": ""} if other else None
        reason = "first available agent; your default reviewer is unavailable"
    if task_type == "investigate":
        add("reviewer", None, "No review", "an investigation writes notes, you read them yourself")
    elif rev:
        add("reviewer", rev, _label(rev["agent"], rev["model"], rev["effort"]), reason)

    # Check command from the repo's real tooling
    checks = facts.get("checks", {})
    check = ""
    if task_type in ("bug", "feature", "refactor", "tests"):
        check = checks.get("test") or checks.get("typecheck") or checks.get("lint") or checks.get("build") or ""
    if check:
        add("check_cmd", check, check, f"{'/'.join(facts['stack'])} repo: run it after every round so failures go back to the worker")
    elif task_type in ("docs", "investigate"):
        add("check_cmd", "", "No check", f"{task_type} tasks don't need tests")
    else:
        add("check_cmd", "", "No check", "no test/lint/build command found in this repo")
        if task_type in ("bug", "feature"):
            warnings.append("This repo has no test command: ask the worker to add a test, or set a check by hand.")

    # Permissions
    can_run = worker_agent and worker_agent != "kimi"
    if check and can_run and task_type in ("bug", "tests", "feature", "refactor"):
        add("permission", "auto", "Edit + run commands", "lets the worker run the tests itself before finishing")
    else:
        add("permission", "edit", "Edit files", "no commands needed" if not check else "the orchestrator runs the check for this worker")

    # Limits
    rounds = {"investigate": 1, "docs": 2}.get(task_type, {"low": 2, "medium": 3, "high": 4}[complexity])
    add("max_rounds", rounds, str(rounds), f"{complexity} {task_type} task")
    timeout = {"low": 15, "medium": 30, "high": 60}[complexity]
    add("timeout_min", timeout, f"{timeout} min", f"{complexity} complexity")
    add("auto_merge", False, "Off", "keep your approval on every merge until the scoreboard has history")

    # Planner and title
    vague = len(task.split()) < 25 or not re.search(CRITERIA_HINTS, task.lower())
    add("use_planner", vague, "Yes" if vague else "Not needed",
        "the request is short or has no acceptance criteria" if vague else "the request is already specific")
    suggested_title = _title(task)
    if suggested_title and not title:
        add("title", suggested_title, suggested_title, "from the first sentence")

    # Warnings from the text and the repo state
    low = task.lower()
    if re.search(SECRET_HINTS, low):
        warnings.append("The task mentions secrets or credentials: never paste real values; agents log their output.")
    if re.search(PUSH_HINTS, low):
        warnings.append("The orchestrator never pushes or deploys: it merges locally after your approval.")
    if facts.get("dirty"):
        warnings.append("The repo has uncommitted changes: approving a merge will be blocked until you commit or stash them.")
    base = current.get("base")
    if base and facts.get("branch") and base != facts["branch"]:
        warnings.append(f"Base branch '{base}' is not the checked-out branch '{facts['branch']}': the merge needs '{base}' checked out.")
    for w in current.get("workers") or []:
        if not _usable(snap, w.get("agent")):
            warnings.append(f"{w.get('agent')} is {snap.get(w.get('agent'), {}).get('state', 'unknown')}: it will be refused.")
        if w.get("agent") == "kimi" and current.get("permission") == "auto":
            warnings.append("Kimi has no permission modes: 'run commands' does not apply to it.")
    if len(task) > 6000:
        warnings.append("Very long task: consider splitting it into smaller tasks.")

    return {"source": "local", "task_type": task_type, "complexity": complexity, "items": items,
            "warnings": warnings, "questions": [], "facts": {k: facts.get(k) for k in ("stack", "checks", "branch", "dirty")}}


def ai(task: str, repo: str, title: str = "", current: dict | None = None, think_harder: bool = False) -> dict:
    """Refine the local advice with the advisor role. Cached per input.

    In auto mode the advisor runs on the fastest model with ok quota; the owner's
    "Think harder" escalates to a stronger model.
    """
    from . import routing

    draft = local(task, repo, title, current)
    role = routing.advisor_profile(think_harder)
    key = hashlib.sha256(json.dumps([task, repo, current, {k: role.get(k) for k in ("agent", "model", "effort")}],
                                    sort_keys=True).encode()).hexdigest()
    if key in _ai_cache:
        return {**_ai_cache[key], "cached": True}
    snap = availability.snapshot()
    if not _usable(snap, role["agent"]):
        return {**draft, "ai_error": f"advisor agent {role['agent']} is not available"}

    board = insights.scoreboard()
    agents_info = {
        n: {"state": snap[n]["state"], "models": agents.AGENTS[n].models()[:8], "efforts": list(agents.AGENTS[n].efforts)}
        for n in snap
    }
    board_short = {r: [f"{c['candidate']} score {c['score']} n {c['n']}" for c in board[r][:4]] for r in ("worker", "reviewer")}
    draft_short = {i["field"]: i["value"] for i in draft["items"]}
    facts = repofacts.facts(Path(repo)) if not draft["facts"].get("error") else draft["facts"]
    prompt = AI_TEMPLATE.format(
        title=title or "(none)", task=task.strip()[:6000],
        facts=json.dumps({k: facts.get(k) for k in ("name", "stack", "checks", "top_level", "branch", "dirty", "recent_commits", "readme_head")}),
        agents=json.dumps(agents_info), board=json.dumps(board_short), current=json.dumps(current or {}),
        draft=json.dumps(draft_short), types="|".join(TYPES),
    )
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="nexo-advise-") as tmp:
        log = Path(tmp) / "advise.log"
        result = agents.run(agents.get(role["agent"]), "reviewer", prompt, Path(tmp), log, timeout=120,
                            opts={"model": role["model"], "effort": role["effort"]})
    seconds = round(time.monotonic() - started, 1)
    availability.note_run(role["agent"], result.exit_code, result.output)
    try:
        raw = _first_json(result.output)
    except ValueError:
        return {**draft, "ai_error": f"advisor returned no JSON (exit {result.exit_code})"}

    advice = _validate(raw, draft, snap)
    advice.update(source="ai", advisor=f"{role['agent']}:{role['model'] or 'default'}", seconds=seconds)
    _ai_cache[key] = advice
    if len(_ai_cache) > 200:
        _ai_cache.pop(next(iter(_ai_cache)))
    return advice


def _first_json(text: str) -> dict:
    """The first complete JSON object in text (ignores prose and code fences)."""
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(text, start)
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
        start = text.find("{", start + 1)
    raise ValueError("no JSON object")


def _valid_choice(snap: dict, choice) -> dict | None:
    if not isinstance(choice, dict) or not _usable(snap, choice.get("agent")) or choice["agent"] not in agents.AGENTS:
        return None
    agent = agents.AGENTS[choice["agent"]]
    model = str(choice.get("model") or "")
    effort = str(choice.get("effort") or "")
    known = agent.models()
    if model and known and model not in known:
        model = ""
    if effort not in agent.efforts:
        effort = ""
    return {"agent": choice["agent"], "model": model, "effort": effort}


def _validate(raw: dict, draft: dict, snap: dict) -> dict:
    """Keep only well-formed values; fall back to the local draft field by field."""
    by_field = {i["field"]: dict(i) for i in draft["items"]}
    reasons = raw.get("reasons") if isinstance(raw.get("reasons"), dict) else {}

    def put(field, value, label):
        reason = str(reasons.get(field) or by_field.get(field, {}).get("reason") or "")[:200]
        by_field[field] = {"field": field, "value": value, "label": label, "reason": reason, "ai": True}

    workers = [w for w in (_valid_choice(snap, w) for w in (raw.get("workers") or [])[:4]) if w]
    if workers:
        put("workers", workers, " + ".join(_label(w["agent"], w["model"], w["effort"]) for w in workers))
    if "reviewer" in raw:
        if raw["reviewer"] is None:
            put("reviewer", None, "No review")
        elif (rev := _valid_choice(snap, raw["reviewer"])):
            put("reviewer", rev, _label(rev["agent"], rev["model"], rev["effort"]))
    if isinstance(raw.get("check_cmd"), str) and len(raw["check_cmd"]) < 300 and "\n" not in raw["check_cmd"]:
        put("check_cmd", raw["check_cmd"].strip(), raw["check_cmd"].strip() or "No check")
    if raw.get("permission") in agents.PERMISSIONS:
        put("permission", raw["permission"], "Edit + run commands" if raw["permission"] == "auto" else "Edit files")
    if isinstance(raw.get("max_rounds"), int) and 1 <= raw["max_rounds"] <= 5:
        put("max_rounds", raw["max_rounds"], str(raw["max_rounds"]))
    if isinstance(raw.get("timeout_min"), (int, float)) and 5 <= raw["timeout_min"] <= 120:
        put("timeout_min", int(raw["timeout_min"]), f"{int(raw['timeout_min'])} min")
    if isinstance(raw.get("auto_merge"), bool):
        put("auto_merge", raw["auto_merge"], "On" if raw["auto_merge"] else "Off")
    if isinstance(raw.get("use_planner"), bool):
        put("use_planner", raw["use_planner"], "Yes" if raw["use_planner"] else "Not needed")
    if isinstance(raw.get("title"), str) and 0 < len(raw["title"].strip()) <= 80:
        put("title", raw["title"].strip()[:60], raw["title"].strip()[:60])

    def strings(key):
        return [str(s)[:240] for s in (raw.get(key) or []) if isinstance(s, str)][:6]

    order = ["title", "workers", "reviewer", "check_cmd", "permission", "max_rounds", "timeout_min", "auto_merge", "use_planner"]
    return {
        "task_type": raw.get("task_type") if raw.get("task_type") in TYPES else draft["task_type"],
        "complexity": raw.get("complexity") if raw.get("complexity") in ("low", "medium", "high") else draft["complexity"],
        "items": [by_field[f] for f in order if f in by_field],
        "warnings": list(dict.fromkeys(draft["warnings"] + strings("warnings"))),
        "questions": strings("questions"),
        "facts": draft["facts"],
    }
