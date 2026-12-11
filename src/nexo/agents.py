"""Adapters that run each coding-agent CLI headless inside a worktree."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .proc import finish_tree, spawn, terminate_tree
from . import operations

# A builder returns (argv, stdin_text). Prompts go through stdin when the CLI
# is a .cmd shim on Windows, because batch files mangle multi-line arguments.
# opts may carry: model, effort, permission ("edit" or "auto").
CommandBuilder = Callable[..., tuple[list[str], str | None]]

PERMISSIONS = ("edit", "auto")
DISPLAY_NAMES = {"claude": "Claude Code", "codex": "Codex", "kimi": "Kimi", "antigravity": "Antigravity"}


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


def _antigravity_opts(opts: dict | None) -> list[str]:
    opts = opts or {}
    args = []
    if opts.get("model"):
        args += ["--model", opts["model"]]
    if opts.get("effort"):
        args += ["--effort", opts["effort"]]
    return args


# Headless agy cannot prompt, so any tool without an allow-rule is auto-denied and the run
# ends with no output. "--mode auto" is not available on every account, so "Edit + run
# commands" is accept-edits plus a session-only rule allowing commands, confined by --sandbox.
AGY_ALLOW_COMMANDS = '{"permissions":{"allow":["command(*)"]}}'
AGY_INLINE_LIMIT = 8000
_AGY_TMP_PREFIX = "nexo-agy-"


def _antigravity_prompt_args(prompt: str) -> list[str]:
    if len(prompt) <= AGY_INLINE_LIMIT:
        return ["-p", prompt]
    tmpdir = tempfile.mkdtemp(prefix=_AGY_TMP_PREFIX)
    prompt_file = Path(tmpdir) / "prompt.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    return [
        "--add-dir",
        tmpdir,
        "-p",
        f"Read the file {prompt_file} and follow the instructions in it exactly.",
    ]


def _cleanup_agy_prompt_dirs(argv: list[str]) -> None:
    for i, arg in enumerate(argv[:-1]):
        if arg == "--add-dir":
            path = Path(argv[i + 1])
            if path.name.startswith(_AGY_TMP_PREFIX):
                shutil.rmtree(path, ignore_errors=True)


def _antigravity_worker(prompt: str, cwd: Path, opts: dict | None = None):
    if (opts or {}).get("permission") == "auto":
        mode_args = ["--mode", "accept-edits", "--sandbox", "--settings", AGY_ALLOW_COMMANDS]
    else:
        mode_args = ["--mode", "accept-edits"]
    return ["agy", *mode_args, *_antigravity_opts(opts), *_antigravity_prompt_args(prompt)], None


def _antigravity_reviewer(prompt: str, cwd: Path, opts: dict | None = None):
    review_opts = {k: v for k, v in (opts or {}).items() if k != "permission"}
    return [
        "agy", "--mode", "plan", "--sandbox", "--settings", AGY_ALLOW_COMMANDS,
        *_antigravity_opts(review_opts), *_antigravity_prompt_args(prompt),
    ], None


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
    "antigravity": Agent(
        "antigravity", "agy", _antigravity_worker, _antigravity_reviewer,
        efforts=("low", "medium", "high", "xhigh", "max"),
        models=lambda: [
            "gemini-4-neon-high", "gemini-4-neon-medium", "gemini-4-neon-low",
            "gemini-4-hydrogen-high", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-low",
            "gemini-4-carbon-high", "gemini-4-carbon-medium",
            "claude-opus-5-5-high", "claude-sonnet-5-5-high",
        ],
    ),
}


BUILTIN = ("claude", "codex", "kimi", "antigravity")
LOGOS = {"claude": "claude-color", "codex": "codex-color", "kimi": "kimi-color", "antigravity": "antigravity-color"}

# ------------------------------------------------------------------ custom agents
# Any headless coding CLI can be added from the dashboard. A spec is a command
# template: {prompt} is replaced by the prompt (or the prompt goes through stdin),
# {prompt_file} by a temp file holding it, {model} by the chosen model.
#
# Presets are starting points for popular CLIs; flags change between versions,
# so each one is meant to be checked with "Test" after adding.
PRESETS = {
    "aider": {"display": "Aider", "executable": "aider", "logo": "aider",
              "worker": ["aider", "--yes-always", "--no-auto-commits", "--message", "{prompt}"],
              "reviewer": ["aider", "--yes-always", "--no-auto-commits", "--dry-run", "--message", "{prompt}"],
              "prompt_via": "arg", "model_args": ["--model", "{model}"], "install": "pip install aider-chat"},
    "continue": {"display": "Continue", "executable": "cn", "logo": "continue",
                 "worker": ["cn", "-p", "{prompt}", "--allow", "Write", "--allow", "Edit", "--allow", "Bash"],
                 "reviewer": ["cn", "-p", "{prompt}", "--readonly"], "prompt_via": "arg",
                 "model_args": ["--model", "{model}"], "install": "npm install -g @continuedev/cli"},
    "auggie": {"display": "Auggie", "executable": "auggie", "logo": "auggie",
               "worker": ["auggie", "--print", "{prompt}"], "reviewer": ["auggie", "--print", "{prompt}"],
               "prompt_via": "arg", "model_args": [], "install": "npm install -g @augmentcode/auggie"},
    "cline": {"display": "Cline", "executable": "cline", "logo": "cline",
              "worker": ["cline", "--yolo", "{prompt}"], "reviewer": ["cline", "--plan", "{prompt}"],
              "prompt_via": "arg", "model_args": [], "install": "npm install -g cline"},
    "gemini": {"display": "Gemini CLI", "executable": "gemini", "logo": "gemini-color",
               "worker": ["gemini", "--yolo"], "reviewer": ["gemini"], "prompt_via": "stdin",
               "model_args": ["-m", "{model}"], "install": "npm install -g @google/gemini-cli"},
    "copilot": {"display": "GitHub Copilot CLI", "executable": "copilot", "logo": "githubcopilot",
                "worker": ["copilot", "-p", "{prompt}", "--allow-all-tools"], "reviewer": ["copilot", "-p", "{prompt}"],
                "prompt_via": "arg", "model_args": ["--model", "{model}"], "install": "npm install -g @github/copilot"},
    "qwen": {"display": "Qwen Code", "executable": "qwen", "logo": "qwen-color",
             "worker": ["qwen", "--yolo"], "reviewer": ["qwen"], "prompt_via": "stdin",
             "model_args": ["-m", "{model}"], "install": "npm install -g @qwen-code/qwen-code"},
    "opencode": {"display": "opencode", "executable": "opencode", "logo": "opencode",
                 "worker": ["opencode", "run", "{prompt}"], "reviewer": ["opencode", "run", "{prompt}"],
                 "prompt_via": "arg", "model_args": ["-m", "{model}"], "install": "npm install -g opencode-ai"},
    "cursor": {"display": "Cursor Agent", "executable": "cursor-agent", "logo": "cursor",
               "worker": ["cursor-agent", "-p", "{prompt}", "--force"], "reviewer": ["cursor-agent", "-p", "{prompt}"],
               "prompt_via": "arg", "model_args": ["--model", "{model}"], "install": "see cursor.com/cli"},
    "goose": {"display": "Goose", "executable": "goose", "logo": "goose",
              "worker": ["goose", "run", "-t", "{prompt}"], "reviewer": ["goose", "run", "-t", "{prompt}"],
              "prompt_via": "arg", "model_args": [], "install": "see block.github.io/goose"},
    "amp": {"display": "Amp", "executable": "amp", "logo": "amp",
            "worker": ["amp", "--dangerously-allow-all", "-x", "{prompt}"], "reviewer": ["amp", "-x", "{prompt}"],
            "prompt_via": "arg", "model_args": [], "install": "npm install -g @sourcegraph/amp"},
}
CUSTOM_FILE = "custom_agents.json"
_NAME = re.compile(r"^[a-z][a-z0-9-]{1,24}$")


def _custom_specs() -> dict:
    from . import config

    try:
        return json.loads((config.home() / CUSTOM_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _template_builder(template: list[str], spec: dict):
    def build(prompt: str, cwd: Path, opts: dict | None = None):
        opts = opts or {}
        via = spec.get("prompt_via", "stdin")
        argv, prompt_file = [], None
        for part in template:
            if "{prompt_file}" in part:
                if prompt_file is None:
                    import tempfile

                    fd, prompt_file = tempfile.mkstemp(prefix="nexo-prompt-", suffix=".md")
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(prompt)
                argv.append(part.replace("{prompt_file}", prompt_file))
            elif "{prompt}" in part:
                text = prompt
                exe = shutil.which(template[0]) or ""
                if exe.lower().endswith((".cmd", ".bat")):
                    # Batch shims cannot carry newlines or quotes safely in arguments.
                    text = " ".join(prompt.replace('"', "'").split())
                argv.append(part.replace("{prompt}", text))
            else:
                argv.append(part)
        if opts.get("model") and spec.get("model_args"):
            argv[1:1] = [a.replace("{model}", opts["model"]) for a in spec["model_args"]]
        return argv, (prompt if via == "stdin" else None)
    return build


def _make_custom(name: str, spec: dict) -> Agent:
    return Agent(name, spec["executable"], _template_builder(spec["worker"], spec),
                 _template_builder(spec.get("reviewer") or spec["worker"], spec),
                 models=lambda: list(spec.get("models") or []))


def refresh_custom() -> None:
    """(Re)load custom agents from ~/.nexo/custom_agents.json into the registry."""
    specs = _custom_specs()
    for name in [n for n in AGENTS if n not in BUILTIN and n not in specs and getattr(AGENTS[n], "custom", False)]:
        AGENTS.pop(name, None)
    for name, spec in specs.items():
        agent = _make_custom(name, spec)
        object.__setattr__(agent, "custom", True)
        AGENTS[name] = agent
        DISPLAY_NAMES[name] = spec.get("display") or name
        LOGOS[name] = spec.get("logo") or ""


def save_custom(name: str, spec: dict) -> dict:
    from . import config

    name = name.strip().lower()
    if not _NAME.match(name):
        raise ValueError("Name: lowercase letters, digits and - (2–25 chars), starting with a letter")
    if name in BUILTIN:
        raise ValueError(f"'{name}' is a built-in agent")
    worker = [str(a) for a in (spec.get("worker") or []) if str(a).strip()]
    reviewer = [str(a) for a in (spec.get("reviewer") or []) if str(a).strip()] or worker
    via = spec.get("prompt_via", "stdin")
    if not worker:
        raise ValueError("Worker command is empty")
    if via not in ("stdin", "arg"):
        raise ValueError("Prompt must go through stdin or an argument")
    if via == "arg" and not any("{prompt" in a for a in worker):
        raise ValueError("With 'argument' mode the command needs {prompt} or {prompt_file}")
    clean = {
        "display": (spec.get("display") or name).strip()[:40], "executable": worker[0],
        "worker": worker, "reviewer": reviewer, "prompt_via": via,
        "model_args": [str(a) for a in (spec.get("model_args") or []) if str(a).strip()],
        "models": [str(m) for m in (spec.get("models") or []) if str(m).strip()][:20],
        "logo": spec.get("logo") if spec.get("logo") in {p["logo"] for p in PRESETS.values()} else "",
        "login_hint": str(spec.get("login_hint") or f"Run `{worker[0]}` in a terminal and sign in")[:160],
    }
    specs = _custom_specs()
    specs[name] = clean
    (config.home() / CUSTOM_FILE).write_text(json.dumps(specs, indent=2), encoding="utf-8")
    refresh_custom()
    return {"name": name}


def delete_custom(name: str) -> None:
    from . import config

    specs = _custom_specs()
    if specs.pop(name, None) is None:
        raise ValueError(f"'{name}' is not a custom agent")
    (config.home() / CUSTOM_FILE).write_text(json.dumps(specs, indent=2), encoding="utf-8")
    AGENTS.pop(name, None)
    refresh_custom()


def names() -> list[str]:
    """Real agents (built-in first, then custom); excludes test doubles."""
    refresh_custom()
    custom = [n for n in AGENTS if getattr(AGENTS[n], "custom", False)]
    return list(BUILTIN) + sorted(custom)


def custom_spec(name: str) -> dict | None:
    return _custom_specs().get(name)


def get(name: str) -> Agent:
    if name not in AGENTS:
        refresh_custom()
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
    on_event=None,
) -> RunResult:
    """Run the agent as worker or reviewer, streaming its output into a log file.

    `access` (connections.Access) adds env vars and MCP arguments for this run
    only; its token values are redacted from the log and the returned output.
    """
    builder = agent.worker if role == "worker" else agent.reviewer
    argv, stdin_text = builder(prompt, cwd, opts or {})
    process_path = log_path.with_suffix(".process.json")
    proc = None
    exited = False
    try:
        argv = resolve(argv)
        env = None
        if access is not None:
            at = 2 if len(argv) > 1 and argv[1] == "exec" else 1  # after `codex exec` / the executable
            argv = argv[:at] + list(access.args) + argv[at:]
            env = {**os.environ, **access.env} if access.env else None
        timed_out = False
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", newline="\n") as stdin, open(log_path, "w", encoding="utf-8", errors="replace") as log:
            # Feeding a large prompt through a pipe synchronously can block
            # before wait(timeout) is reached if a CLI stops reading stdin.
            if stdin_text is not None:
                stdin.write(stdin_text)
                stdin.seek(0)
            log.write(f"$ {' '.join(argv[:4])} ...\n")
            if access is not None and (access.summary.get("mcp") or access.summary.get("env")):
                log.write(f"[nexo] MCP: {', '.join(access.summary['mcp']) or 'none'} · "
                          f"env: {', '.join(access.summary['env']) or 'none'}\n")
            log.write("\n")
            log.flush()
            operations.receipt(process_path, state="spawning", role=role)
            proc = spawn(
                argv,
                cwd=cwd,
                env=env,
                stdin=stdin if stdin_text is not None else subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                identity = operations.process_identity(proc.pid)
            except OSError:
                identity = None
            operations.receipt(process_path, state="running", role=role, pid=proc.pid, identity=identity)
            if on_event:
                on_event("started", {"pid": proc.pid, "identity": identity})
            try:
                exit_code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                terminate_tree(proc)
                timed_out, exit_code = True, -1
                log.write(f"\n[nexo] timed out after {timeout}s\n")
            finish_tree(proc)
            operations.receipt(process_path, state="exited", role=role, pid=proc.pid,
                               identity=identity, exit_code=exit_code, timed_out=timed_out)
            exited = True
            log.write(f"\n[nexo] process {proc.pid} exited {exit_code}\n")
            log.flush()
            if on_event:
                on_event("exited", {"pid": proc.pid, "exit": exit_code, "timed_out": timed_out})
        full = log_path.read_text(encoding="utf-8", errors="replace")
        if access is not None:
            if access.redact:
                for value in sorted(access.redact, key=len, reverse=True):
                    full = full.replace(value, "••••")
                log_path.write_text(full, encoding="utf-8")
        output = full.split("\n\n", 1)[-1]
        return RunResult(exit_code, output, log_path, timed_out)
    finally:
        try:
            if not exited:
                if proc is not None:
                    if proc.poll() is None:
                        terminate_tree(proc)
                    proc.wait(timeout=15)
                    finish_tree(proc)
                operations.receipt(process_path, state="exited", role=role, error="Agent launch or supervision failed")
        finally:
            try:
                if access is not None:
                    access.cleanup()
            finally:
                _cleanup_agy_prompt_dirs(argv)


def readiness() -> list[tuple[str, str | None]]:
    """Return (agent, resolved path or None) for every registered agent."""
    return [(name, shutil.which(agent.executable)) for name, agent in AGENTS.items()]


def harness_info(name: str) -> dict:
    """Describe adapter templates without starting a CLI or resolving credentials."""
    agent = get(name)
    spec = custom_spec(name)
    if spec:
        worker, reviewer = spec["worker"], spec["reviewer"]
        stdin = review_stdin = "{prompt}" if spec.get("prompt_via") == "stdin" else None
    else:
        worker, stdin = agent.worker("{prompt}", Path("."), {})
        reviewer, review_stdin = agent.reviewer("{prompt}", Path("."), {})
    protections = {
        "claude": "Worker: acceptEdits; reviewer: plan mode. Shell execution needs the task's command permission.",
        "codex": "Worker: workspace-write sandbox; reviewer: read-only sandbox.",
        "kimi": "Prompt-mode CLI has no permission flags; reviewer restrictions are instructions only.",
        "antigravity": "Worker: accept-edits (commands allowed inside --sandbox when the task permits); reviewer: plan mode.",
    }
    return {"agent": name, "executable": agent.executable, "worker": worker, "reviewer": reviewer,
            "prompt_via": "stdin" if stdin is not None else "argument or file",
            "review_prompt_via": "stdin" if review_stdin is not None else "argument or file",
            "restrictions": protections.get(name, "Custom CLI: restrictions depend on its command flags and configuration; Nexo does not add an OS sandbox."),
            "workflow": "Isolated worktree → worker → checks → review → approval → merge",
            "tools": "Task-scoped context, MCP and secrets are resolved for the worker only; support varies by CLI."}
