"""Agent availability: installed, signed in, and live-verified.

Three levels, cheapest first:
- installed: the CLI is on PATH (plus its version)
- signed_in: the CLI's own status command, no tokens spent (None if it has none)
- verified: a tiny live prompt; the only real check for CLIs without a status
  command, and the only one that catches expired credentials

Results are cached in ~/.nexo/agents.json. Auth errors seen in task logs also
mark the agent as signed out.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import agents, config
from .proc import HIDDEN

PING_PROMPT = "Reply with exactly: OK"
AUTH_ERROR = re.compile(
    r"(not logged in|no credential|authorization grant is invalid|invalid api key|"
    r"please (log ?in|sign ?in|run .*login)|unauthorized|401\b|authentication (failed|required)|"
    r"token (has )?expired)",
    re.IGNORECASE,
)

# How to sign each agent back in, shown in the dashboard.
LOGIN_HINT = {
    "claude": "Run `claude` in a terminal and use /login",
    "codex": "Run `codex login` in a terminal",
    "kimi": "Run `kimi` in a terminal and log in",
    "antigravity": "Run `agy` in a terminal and sign in with your Google account",
}

def hint(name: str) -> str:
    if name in LOGIN_HINT:
        return LOGIN_HINT[name]
    spec = agents.custom_spec(name) or {}
    return spec.get("login_hint") or f"Run `{name}` in a terminal and sign in"


_lock = threading.Lock()
_verifying: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _path() -> Path:
    return config.home() / "agents.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(data: dict) -> None:
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")


def _update(name: str, **fields) -> None:
    with _lock:
        data = _load()
        data.setdefault(name, {}).update(fields)
        _save(data)


def _run(argv: list[str], timeout: int = 20, cwd: str | None = None, stdin: str | None = None):
    proc = subprocess.run(
        argv, cwd=cwd, input=stdin, **HIDDEN, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _signed_in(name: str, exe: str) -> tuple[bool | None, str]:
    """Ask the CLI's own status command. None means it has no such command."""
    try:
        if name == "claude":
            code, out = _run([exe, "auth", "status"])
            try:
                logged = bool(json.loads(out[out.index("{"):]).get("loggedIn"))
            except ValueError:
                logged = code == 0 and "loggedIn" in out
            return logged, "claude auth status"
        if name == "codex":
            code, out = _run([exe, "login", "status"])
            return code == 0 and "logged in" in out.lower(), out.strip().splitlines()[0] if out.strip() else ""
        if name == "antigravity":
            code, out = _run([exe, "usage"], timeout=10)
            if code == 0 and ("limit remaining" in out.lower() or "models" in out.lower()):
                return True, "agy usage"
            if AUTH_ERROR.search(out):
                return False, _last_line(out)
            return None, "run Test to verify"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    return None, "no status command; use Test"


def refresh(names: list[str] | None = None) -> dict:
    """Re-run the free checks (installed, version, signed in) for each agent."""
    for name in names or agents.names():
        agent = agents.AGENTS[name]
        exe = agents.shutil.which(agent.executable)
        fields = {"installed": exe is not None, "path": exe, "checked_at": _now()}
        if exe:
            try:
                fields["version"] = _run([exe, "--version"], timeout=15)[1].strip().splitlines()[-1][:60]
            except (OSError, subprocess.TimeoutExpired, IndexError):
                fields["version"] = None
            signed, detail = _signed_in(name, exe)
            # Keep a failed live test authoritative over a status command that says yes.
            # A CLI without a status command (signed is None) keeps a failed live result.
            previous = _load().get(name, {})
            failed_live = previous.get("verified") is False and previous.get("auth_error")
            if signed and failed_live:
                signed = None
            elif signed is None and failed_live:
                signed = False
                detail = previous.get("auth_detail") or detail
            fields.update(signed_in=signed, auth_detail=detail)
        else:
            fields.update(version=None, signed_in=None, auth_detail="not on PATH")
        _update(name, **fields)
    return snapshot()


def verify(name: str) -> dict:
    """Send a tiny live prompt. Spends a few tokens on success."""
    agent = agents.get(name)
    with _lock:
        _verifying.add(name)
    try:
        with tempfile.TemporaryDirectory(prefix="nexo-ping-") as tmp:
            argv, stdin = agent.reviewer(PING_PROMPT, Path(tmp))
            try:
                code, out = _run(agents.resolve(argv), timeout=120, cwd=tmp, stdin=stdin)
            except FileNotFoundError:
                code, out = -1, "not installed"
            except subprocess.TimeoutExpired:
                code, out = -1, "timed out after 120s"
        ok = code == 0 and "OK" in out
        auth_error = bool(AUTH_ERROR.search(out)) and not ok
        detail = "replied OK" if ok else _last_line(out)
        fields = {"verified": ok, "verified_at": _now(), "verify_detail": detail, "auth_error": auth_error}
        if ok:
            fields["signed_in"] = True
        elif auth_error:
            fields["signed_in"] = False
            fields["auth_detail"] = detail
        _update(name, **fields)
    finally:
        with _lock:
            _verifying.discard(name)
    return snapshot()[name]


def note_run(name: str, exit_code: int, output: str) -> None:
    """Called after every agent run: an auth failure marks the agent signed out."""
    if name not in agents.names():
        return
    if exit_code != 0:
        from . import usage

        usage.note_limit(name, output)
    if exit_code != 0 and AUTH_ERROR.search(output):
        _update(name, signed_in=False, verified=False, auth_error=True,
                auth_detail=_last_line(output), verified_at=_now())


def _last_line(text: str) -> str:
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    for line in reversed(lines):
        if AUTH_ERROR.search(line):
            return line[:200]
    return lines[-1][:200] if lines else ""


def state(entry: dict) -> str:
    """Collapse the checks into one dashboard state."""
    if not entry.get("installed"):
        return "missing"
    if entry.get("signed_in") is False:
        return "signed_out"
    if entry.get("verified"):
        return "ready"
    if entry.get("signed_in"):
        return "signed_in"
    return "unverified"


def snapshot() -> dict:
    data = _load()
    with _lock:
        verifying = set(_verifying)
    out = {}
    for name in agents.AGENTS:
        if name not in agents.names():
            continue
        entry = dict(data.get(name, {}))
        entry["name"] = name
        entry["state"] = state(entry)
        entry["verifying"] = name in verifying
        entry["login_hint"] = hint(name)
        out[name] = entry
    return out
