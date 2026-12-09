"""Role profiles: which agent/model plays advisor, planner, worker and reviewer by default."""

from __future__ import annotations

import json

from . import config

ROLES = ("advisor", "planner", "worker", "reviewer")

DEFAULTS = {
    # Fast and cheap: it runs after every pause while the owner types a task.
    "advisor": {"agent": "claude", "model": "haiku", "effort": ""},
    "planner": {"agent": "claude", "model": "opus", "effort": "high"},
    "worker": {"agent": "claude", "model": "", "effort": ""},
    "reviewer": {"agent": "codex", "model": "", "effort": ""},
}


def _path():
    return config.home() / "roles.json"


def load() -> dict:
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        saved = {}
    return {role: {**DEFAULTS[role], **saved.get(role, {})} for role in ROLES}


def save(role: str, agent: str, model: str = "", effort: str = "",
         fallback: list[dict] | None = None) -> dict:
    if role not in ROLES:
        raise ValueError(f"Unknown role '{role}'")
    from . import agents

    agents.get(agent)
    data = load()
    chain = data[role].get("fallback", []) if fallback is None else fallback
    if not isinstance(chain, list):
        raise ValueError("Role fallback must be a list of agent/model profiles")
    profiles = []
    for entry in chain:
        if not isinstance(entry, dict) or not isinstance(entry.get("agent"), str):
            raise ValueError("Each fallback needs an agent and an optional model")
        agents.get(entry["agent"])
        if not isinstance(entry.get("model", ""), str):
            raise ValueError("Fallback model must be a string")
        profiles.append({"agent": entry["agent"], "model": entry.get("model", "")})
    data[role] = {"agent": agent, "model": model or "", "effort": effort or ""}
    if profiles:
        data[role]["fallback"] = profiles
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data
