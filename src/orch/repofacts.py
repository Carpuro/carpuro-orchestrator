"""Cheap, local facts about a repo: stack, check commands, layout, state.

Used by the advisor so recommendations (check command, permissions, effort)
match what the repo actually is, without letting an LLM explore it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import gitops

_cache: dict[str, tuple[float, dict]] = {}
CACHE_SECONDS = 60


def facts(repo: Path) -> dict:
    root = gitops.repo_root(Path(repo))
    key = str(root).lower()
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    data = _collect(root)
    _cache[key] = (time.monotonic(), data)
    return data


def _collect(root: Path) -> dict:
    names = sorted(p.name for p in root.iterdir() if not p.name.startswith(".git"))
    stack: list[str] = []
    checks: dict[str, str] = {}  # kind -> command

    pkg = root / "package.json"
    if pkg.exists():
        stack.append("node")
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        except (ValueError, OSError):
            scripts = {}
        runner = "pnpm" if (root / "pnpm-lock.yaml").exists() else "yarn" if (root / "yarn.lock").exists() else "npm"
        for kind in ("test", "lint", "build", "typecheck"):
            if kind in scripts and "no test specified" not in scripts[kind]:
                checks[kind] = f"{runner} test" if kind == "test" and runner == "npm" else f"{runner} run {kind}"
        if "astro" in json.dumps(scripts):
            stack.append("astro")
        if (root / "app.json").exists() or "expo" in json.dumps(scripts):
            stack.append("expo")

    py_markers = ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "pytest.ini", "environment.yml")
    if any((root / m).exists() for m in py_markers) or list(root.glob("*.py")):
        stack.append("python")
        has_tests = (root / "tests").is_dir() or (root / "pytest.ini").exists() or list(root.glob("test_*.py"))
        if has_tests:
            venv = root / ".venv" / "Scripts" / "python.exe"
            checks.setdefault("test", f'"{venv}" -m pytest -q' if venv.exists() else "python -m pytest -q")
    if (root / "Cargo.toml").exists():
        stack.append("rust")
        checks.setdefault("test", "cargo test")
    if (root / "go.mod").exists():
        stack.append("go")
        checks.setdefault("test", "go test ./...")
    if list(root.glob("*.sln")) or list(root.glob("*.csproj")):
        stack.append("dotnet")
        checks.setdefault("test", "dotnet test")
    if any((root / n).exists() for n in ("ProjectSettings", "Assets")):
        stack.append("unity")
    if list(root.glob("*.ipynb")) or (root / "notebooks").is_dir():
        stack.append("notebooks")
    if list(root.glob("*.tex")) or list(root.glob("**/*.tex"))[:1]:
        stack.append("latex")

    readme = next((root / n for n in ("README.md", "readme.md", "README.MD") if (root / n).exists()), None)
    readme_head = ""
    if readme:
        readme_head = "\n".join(readme.read_text(encoding="utf-8", errors="replace").splitlines()[:25])

    try:
        dirty = bool(gitops.git("status", "--porcelain", "--untracked-files=no", cwd=root).strip())
        branch = gitops.current_branch(root)
        recent = gitops.git("log", "--oneline", "-5", cwd=root).strip().splitlines()
    except gitops.GitError:
        dirty, branch, recent = False, "", []

    return {
        "repo": str(root), "name": root.name, "stack": stack or ["unknown"], "checks": checks,
        "top_level": names[:40], "readme_head": readme_head[:1500], "branch": branch,
        "dirty": dirty, "recent_commits": recent,
    }
