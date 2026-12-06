"""Adapters that run each coding-agent CLI headless inside a worktree."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# A builder returns (argv, stdin_text). Prompts go through stdin when the CLI
# is a .cmd shim on Windows, because batch files mangle multi-line arguments.
CommandBuilder = Callable[[str, Path], tuple[list[str], str | None]]


@dataclass(frozen=True)
class Agent:
    name: str
    executable: str
    worker: CommandBuilder
    reviewer: CommandBuilder


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    output: str
    log_path: Path
    timed_out: bool = False


def _claude_worker(prompt: str, cwd: Path):
    return ["claude", "-p", "--permission-mode", "acceptEdits"], prompt


def _claude_reviewer(prompt: str, cwd: Path):
    return ["claude", "-p", "--permission-mode", "plan"], prompt


def _codex_worker(prompt: str, cwd: Path):
    return ["codex", "exec", "--sandbox", "workspace-write", "-C", str(cwd), "-"], prompt


def _codex_reviewer(prompt: str, cwd: Path):
    return ["codex", "exec", "--sandbox", "read-only", "-C", str(cwd), "-"], prompt


# Kimi's prompt mode rejects --yolo/--auto/--plan, so the role is set by the
# prompt alone (the review template already forbids edits).
def _kimi_worker(prompt: str, cwd: Path):
    return ["kimi", "-p", prompt], None


def _kimi_reviewer(prompt: str, cwd: Path):
    return ["kimi", "-p", prompt], None


AGENTS: dict[str, Agent] = {
    "claude": Agent("claude", "claude", _claude_worker, _claude_reviewer),
    "codex": Agent("codex", "codex", _codex_worker, _codex_reviewer),
    "kimi": Agent("kimi", "kimi", _kimi_worker, _kimi_reviewer),
}


def get(name: str) -> Agent:
    try:
        return AGENTS[name]
    except KeyError:
        raise ValueError(f"Unknown agent '{name}'. Known: {', '.join(AGENTS)}") from None


def resolve(argv: list[str]) -> list[str]:
    """Resolve the executable to a full path so .cmd shims launch on Windows."""
    found = shutil.which(argv[0])
    if found is None:
        raise FileNotFoundError(f"Executable '{argv[0]}' is not on PATH")
    return [found, *argv[1:]]


def run(
    agent: Agent,
    role: str,
    prompt: str,
    cwd: Path,
    log_path: Path,
    timeout: int = 1800,
) -> RunResult:
    """Run the agent as worker or reviewer and capture its output to a log."""
    builder = agent.worker if role == "worker" else agent.reviewer
    argv, stdin_text = builder(prompt, cwd)
    argv = resolve(argv)
    timed_out = False
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        exit_code, output = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        output = _text(exc.stdout) + _text(exc.stderr) + f"\n[orch] timed out after {timeout}s\n"
    log_path.write_text(f"$ {' '.join(argv[:4])} ...\n\n{output}", encoding="utf-8")
    return RunResult(exit_code, output, log_path, timed_out)


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def readiness() -> list[tuple[str, str | None]]:
    """Return (agent, resolved path or None) for every registered agent."""
    return [(name, shutil.which(agent.executable)) for name, agent in AGENTS.items()]
