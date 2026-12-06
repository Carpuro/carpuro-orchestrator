"""Adapters that run each coding-agent CLI headless inside a worktree."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .proc import HIDDEN
from typing import Callable

# A builder returns (argv, stdin_text). Prompts go through stdin when the CLI
# is a .cmd shim on Windows, because batch files mangle multi-line arguments.
# opts may carry: model, effort, permission ("edit" or "auto").
CommandBuilder = Callable[..., tuple[list[str], str | None]]

PERMISSIONS = ("edit", "auto")
DISPLAY_NAMES = {"claude": "Claude Code", "codex": "Codex", "kimi": "Kimi"}


@dataclass(frozen=True)
class Agent:
    name: str
    executable: str
    worker: CommandBuilder
    reviewer: CommandBuilder
    efforts: tuple[str, ...] = ()
    models: Callable[[], list[str]] = lambda: []


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    output: str
    log_path: Path
    timed_out: bool = False


def _claude_opts(opts: dict | None) -> list[str]:
    opts = opts or {}
    args = []
    if opts.get("model"):
        args += ["--model", opts["model"]]
    if opts.get("effort"):
        args += ["--effort", opts["effort"]]
    return args


def _claude_worker(prompt: str, cwd: Path, opts: dict | None = None):
    # "auto" lets Claude's own classifier approve shell commands (tests, builds).
    mode = "auto" if (opts or {}).get("permission") == "auto" else "acceptEdits"
    return ["claude", "-p", "--permission-mode", mode, *_claude_opts(opts)], prompt


def _claude_reviewer(prompt: str, cwd: Path, opts: dict | None = None):
    return ["claude", "-p", "--permission-mode", "plan", *_claude_opts(opts)], prompt


def _codex_opts(opts: dict | None) -> list[str]:
    opts = opts or {}
    args = []
    if opts.get("model"):
        args += ["-m", opts["model"]]
    if opts.get("effort"):
        args += ["-c", f"model_reasoning_effort={opts['effort']}"]
    if opts.get("permission") == "auto":
        args += ["-c", "sandbox_workspace_write.network_access=true"]
    return args


def _codex_worker(prompt: str, cwd: Path, opts: dict | None = None):
    return ["codex", "exec", "--sandbox", "workspace-write", "--skip-git-repo-check",
            *_codex_opts(opts), "-C", str(cwd), "-"], prompt


def _codex_reviewer(prompt: str, cwd: Path, opts: dict | None = None):
    review_opts = {k: v for k, v in (opts or {}).items() if k != "permission"}
    return ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
            *_codex_opts(review_opts), "-C", str(cwd), "-"], prompt


# Kimi's prompt mode rejects --yolo/--auto/--plan, so the role is set by the
# prompt alone (the review template already forbids edits).
def _kimi_opts(opts: dict | None) -> list[str]:
    model = (opts or {}).get("model")
    return ["-m", model] if model else []


def _kimi_worker(prompt: str, cwd: Path, opts: dict | None = None):
    return ["kimi", *_kimi_opts(opts), "-p", prompt], None


def _kimi_reviewer(prompt: str, cwd: Path, opts: dict | None = None):
    return ["kimi", *_kimi_opts(opts), "-p", prompt], None


def _codex_models() -> list[str]:
    return _toml_values(Path.home() / ".codex" / "config.toml", r'^model\s*=\s*"([^"]+)"')


def _kimi_models() -> list[str]:
    return _toml_values(Path.home() / ".kimi-code" / "config.toml", r'^\[models\."([^"]+)"\]')


def _toml_values(path: Path, pattern: str) -> list[str]:
    """Read model names from a CLI's own config (no TOML dependency needed)."""
    import re

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return list(dict.fromkeys(re.findall(pattern, text, re.MULTILINE)))


AGENTS: dict[str, Agent] = {
    "claude": Agent("claude", "claude", _claude_worker, _claude_reviewer,
                    efforts=("low", "medium", "high", "xhigh", "max"),
                    models=lambda: ["fable", "opus", "sonnet", "haiku"]),
    "codex": Agent("codex", "codex", _codex_worker, _codex_reviewer,
                   efforts=("minimal", "low", "medium", "high", "xhigh"),
                   models=_codex_models),
    "kimi": Agent("kimi", "kimi", _kimi_worker, _kimi_reviewer, models=_kimi_models),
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
    opts: dict | None = None,
    access=None,
) -> RunResult:
    """Run the agent as worker or reviewer, streaming its output into a log file.

    `access` (connections.Access) adds env vars and MCP arguments for this run
    only; its token values are redacted from the log and the returned output.
    """
    builder = agent.worker if role == "worker" else agent.reviewer
    argv, stdin_text = builder(prompt, cwd, opts or {})
    argv = resolve(argv)
    env = None
    if access is not None:
        at = 2 if len(argv) > 1 and argv[1] == "exec" else 1  # after `codex exec` / the executable
        argv = argv[:at] + list(access.args) + argv[at:]
        env = {**os.environ, **access.env} if access.env else None
    timed_out = False
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        log.write(f"$ {' '.join(argv[:4])} ...\n")
        if access is not None and (access.summary.get("mcp") or access.summary.get("env")):
            log.write(f"[nexo] MCP: {', '.join(access.summary['mcp']) or 'none'} · "
                      f"env: {', '.join(access.summary['env']) or 'none'}\n")
        log.write("\n")
        log.flush()
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            **HIDDEN,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if stdin_text is not None:
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        try:
            exit_code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            timed_out, exit_code = True, -1
            log.write(f"\n[nexo] timed out after {timeout}s\n")
    full = log_path.read_text(encoding="utf-8", errors="replace")
    if access is not None:
        access.cleanup()
        if access.redact:
            for value in sorted(access.redact, key=len, reverse=True):
                full = full.replace(value, "••••")
            log_path.write_text(full, encoding="utf-8")
    output = full.split("\n\n", 1)[-1]
    return RunResult(exit_code, output, log_path, timed_out)


def readiness() -> list[tuple[str, str | None]]:
    """Return (agent, resolved path or None) for every registered agent."""
    return [(name, shutil.which(agent.executable)) for name, agent in AGENTS.items()]
