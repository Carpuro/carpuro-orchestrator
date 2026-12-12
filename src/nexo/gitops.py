"""Git helpers: worktrees, commits, diffs and merges."""

from __future__ import annotations

import subprocess
from pathlib import Path

from . import operations
from .proc import HIDDEN


class GitError(RuntimeError):
    pass


class MergeError(GitError):
    def __init__(self, message: str, conflicts: list[str]):
        super().__init__(message)
        self.conflicts = conflicts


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


def _repo_lock(repo: Path, *, blocking=True):
    """Serialize operations on a repo's shared .git (parallel tasks in one repo)."""
    common = Path(git("rev-parse", "--git-common-dir", cwd=repo).strip())
    if not common.is_absolute():
        common = repo / common
    return operations.lock("repo:" + str(common.resolve()).casefold(), blocking=blocking)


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
    if not git("diff", "--cached", "--name-only", cwd=worktree).strip() and not merge_pending(worktree):
        return False  # nothing staged (excluded caches may still be untracked)
    git("commit", "-q", "-m", message, cwd=worktree)
    return True


def merge_pending(worktree: Path) -> bool:
    try:
        git("rev-parse", "--verify", "MERGE_HEAD", cwd=worktree)
        return True
    except GitError:
        return False


def prepare_task_merge(worktree: Path, base: str) -> list[str]:
    """Prepare recovery outside the worker sandbox, retaining conflicts for editing."""
    if not merge_pending(worktree):
        if git("status", "--porcelain", cwd=worktree).strip():
            raise GitError("Commit the task worktree's changes before preparing recovery")
        try:
            git("-c", "rerere.enabled=true", "merge", "--no-commit", "--no-ff", base, cwd=worktree)
        except GitError:
            # A real conflict is expected. Other failures must remain visible.
            if not git("diff", "--name-only", "--diff-filter=U", cwd=worktree).strip():
                raise
    return git("diff", "--name-only", "--diff-filter=U", cwd=worktree).splitlines()


def update_task(worktree: Path, base: str) -> list[str]:
    """Rebase clean work; retain a merge with only genuine conflicts for recovery."""
    from .mergeflow import predict_conflicts

    if not merge_pending(worktree):
        if git("status", "--porcelain", cwd=worktree).strip():
            raise GitError("Commit the task worktree's changes before updating")
        target = git("rev-parse", base, cwd=worktree).strip()
        if git("merge-base", target, "HEAD", cwd=worktree).strip() == target:
            return []
        if not predict_conflicts(worktree, base, "HEAD"):
            try:
                git("-c", "rerere.enabled=true", "rebase", base, cwd=worktree)
                return []
            except GitError:
                # Intermediate commits can conflict even when the tip merges cleanly.
                if not any((worktree / git("rev-parse", "--git-path", name, cwd=worktree).strip()).exists()
                           for name in ("rebase-merge", "rebase-apply")):
                    raise
                git("rebase", "--abort", cwd=worktree)
    files = prepare_task_merge(worktree, base)
    resolve_additions(worktree, files)
    return unresolved_markers(worktree)


def resolve_additions(worktree: Path, files: list[str]) -> None:
    """Union only conflicting insertions (empty ancestor hunk), never replacements."""
    import re
    import tempfile

    pattern = re.compile(r"(?m)^<<<<<<< [^\n]*\n(.*?)^\|\|\|\|\|\|\| [^\n]*\n(.*?)^=======\n(.*?)^>>>>>>> [^\n]*\n", re.S)
    for name in files:
        path = worktree / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            ours = git("show", f":2:{name}", cwd=worktree)
            theirs = git("show", f":3:{name}", cwd=worktree)
        except GitError:
            continue  # delete/modify needs owner judgment
        try:
            ancestor = git("show", f":1:{name}", cwd=worktree)
        except GitError:
            ancestor = ""  # both sides added a new file
        stages = [ours, ancestor, theirs]
        if any("\0" in data or "\ufffd" in data for data in stages):
            continue
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / str(i) for i in range(3)]
            for dest, data in zip(paths, stages):
                dest.write_text(data, encoding="utf-8", newline="")
            proc = subprocess.run(["git", "merge-file", "-p", "--diff3", *map(str, paths)],
                                  capture_output=True, encoding="utf-8", errors="replace", **HIDDEN)
            if proc.returncode < 0 or proc.returncode > 127:
                continue
            def union(match):
                ours, ancestor, theirs = match.groups()
                if ancestor:
                    return match.group(0)
                for dest, data in zip(paths, (ours, ancestor, theirs)):
                    dest.write_text(data, encoding="utf-8", newline="")
                return git("merge-file", "-p", "--union", *map(str, paths), cwd=worktree)
            resolved = pattern.sub(union, proc.stdout)
            # Do not overwrite a rerere resolution that is already marker-free.
            if name in unresolved_markers(worktree):
                path.write_text(resolved, encoding="utf-8", newline="")


def unresolved_markers(worktree: Path) -> list[str]:
    """Workers edit files only; an unmerged index by itself is not a failure."""
    import re

    files = git("diff", "--name-only", "--diff-filter=U", cwd=worktree).splitlines()
    unresolved = []
    for name in files:
        stages = {line.split()[2] for line in git("ls-files", "--unmerged", "--", name, cwd=worktree).splitlines()}
        if not {"2", "3"} <= stages:
            unresolved.append(name)  # modify/delete needs an explicit owner decision
            continue
        path = worktree / name
        if path.is_file():
            data = path.read_bytes()
            if b"\0" in data or re.search(rb"(?m)^(?:<{7} |={7}\r?$|>{7} )", data):
                unresolved.append(name)
        else:
            unresolved.append(name)
    return unresolved


def diff(worktree: Path, base: str) -> str:
    return git("diff", f"{base}...HEAD", cwd=worktree)


def task_patch_id(worktree: Path, base: str, *, head: str = "HEAD", context: int | None = 0) -> str:
    # Context belongs to the base, not to the task's change. Main can modify
    # neighboring lines during a clean integration without changing this patch.
    flags = [] if context is None else [f"--unified={context}"]
    patch = git("diff", *flags, f"{base}...{head}", cwd=worktree)
    proc = subprocess.run(["git", "patch-id", "--stable"], input=patch,
                          cwd=worktree, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    if proc.returncode:
        raise GitError(proc.stderr)
    return proc.stdout.split()[0] if proc.stdout.strip() else ""


def diff_stat(worktree: Path, base: str) -> str:
    return git("diff", "--stat", f"{base}...HEAD", cwd=worktree)


def has_commits_since(worktree: Path, base: str) -> bool:
    return bool(git("rev-list", f"{base}..HEAD", cwd=worktree).strip())


def merge_blockers(repo: Path, base: str) -> str | None:
    """Return a reason the base repo cannot merge right now, or None."""
    branch = current_branch(repo)
    if branch != base:
        return f"base repo is on '{branch}', expected '{base}'"
    merge_head = Path(git("rev-parse", "--git-path", "MERGE_HEAD", cwd=repo).strip())
    if (repo / merge_head).exists():
        return "base repo has an unfinished merge"
    if git("status", "--porcelain", "--untracked-files=no", cwd=repo).strip():
        return "base repo has uncommitted changes to tracked files"
    return None


def abort_merge(repo: Path) -> None:
    try:
        git("merge", "--abort", cwd=repo)
    except GitError:
        git("reset", "--merge", cwd=repo)


def recover_task_merge(repo: Path, branch: str) -> None:
    """Undo a legacy failed merge only when it belongs to this task."""
    with _repo_lock(repo):
        try:
            head = git("rev-parse", "--verify", "MERGE_HEAD", cwd=repo).strip()
        except GitError:
            return
        if head != git("rev-parse", branch, cwd=repo).strip():
            raise GitError("Main checkout has an unfinished merge from another branch")
        abort_merge(repo)


def merge(repo: Path, branch: str, message: str, base: str | None = None) -> None:
    from .mergeflow import predict_conflicts

    with _repo_lock(repo):
        blocker = merge_blockers(repo, base or current_branch(repo))
        if blocker:
            raise MergeError(blocker, [])
        conflicts = predict_conflicts(repo, "HEAD", branch)
        if conflicts:
            raise MergeError("Merge conflicts must be resolved before approval", conflicts)
        try:
            git("merge", "--no-ff", "-m", message, branch, cwd=repo)
        except GitError as exc:
            try:
                conflicts = git("diff", "--name-only", "--diff-filter=U", cwd=repo).splitlines()
            finally:
                abort_merge(repo)
            raise MergeError("Merge failed: " + str(exc), conflicts) from exc
