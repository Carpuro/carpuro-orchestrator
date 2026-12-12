"""Owner preferences for task recovery and unattended workers."""
import json

from . import config

DEFAULTS = {"auto_restart": True, "idle_minutes": 15,
            "stalled_minutes": 60, "orphaned_minutes": 1440}


def load() -> dict:
    try:
        data = json.loads((config.home() / "settings.json").read_text(encoding="utf-8"))
        return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULTS)


def save(data: dict) -> dict:
    result = {**load(), **{k: v for k, v in data.items() if k in DEFAULTS}}
    if type(result["auto_restart"]) is not bool:
        raise ValueError("Auto restart must be a boolean")
    for key in ("idle_minutes", "stalled_minutes", "orphaned_minutes"):
        result[key] = int(result[key])
    if not 1 <= result["idle_minutes"] < result["stalled_minutes"] < result["orphaned_minutes"]:
        raise ValueError("Thresholds must increase: idle < stalled < orphaned (minutes)")
    path = config.home() / "settings.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, indent=2), encoding="utf-8")
    temporary.replace(path)
    return result
