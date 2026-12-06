"""Filesystem locations for orchestrator state."""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    """Root directory for orchestrator state (override with ORCH_HOME)."""
    root = Path(os.environ.get("ORCH_HOME", Path.home() / ".orch"))
    root.mkdir(parents=True, exist_ok=True)
    return root


def db_path() -> Path:
    return home() / "orch.db"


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
