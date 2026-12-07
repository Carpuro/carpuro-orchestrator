"""Project explorer, conflict-aware text editing and the VS Code handoff."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from . import gitops, review, store, work
from .proc import HIDDEN

MAX_FILE = 1_000_000
HIDDEN_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".test-temp"}
_edit_lock = threading.Lock()


def target(repo: str = "", task_id: str = "", work_id: str = "") -> Path:
    if work_id:
        item = work.get(work_id)
        if item is None:
            raise ValueError("Work item not found")
        return target(repo=item["worktree"])
    if task_id:
        task = store.get(task_id)
        if task is None:
            raise ValueError("Task not found")
        root = Path(task["worktree"])
        if not root.is_dir():
            raise ValueError("This task's worktree is no longer available; select its repository instead")
        return root.resolve()
    if not repo.strip():
        raise ValueError("Select a repository or task worktree")
    path = Path(repo)
    if not path.is_dir():
        raise ValueError("This folder no longer exists. If it was an agent's worktree, its work was merged or abandoned")
    if not (path / ".git").exists() and path.parent.name == "worktrees":
        raise ValueError("This worktree was already merged or removed; only a leftover folder remains. "
                         "Open the repository instead")
    return gitops.repo_root(path).resolve()


def changes(repo: str = "", task_id: str = "", work_id: str = "", path: str = "") -> dict:
    root = target(repo, task_id, work_id)
    item = work.get(work_id) if work_id else store.get(task_id) if task_id else None
    if item is None:
        return {"review": False, "files": []}
    if path:
        child(root, path)
        return review.item_file_diff(item, path)
    files = []
    for entry in review.changed_files(item):
        try:
            child(root, entry["file"])
        except ValueError:
            continue
        files.append(entry)
    return {"review": True, "files": files}


def child(root: Path, relative: str = "") -> Path:
    requested = Path(relative)
    if requested.is_absolute() or requested.drive or ".." in requested.parts:
        raise ValueError("Choose a path within the selected workspace")
    if any(p.lower() in HIDDEN_DIRS or ":" in p for p in requested.parts):
        raise ValueError("Internal and dependency folders are excluded from the explorer")
    path = (root / requested).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Path leaves the selected workspace")
    if any(p.lower() in HIDDEN_DIRS for p in path.relative_to(root).parts):
        raise ValueError("Internal and dependency folders are excluded from the explorer")
    return path


def tree(root: Path, relative: str = "") -> dict:
    folder = child(root, relative)
    if not folder.is_dir():
        raise ValueError("Folder not found")
    entries = []
    for p in folder.iterdir():
        if p.name.lower() in HIDDEN_DIRS or p.is_symlink() or not p.resolve().is_relative_to(root):
            continue
        entries.append({"name": p.name, "path": p.relative_to(root).as_posix(), "directory": p.is_dir()})
    entries.sort(key=lambda e: (not e["directory"], e["name"].lower()))
    return {"root": str(root), "path": relative, "entries": entries[:1000], "truncated": len(entries) > 1000}


def read(root: Path, relative: str) -> dict:
    path = child(root, relative)
    if not path.is_file() or path.stat().st_size > MAX_FILE:
        raise ValueError("Choose a text file smaller than 1 MB")
    raw = path.read_bytes()
    if len(raw) > MAX_FILE or b"\0" in raw:
        raise ValueError("Binary files cannot be edited here")
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Only UTF-8 text files can be edited here; open this file in VS Code") from exc
    return {"path": relative, "content": content, "version": hashlib.sha256(raw).hexdigest()}


def save(root: Path, relative: str, content: str, version: str) -> dict:
    if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_FILE or "\0" in content:
        raise ValueError("Choose UTF-8 text smaller than 1 MB")
    with _edit_lock:
        current = read(root, relative)
        if current["version"] != version:
            raise ValueError("File changed on disk. Reload it before saving so another agent's work is preserved")
        # Textareas normalize CRLF; retain the original line ending convention.
        if "\r\n" in current["content"]:
            content = content.replace("\r\n", "\n").replace("\n", "\r\n")
        path = child(root, relative)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".nexo-edit-", delete=False) as file:
                temp_path = Path(file.name)
                file.write(content.encode("utf-8"))
                file.flush()
                os.fsync(file.fileno())
            shutil.copymode(path, temp_path)
            if hashlib.sha256(path.read_bytes()).hexdigest() != version:
                raise ValueError("File changed on disk. Reload it before saving")
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        return read(root, relative)


def open_vscode(root: Path, relative: str = "") -> dict:
    executable = shutil.which("code")
    if not executable:
        raise ValueError("VS Code is not on PATH. Install it and restart Nexo")
    if Path(executable).suffix.lower() in (".cmd", ".bat"):
        # Launch the GUI binary directly: batch shims can interpret characters
        # such as '&' in legitimate filenames as shell syntax.
        native = Path(executable).parent.parent / "Code.exe"
        if not native.is_file():
            raise ValueError("Cannot find Code.exe beside the VS Code launcher. Repair its PATH entry")
        executable = str(native)
    path = child(root, relative) if relative else root
    if not path.exists():
        raise ValueError("File not found")
    subprocess.Popen(
        [executable, "--reuse-window", str(root), *([str(path)] if relative else [])],
        cwd=root, **HIDDEN, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return {"opened": str(path)}
