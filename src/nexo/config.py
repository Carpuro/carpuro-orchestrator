"""Filesystem locations for Nexo state."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def home() -> Path:
    """Root directory for Nexo state (override with NEXO_HOME; ORCH_HOME still works)."""
    override = os.environ.get("NEXO_HOME") or os.environ.get("ORCH_HOME")
    root = Path(override) if override else Path.home() / ".nexo"
    if not override:
        _migrate_legacy(root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _migrate_legacy(root: Path) -> None:
    """One-time move of the pre-rename ~/.orch folder (the tool used to be called orch)."""
    legacy = Path.home() / ".orch"
    if root.exists() or not legacy.is_dir():
        return
    try:
        legacy.rename(root)
        old_db = root / "orch.db"
        if old_db.exists() and not (root / "nexo.db").exists():
            old_db.rename(root / "nexo.db")
    except OSError:
        # Something still holds files in the old folder: copy what matters instead
        # (tasks, checkpoints, roles, agent status) and leave the old folder in place.
        root.mkdir(parents=True, exist_ok=True)
        for old, new in (("orch.db", "nexo.db"), ("checkpoints.db", "checkpoints.db"),
                         ("roles.json", "roles.json"), ("agents.json", "agents.json")):
            if (legacy / old).exists():
                shutil.copy2(legacy / old, root / new)


def db_path() -> Path:
    return home() / "nexo.db"


def checkpoint_path() -> Path:
    return home() / "checkpoints.db"


def worktrees_dir() -> Path:
    path = home() / "worktrees"
    path.mkdir(parents=True, exist_ok=True)
    return path


def logs_dir(task_id: str) -> Path:
    path = home() / "logs" / task_id
    path.mkdir(parents=True, exist_ok=True)
    return path
