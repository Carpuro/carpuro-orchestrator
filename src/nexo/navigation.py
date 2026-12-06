"""Saved menu order, labels and visibility, shared by Nexo windows."""

import json
import os
import tempfile
import threading

from . import config

DEFAULTS = [
    ("tasks", "Tasks"), ("workspace", "Workspace"), ("agents", "Agents"), ("context", "Context"),
    ("models", "Models & usage"), ("connections", "Connections"),
    ("new_task", "New task"), ("new_terminal", "New terminal"), ("add_agent", "Add agent"),
]
_lock = threading.Lock()


def defaults():
    return {"items": [{"id": key, "label": label, "visible": True} for key, label in DEFAULTS]}


def validate(data):
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) != len(DEFAULTS) or not all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in items):
        raise ValueError("Include each navigation item exactly once")
    ids = [i["id"] for i in items]
    if len(ids) != len(DEFAULTS) or len(set(ids)) != len(ids) or set(ids) != {k for k, _ in DEFAULTS}:
        raise ValueError("Include each navigation item exactly once")
    clean = []
    for item in items:
        label = item.get("label")
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 40:
            raise ValueError("Menu labels must contain 1–40 characters")
        if not isinstance(item.get("visible"), bool):
            raise ValueError("Menu visibility must be true or false")
        clean.append({"id": item["id"], "label": label.strip(), "visible": item["visible"]})
    # Keep a route back to the main task list even if other entries are hidden.
    if not next(i for i in clean if i["id"] == "tasks")["visible"]:
        raise ValueError("Tasks must remain visible")
    return {"items": clean}


def load():
    try:
        saved = json.loads((config.home() / "navigation.json").read_text(encoding="utf-8"))
        if isinstance(saved, dict) and isinstance(saved.get("items"), list):
            ids = [i.get("id") for i in saved["items"] if isinstance(i, dict)]
            if len(ids) == len(DEFAULTS) - 1 and set(ids) == {k for k, _ in DEFAULTS} - {"agents"}:
                saved["items"].insert(1, {"id": "agents", "label": "Agents", "visible": True})
        return validate(saved)
    except (OSError, ValueError, TypeError):
        return defaults()


def save(data):
    clean = validate(data)
    with _lock:
        path = config.home() / "navigation.json"
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
                temp = file.name
                file.write(json.dumps(clean, ensure_ascii=False, indent=2).encode("utf-8"))
            os.replace(temp, path)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
    return clean
