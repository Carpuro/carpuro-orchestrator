"""Role profiles: which agent/model plays advisor, planner, worker and reviewer by default."""

from __future__ import annotations

import json

from . import config

ROLES = ("advisor", "planner", "worker", "reviewer")
MODES = ("auto", "fixed")
# "auto": Nexo routes each task (routing.py) and the saved agent/model is the
# preferred fallback; "fixed": always the saved agent/model.
DEFAULT_MODES = {"advisor": "auto", "planner": "fixed", "worker": "auto", "reviewer": "auto"}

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
         fallback: list[dict] | None = None, mode: str | None = None) -> dict:
    if role not in ROLES:
        raise ValueError(f"Unknown role '{role}'")
    if mode is not None and mode not in MODES:
        raise ValueError("Role mode must be auto or fixed")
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
    previous_mode = data[role].get("mode")
    data[role] = {"agent": agent, "model": model or "", "effort": effort or ""}
    if mode or previous_mode:
        data[role]["mode"] = mode or previous_mode
    if profiles:
        data[role]["fallback"] = profiles
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def mode(role: str, profile: dict | None = None) -> str:
    """'auto' or 'fixed' for a role (saved choice, else the role's default)."""
    profile = load()[role] if profile is None else profile
    return profile.get("mode") if profile.get("mode") in MODES else DEFAULT_MODES[role]


def modes() -> dict:
    data = load()
    return {role: mode(role, data[role]) for role in ROLES}
