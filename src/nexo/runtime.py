"""Identity of the source loaded by this process, independent of release versions."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from .proc import HIDDEN

SOURCE = Path(__file__).resolve().parent
STALE_MESSAGE = "Nexo's code changed: restart when idle to load the new UI"


def fingerprint(source: Path = SOURCE) -> dict:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=source, capture_output=True,
            text=True, timeout=5, **HIDDEN,
        )
        head = result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        head = ""
    digest = hashlib.sha256()
    for path in sorted(source.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        try:
            stat = path.stat()
            digest.update(f"{path.relative_to(source).as_posix()}:{stat.st_mtime_ns}:{stat.st_size}\n".encode())
        except OSError:
            continue
    return {"head": head, "mtimes": digest.hexdigest()}


RUNNING = fingerprint()


def health() -> dict:
    disk = fingerprint()
    return {"running_code": RUNNING, "disk_code": disk, "stale": RUNNING != disk}


def require_current() -> str | None:
    """Return an advisory banner; source changes never block task operations."""
    return STALE_MESSAGE if health()["stale"] else None
