"""Role profiles: which agent/model plays planner, worker and reviewer by default."""

from __future__ import annotations

import json

from . import config

ROLES = ("planner", "worker", "reviewer")

DEFAULTS = {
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


def save(role: str, agent: str, model: str = "", effort: str = "") -> dict:
    if role not in ROLES:
        raise ValueError(f"Unknown role '{role}'")
    from . import agents

    agents.get(agent)
    data = load()
    data[role] = {"agent": agent, "model": model or "", "effort": effort or ""}
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data
