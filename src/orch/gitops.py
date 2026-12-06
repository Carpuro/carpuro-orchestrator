"""Git helpers: worktrees, commits, diffs and merges."""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(*args: str, cwd: Path) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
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


def create_worktree(repo: Path, worktree: Path, branch: str, base: str) -> None:
    git("worktree", "add", "-b", branch, str(worktree), base, cwd=repo)


def remove_worktree(repo: Path, worktree: Path) -> None:
    if worktree.exists():
        git("worktree", "remove", "--force", str(worktree), cwd=repo)
    git("worktree", "prune", cwd=repo)


def delete_branch(repo: Path, branch: str) -> None:
    git("branch", "-D", branch, cwd=repo)


def commit_all(worktree: Path, message: str) -> bool:
    """Stage and commit everything in the worktree. Returns False if nothing changed."""
    git("add", "-A", cwd=worktree)
    if not git("status", "--porcelain", cwd=worktree).strip():
        return False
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
    git("merge", "--no-ff", "-m", message, branch, cwd=repo)
