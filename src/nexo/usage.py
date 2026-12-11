"""Subscription usage per agent, read from each CLI's own local data (no tokens spent).

- Claude Code caches plan utilization in ~/.claude.json (cachedUsageUtilization):
  the 5-hour session window and the weekly window, with reset times.
- Codex records rate limits in its session logs (~/.codex/sessions/**/rollout-*.jsonl):
  primary (5-hour) and secondary (weekly) windows with used_percent and resets_at.
- Antigravity reports quota with `agy usage` (an account query, no model call): Gemini and
  "Claude and GPT" pools, each with 5-hour and weekly windows. Read at most every 5 minutes.
- Kimi and custom agents expose nothing: Nexo shows its own run count and relies on
  detecting "limit reached" errors in their output.

A reserve (default 20%) keeps part of each window for the owner's interactive use:
Nexo's Claude tasks draw from the same plan as their own Claude Code sessions.
"""

from __future__ import annotations

import json
import os
import math
from copy import deepcopy
from threading import RLock
from urllib.request import Request, HTTPRedirectHandler, build_opener
import re
import shutil
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config

DEFAULT_POLICY = {"reserve_percent": 20, "conserve_percent": 70, "fallback": True, "live_usage": False}
LIMIT_ERROR = re.compile(
    r"(usage limit|rate[ _-]?limit|limit reached|quota (exceeded|exhausted)|too many requests|\b429\b|"
    r"out of (credits|usage)|hit your limit|reached your .*limit)", re.IGNORECASE)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


# ------------------------------------------------------------------ policy

def policy() -> dict:
    try:
        saved = json.loads((config.home() / "usage_policy.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        saved = {}
    return {**DEFAULT_POLICY, **saved}


def save_policy(reserve_percent: int, conserve_percent: int, fallback: bool, live_usage: bool = False) -> dict:
    reserve, conserve = int(reserve_percent), int(conserve_percent)
    if not 0 <= reserve <= 90 or not 10 <= conserve <= 100 - reserve:
        raise ValueError("Reserve 0–90%, and 'conserve from' must be below the reserve line")
    data = {"reserve_percent": reserve, "conserve_percent": conserve, "fallback": bool(fallback),
            "live_usage": bool(live_usage)}
    (config.home() / "usage_policy.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


# ------------------------------------------------------------------ readers

_reader_cache: dict = {}
_reader_lock = RLock()


def _signature(path: Path):
    try:
        stat = path.stat()
        return str(path), stat.st_mtime_ns, stat.st_size
    except OSError:
        return str(path), None, None


def _cached_read(key, signature, read):
    with _reader_lock:
        if key not in _reader_cache or _reader_cache[key][0] != signature:
            _reader_cache[key] = (signature, read())
        return deepcopy(_reader_cache[key][1])


def read_claude(home: Path | None = None) -> dict | None:
    path = (home or Path.home()) / ".claude.json"
    return _cached_read(("claude", str(path)), _signature(path), lambda: _read_claude(path))


def _read_claude(path: Path) -> dict | None:
    try:
        cached = json.loads(path.read_text(encoding="utf-8")).get("cachedUsageUtilization") or {}
    except (OSError, ValueError):
        return None
    limits = (cached.get("utilization") or {}).get("limits") or []
    windows = []
    for lim in limits:
        name = {"session": "5-hour", "weekly_all": "weekly"}.get(lim.get("kind"), lim.get("kind", "?"))
        windows.append({"name": name, "used": float(lim.get("percent_precise", lim.get("percent", 0)) or 0),
                        "resets_at": lim.get("resets_at")})
    if not windows:
        return None
    fetched = cached.get("fetchedAtMs")
    return {"source": "Claude Code usage cache", "windows": windows,
            "as_of": _iso(datetime.fromtimestamp(fetched / 1000 if fetched else path.stat().st_mtime, timezone.utc))}


def read_codex(home: Path | None = None) -> dict | None:
    root = (home or Path.home()) / ".codex" / "sessions"
    try:
        files = sorted(root.rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime_ns, reverse=True)[:5]
        signature = tuple(_signature(p) for p in files)
    except OSError:
        return None
    return _cached_read(("codex", str(root)), signature, lambda: _read_codex(files))


def _read_codex(files: list[Path]) -> dict | None:
    for f in files:
        try:
            # Session transcripts grow large; only recent rate-limit events are
            # relevant. Bound memory and IO so usage cannot stall the dashboard.
            with f.open("rb") as stream:
                size = stream.seek(0, 2)
                offset = max(0, size - 1_000_000)
                stream.seek(offset)
                raw = stream.read(1_000_000)
            if offset:
                raw = raw.partition(b"\n")[2]  # skip a partial JSON record
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in reversed(text.splitlines()):
            if '"rate_limits"' not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            limits = _find(event, "rate_limits")
            if not isinstance(limits, dict):
                continue
            windows = []
            for key in ("primary", "secondary"):
                w = limits.get(key)
                if isinstance(w, dict) and "used_percent" in w:
                    minutes = w.get("window_minutes") or 0
                    name = "5-hour" if minutes == 300 else "weekly" if minutes == 10080 else f"{minutes} min"
                    resets = w.get("resets_at")
                    windows.append({"name": name, "used": float(w["used_percent"]),
                                    "resets_at": _iso(datetime.fromtimestamp(resets, timezone.utc)) if resets else None})
            if windows:
                stamp = event.get("timestamp")
                return {"source": "Codex session log", "windows": windows,
                        "as_of": stamp or _iso(datetime.fromtimestamp(f.stat().st_mtime, timezone.utc))}
    return None


def _find(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _find(v, key)
            if found is not None:
                return found
    return None


AGY_TTL_SECONDS = 300
_agy_cache: dict = {"at": 0.0, "data": None}


def parse_agy_usage(text: str) -> list[dict]:
    """Lines like 'Gemini Models<TAB>Five Hour Limit Remaining<TAB>79%<TAB>2026-12-09T01:31:02Z'."""
    windows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 4 or not parts[2].endswith("%"):
            continue
        pool = "Gemini" if parts[0].lower().startswith("gemini") else "Claude/GPT"
        span = "5-hour" if "five" in parts[1].lower() else "weekly" if "week" in parts[1].lower() else parts[1]
        if parts[3].startswith("1970"):
            continue  # pool not used yet: no window running
        try:
            used = 100.0 - float(parts[2].rstrip("%"))
        except ValueError:
            continue
        windows.append({"name": f"{pool} {span}", "used": used, "resets_at": parts[3].replace("Z", "+00:00")})
    return windows


def read_antigravity() -> dict | None:
    now = time.monotonic()
    if _agy_cache["at"] and now - _agy_cache["at"] < AGY_TTL_SECONDS:
        return _agy_cache["data"]
    _agy_cache["at"] = now  # Also throttle failed attempts.
    exe = shutil.which("agy")
    if not exe:
        return None
    from .proc import HIDDEN

    try:
        out = subprocess.run([exe, "usage"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=10, **HIDDEN).stdout
    except (OSError, subprocess.TimeoutExpired):
        return _agy_cache["data"]
    windows = parse_agy_usage(out)
    data = {"source": "agy usage", "windows": windows, "as_of": _iso(_now())} if windows else None
    _agy_cache.update(at=now, data=data)
    return data


READERS = {"claude": read_claude, "codex": read_codex, "antigravity": read_antigravity}


class _NoUsageRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward a CLI session credential to another host.
        return None


def _usage_request(url: str, headers: dict) -> dict:
    with build_opener(_NoUsageRedirect()).open(Request(url, headers=headers), timeout=8) as response:
        return json.load(response)


_live_cache: dict = {}
_live_lock = RLock()


def read_live(agent: str) -> dict | None:
    """Opt-in account query. Credentials and responses stay in memory; errors are silent."""
    if agent not in ("claude", "codex") or not policy().get("live_usage", False):
        return None
    home = Path.home()
    key = (agent, str(home), os.environ.get("CLAUDE_CONFIG_DIR"), os.environ.get("CODEX_HOME"))
    with _live_lock:
        now = time.monotonic()
        cached = _live_cache.get(key)
        if cached and now - cached[0] < 300:
            return deepcopy(cached[1])
        result = None
        try:
            if agent == "claude":
                root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
                auth = json.loads((root / ".credentials.json").read_text(encoding="utf-8"))
                token = auth["claudeAiOauth"]["accessToken"]
                if not token:
                    raise ValueError("Missing session")
                data = _usage_request("https://api.anthropic.com/api/oauth/usage", {
                    "Authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"})
                windows = [{"name": name, "used": float(data[k]["utilization"]),
                            "resets_at": data[k].get("resets_at")}
                           for k, name in (("five_hour", "5-hour"), ("seven_day", "weekly"))
                           if isinstance(data.get(k), dict) and data[k].get("utilization") is not None]
            else:
                root = Path(os.environ.get("CODEX_HOME") or home / ".codex")
                auth = json.loads((root / "auth.json").read_text(encoding="utf-8"))["tokens"]
                token = auth["access_token"]
                if not token:
                    raise ValueError("Missing session")
                headers = {"Authorization": f"Bearer {token}"}
                if auth.get("account_id"):
                    headers["ChatGPT-Account-Id"] = auth["account_id"]
                data = _usage_request("https://chatgpt.com/backend-api/wham/usage", headers)
                limits = data.get("rate_limit") or {}
                windows = []
                for k, name in (("primary_window", "5-hour"), ("secondary_window", "weekly")):
                    w = limits.get(k)
                    if isinstance(w, dict) and w.get("used_percent") is not None:
                        reset = w.get("reset_at")
                        windows.append({"name": name, "used": float(w["used_percent"]),
                                        "resets_at": _iso(datetime.fromtimestamp(reset, timezone.utc)) if reset else None})
            if windows:
                for window in windows:
                    if not math.isfinite(window["used"]):
                        raise ValueError("Invalid utilization")
                    if window.get("resets_at"):
                        reset_time = datetime.fromisoformat(window["resets_at"])
                        if reset_time.tzinfo is None:
                            raise ValueError("Invalid reset time")
                result = {"source": f"{agent.title()} account usage", "windows": windows, "as_of": _iso(_now())}
        except Exception:
            # Exception text may contain credential/request details; never log or expose it.
            pass
        _live_cache[key] = (now, result)
        return deepcopy(result)


# ------------------------------------------------------------------ limit errors

def _limits_file() -> Path:
    return config.home() / "limited.json"


def note_limit(agent: str, output: str) -> bool:
    """Record a 'limit reached' error from an agent run. Returns True if it was one."""
    if not LIMIT_ERROR.search(output or ""):
        return False
    until = _parse_reset(output) or (_now() + timedelta(hours=1))
    data = _load_limited()
    data[agent] = {"until": _iso(until), "detail": _last_match_line(output)}
    _limits_file().write_text(json.dumps(data, indent=2), encoding="utf-8")
    return True


def _load_limited() -> dict:
    try:
        return json.loads(_limits_file().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _parse_reset(text: str) -> datetime | None:
    m = re.search(r"(?:try again|resets?|reset) in (\d+)\s*(second|minute|hour)", text, re.IGNORECASE)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        return _now() + timedelta(**{unit + "s": n})
    return None


def _last_match_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        if LIMIT_ERROR.search(line):
            return line.strip()[:200]
    return ""


# ------------------------------------------------------------------ status

def antigravity_pool(model: str | None) -> str | None:
    model = (model or "").lower()
    if model.startswith("gemini-"):
        return "Gemini"
    if model.startswith(("claude-", "gpt-")):
        return "Claude/GPT"
    return None


def status(agent: str, model: str | None = None) -> dict:
    """Usage for one agent, restricted to the model's pool on Antigravity."""
    reader = READERS.get(agent)
    data = read_live(agent) or (reader() if reader else None)
    now = _now()
    pool = antigravity_pool(model) if agent == "antigravity" else None
    windows = []
    for w in (data or {}).get("windows", []):
        if pool and not w["name"].startswith(pool + " "):
            continue
        reset = w.get("resets_at")
        try:
            expired = reset and datetime.fromisoformat(reset) <= now
        except (ValueError, TypeError):
            expired = False
        windows.append({**w, "used": 0.0 if expired else round(w["used"], 1), "expired": bool(expired)})
    limited = _load_limited().get(agent)
    if limited and datetime.fromisoformat(limited["until"]) <= now:
        limited = None
    used = max((w["used"] for w in windows), default=None)
    pol = policy()
    if limited:
        level = "limited"
    elif used is None:
        level = "unknown"
    elif used >= 100 - pol["reserve_percent"]:
        level = "reserve"
    elif used >= pol["conserve_percent"]:
        level = "conserve"
    else:
        level = "ok"
    return {"agent": agent, "windows": windows, "used": used, "headroom": None if used is None else round(100 - used, 1),
            "level": level, "limited": limited, "source": (data or {}).get("source"), "as_of": (data or {}).get("as_of"),
            "runs_today": _runs_today(agent)}


def _runs_today(agent: str) -> int:
    from . import store

    today = _now().date().isoformat()
    with store.connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM tasks WHERE agent = ? AND created_at >= ?", (agent, today)).fetchone()[0]


def all_status(names: list[str]) -> dict:
    return {n: status(n) for n in names}


def _local_hhmm(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%H:%M")
    except ValueError:
        return iso[11:16]


def describe(st: dict) -> str:
    """One-line human summary used in advisor reasons and notes."""
    if st["level"] == "limited":
        return f"limit reached (until {_local_hhmm(st['limited']['until'])})"
    if st["used"] is None:
        return "no usage data"
    parts = []
    for w in st["windows"]:
        reset = f", resets {_local_hhmm(w['resets_at'])}" if w.get("resets_at") and not w["expired"] else ""
        parts.append(f"{w['name']} {w['used']:.0f}%{reset}")
    return " · ".join(parts)


def pick_fallback(current: str, candidates: list[str], model: str | None = None, *,
                  role: str | None = None, exclude: set[tuple[str, str]] | None = None,
                  return_profile: bool = False, current_model: str | None = None) -> str | dict | None:
    """Try the role chain, then most headroom. Optionally return the selected model.

    `model` selects the pool for an automatic Antigravity candidate. Explicit
    chain entries use their own model. Exclusions identify agent/model pairs.
    """
    from . import availability, roles

    available = availability.snapshot()
    excluded = exclude or set()

    def eligible(name, selected_model):
        if (name, selected_model or "") in excluded:
            return None
        entry = available.get(name, {})
        if not entry.get("installed") or entry.get("signed_in") is not True:
            return None
        st = status(name, model=selected_model) if selected_model else status(name)
        if st["level"] in ("limited", "reserve"):
            return None
        return st

    def selected(name, selected_model):
        return {"agent": name, "model": selected_model or None} if return_profile else name

    for entry in roles.load()[role].get("fallback", []) if role else []:
        name, selected_model = entry["agent"], entry.get("model")
        if (name in candidates and (name, selected_model or "") != (current, current_model or "")
                and eligible(name, selected_model) is not None):
            return selected(name, selected_model)

    best, best_room = None, -1.0
    for name in candidates:
        if name == current:
            continue
        selected_model = model if name == "antigravity" else None
        st = eligible(name, selected_model)
        if st is None:
            continue
        room = st["headroom"] if st["headroom"] is not None else 50.0  # unknown: assume middling
        if room > best_room:
            best, best_room = name, room
    return selected(best, model if best == "antigravity" else None) if best else None
