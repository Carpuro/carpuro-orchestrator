"""Git helpers: worktrees, commits, diffs and merges."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from .proc import HIDDEN


class GitError(RuntimeError):
    pass


def git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        **HIDDEN,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def repo_root(path: Path) -> Path:
    return Path(git("rev-parse", "--show-toplevel", cwd=path).strip())


def current_branch(repo: Path) -> str:
    return git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo).strip()


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _repo_lock(repo: Path) -> threading.Lock:
    """Serialize operations on a repo's shared .git (parallel tasks in one repo)."""
    key = str(Path(repo).resolve()).lower()
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def create_worktree(repo: Path, worktree: Path, branch: str, base: str) -> None:
    with _repo_lock(repo):
        git("worktree", "add", "-b", branch, str(worktree), base, cwd=repo)


def remove_worktree(repo: Path, worktree: Path) -> None:
    with _repo_lock(repo):
        if worktree.exists():
            git("worktree", "remove", "--force", str(worktree), cwd=repo)
        git("worktree", "prune", cwd=repo)


def cleanup_worktree(repo: Path, worktree: Path, branch: str) -> str | None:
    """Remove a finished worktree and its branch without ever failing the caller.

    On Windows a folder can be locked by a process still running inside it (a
    terminal, an editor, a dev server). The merge or discard has already happened
    by then, so a leftover folder is reported, not raised. Returns a note when
    something had to be left behind.
    """
    left = []
    try:
        remove_worktree(repo, worktree)
    except GitError:
        try:
            git("worktree", "prune", cwd=repo)
        except GitError:
            pass
        if worktree.exists():
            left.append(f"folder {worktree} is in use; delete it later")
    try:
        delete_branch(repo, branch)
    except GitError:
        if branch in git("branch", "--list", branch, cwd=repo):
            left.append(f"branch {branch} could not be deleted yet")
    return "; ".join(left) or None


def delete_branch(repo: Path, branch: str) -> None:
    with _repo_lock(repo):
        git("branch", "-D", branch, cwd=repo)


def branches(repo: Path) -> dict:
    """Local branches, excluding orchestrator task branches, plus the current one."""
    names = git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=repo).split()
    return {"current": current_branch(repo), "branches": [b for b in names if not b.startswith(("nexo/", "orch/"))]}


def discover_repos(root: Path, depth: int = 2) -> list[str]:
    """Git repos under root (default GitHub folder), up to `depth` levels deep."""
    found: list[str] = []
    if not root.is_dir():
        return found

    def walk(folder: Path, level: int) -> None:
        try:
            children = sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return
        for child in children:
            if (child / ".git").exists():
                found.append(str(child))
            elif level < depth:
                walk(child, level + 1)

    walk(root, 1)
    return found


# Never commit interpreter caches, even in repos without a .gitignore.
CACHE_EXCLUDES = (":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")


def commit_all(worktree: Path, message: str) -> bool:
    """Stage and commit everything in the worktree. Returns False if nothing changed."""
    git("add", "-A", "--", ".", *CACHE_EXCLUDES, cwd=worktree)
    if not git("diff", "--cached", "--name-only", cwd=worktree).strip():
        return False  # nothing staged (excluded caches may still be untracked)
    git("commit", "-q", "-m", message, cwd=worktree)
    return True


def diff(worktree: Path, base: str) -> str:
    return git("diff", f"{base}...HEAD", cwd=worktree)


def diff_stat(worktree: Path, base: str) -> str:
    return git("diff", "--stat", f"{base}...HEAD", cwd=worktree)


def has_commits_since(worktree: Path, base: str) -> bool:
    return bool(git("rev-list", f"{base}..HEAD", cwd=worktree).strip())


def merge_blockers(repo: Path, base: str) -> str | None:
    """Return a reason the base repo cannot merge right now, or None."""
    branch = current_branch(repo)
    if branch != base:
        return f"base repo is on '{branch}', expected '{base}'"
    if git("status", "--porcelain", "--untracked-files=no", cwd=repo).strip():
        return "base repo has uncommitted changes to tracked files"
    return None


def merge(repo: Path, branch: str, message: str) -> None:
    with _repo_lock(repo):
        git("merge", "--no-ff", "-m", message, branch, cwd=repo)
