"""Connections: MCP servers and API tokens that agents can use, with least privilege.

- Token values live only in the OS credential store (Windows Credential Manager
  through `keyring`). Nexo's files keep names, env var names and scopes, never values.
- MCP servers are registered once (stdio command or HTTP URL). Values may reference
  tokens as ${secret:NAME}; they are resolved only when an agent run starts.
- Scope: every server and token applies to all projects or to listed repos.
  A task gets the in-scope items it selects; reviewers get none.
- Per agent: Claude receives a temporary --mcp-config file (deleted after the run),
  Codex receives -c mcp_servers.* overrides (HTTP tokens via bearer_token_env_var,
  so the value is not on the command line), Kimi has no MCP flags: tokens only.
- Every token value is redacted from logs and agent output.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import config

SERVICE = "nexo"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,60}$")
SECRET_REF = re.compile(r"\$\{secret:([a-z0-9][a-z0-9_-]{0,40})\}")
SECRETISH_KEY = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|PASS|AUTH|CREDENTIAL)", re.IGNORECASE)
MCP_SUPPORT = {"claude": True, "codex": True, "kimi": False, "antigravity": False}  # custom agents: tokens only


def mcp_support(name: str) -> bool:
    return MCP_SUPPORT.get(name, False)


def support() -> dict:
    from . import agents

    return {n: mcp_support(n) for n in agents.names()}


# ------------------------------------------------------------ credential store

def _kr_get(name: str) -> str | None:
    import keyring

    return keyring.get_password(SERVICE, name)


def _kr_set(name: str, value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, name, value)


def _kr_del(name: str) -> None:
    import keyring
    from keyring.errors import PasswordDeleteError

    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass


# ------------------------------------------------------------ files

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load(name: str) -> dict:
    try:
        return json.loads((config.home() / name).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(name: str, data: dict) -> None:
    (config.home() / name).write_text(json.dumps(data, indent=2), encoding="utf-8")


def _scope(value) -> list[str] | str:
    if value in (None, "", "all"):
        return "all"
    if isinstance(value, str):
        value = [value]
    return sorted({str(Path(v)) for v in value if v})


def in_scope(item: dict, repo: str | None) -> bool:
    scope = item.get("scope", "all")
    if scope == "all" or repo is None:
        return True
    return str(Path(repo)).lower() in {s.lower() for s in scope}


# ------------------------------------------------------------ secrets

def secrets() -> dict:
    """Names and metadata only; values stay in the credential store."""
    index = _load("secrets.json")
    for name, meta in index.items():
        meta["set"] = True  # recorded only after a successful store
    return index


def set_secret(name: str, env: str, value: str | None = None, description: str = "", scope=None) -> dict:
    name, env = name.strip().lower(), env.strip().upper()
    if not NAME_RE.match(name):
        raise ValueError("Token name: lowercase letters, digits, - and _ (e.g. github)")
    if not ENV_RE.match(env):
        raise ValueError("Environment variable: UPPERCASE letters, digits and _ (e.g. GITHUB_TOKEN)")
    index = _load("secrets.json")
    if value is None and name not in index:
        raise ValueError("Paste the token value to create it")
    if value is not None:
        if not value.strip():
            raise ValueError("The token value is empty")
        _kr_set(name, value.strip())
    meta = index.get(name, {"created": _now()})
    meta.update(env=env, description=description.strip()[:200], scope=_scope(scope), updated=_now())
    index[name] = meta
    _save("secrets.json", index)
    return {"name": name}


def delete_secret(name: str) -> None:
    index = _load("secrets.json")
    index.pop(name, None)
    _save("secrets.json", index)
    _kr_del(name)


def secret_value(name: str) -> str | None:
    return _kr_get(name)


def known_values() -> list[str]:
    """All stored token values, for redaction (only values long enough to be meaningful)."""
    out = []
    for name in _load("secrets.json"):
        value = _kr_get(name)
        if value and len(value) >= 6:
            out.append(value)
    return out


def redact(text: str, values: list[str] | None = None) -> str:
    for value in sorted(values if values is not None else known_values(), key=len, reverse=True):
        text = text.replace(value, "••••")
    return text


# ------------------------------------------------------------ MCP servers

def mcp_servers() -> dict:
    return _load("mcp.json")


def save_mcp(name: str, spec: dict) -> dict:
    name = name.strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("Server name: lowercase letters, digits, - and _")
    kind = spec.get("type", "stdio")
    clean = {"type": kind, "description": str(spec.get("description", ""))[:200],
             "enabled": bool(spec.get("enabled", True)), "scope": _scope(spec.get("scope")),
             "agents": [a for a in (spec.get("agents") or ["claude", "codex"]) if mcp_support(a)]}
    if kind == "stdio":
        command = str(spec.get("command", "")).strip()
        if not command:
            raise ValueError("A stdio server needs a command (e.g. npx)")
        clean.update(command=command, args=[str(a) for a in (spec.get("args") or []) if str(a).strip()])
        env = spec.get("env") or {}
        for key in env:
            if not ENV_RE.match(key):
                raise ValueError(f"Bad environment variable name: {key}")
        clean["env"] = {k: str(v) for k, v in env.items()}
    elif kind == "http":
        url = str(spec.get("url", "")).strip()
        if not re.match(r"^https?://", url):
            raise ValueError("An HTTP server needs a URL starting with http:// or https://")
        clean.update(url=url, bearer_secret=(spec.get("bearer_secret") or "").strip().lower() or None)
    else:
        raise ValueError("Type must be stdio or http")
    for ref in SECRET_REF.findall(json.dumps(clean)) + ([clean["bearer_secret"]] if clean.get("bearer_secret") else []):
        if ref not in _load("secrets.json"):
            raise ValueError(f"Unknown token '{ref}': add it under API tokens first")
    servers = mcp_servers()
    servers[name] = clean
    _save("mcp.json", servers)
    return {"name": name}


def delete_mcp(name: str) -> None:
    servers = mcp_servers()
    servers.pop(name, None)
    _save("mcp.json", servers)


# ------------------------------------------------------------ discovery & import

def _config_sources() -> list[tuple[str, Path]]:
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    return [
        ("Claude Desktop", appdata / "Claude" / "claude_desktop_config.json"),
        ("Claude Code", Path.home() / ".claude.json"),
        ("Codex", Path.home() / ".codex" / "config.toml"),
    ]


def discover() -> list[dict]:
    """MCP servers already configured for other tools (read-only)."""
    found = []
    for source, path in _config_sources():
        if not path.exists():
            continue
        try:
            if path.suffix == ".toml":
                import tomllib

                servers = tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers", {})
            else:
                servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
        except (ValueError, OSError):
            continue
        for name, spec in (servers or {}).items():
            if not isinstance(spec, dict):
                continue
            kind = "http" if spec.get("url") else "stdio"
            env = spec.get("env") or {}
            found.append({
                "source": source, "name": name, "type": kind,
                "command": spec.get("command"), "args": spec.get("args") or [], "url": spec.get("url"),
                "env_keys": sorted(env), "inline_secrets": sorted(k for k, v in env.items() if SECRETISH_KEY.search(k) and v),
                "imported": name.lower() in mcp_servers(),
            })
    return found


def import_server(source: str, name: str) -> dict:
    """Copy a discovered server; inline token values move into the credential store."""
    for src, path in _config_sources():
        if src != source or not path.exists():
            continue
        if path.suffix == ".toml":
            import tomllib

            servers = tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers", {})
        else:
            servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {})
        spec = servers.get(name)
        if not isinstance(spec, dict):
            break
        local = re.sub(r"[^a-z0-9_-]", "-", name.lower())[:40]
        env = {}
        for key, value in (spec.get("env") or {}).items():
            if SECRETISH_KEY.search(key) and value and "${" not in str(value):
                secret = f"{local}-{key.lower().replace('_', '-')}"[:40]
                set_secret(secret, key, str(value), description=f"Imported from {source} ({name})")
                env[key] = "${secret:" + secret + "}"
            else:
                env[key] = str(value)
        if spec.get("url"):
            return save_mcp(local, {"type": "http", "url": spec["url"], "description": f"Imported from {source}"})
        return save_mcp(local, {"type": "stdio", "command": spec.get("command", ""), "args": spec.get("args") or [],
                                "env": env, "description": f"Imported from {source}"})
    raise ValueError(f"Server '{name}' not found in {source}")


# ------------------------------------------------------------ resolution for a run

@dataclass
class Access:
    env: dict = field(default_factory=dict)
    args: list = field(default_factory=list)
    files: list = field(default_factory=list)
    redact: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)

    def cleanup(self) -> None:
        for f in self.files:
            try:
                Path(f).unlink()
            except OSError:
                pass


def available(repo: str | None) -> dict:
    """What a task in this repo could use (for the New-task form)."""
    return {
        "mcp": [{"name": n, **{k: s[k] for k in ("type", "description", "agents", "enabled")}}
                for n, s in mcp_servers().items() if in_scope(s, repo) and s.get("enabled", True)],
        "secrets": [{"name": n, "env": m["env"], "description": m.get("description", "")}
                    for n, m in secrets().items() if in_scope(m, repo)],
        "support": support(),
    }


def _resolve_value(value: str, used: dict) -> str:
    def sub(m):
        name = m.group(1)
        secret = secret_value(name)
        if secret is None:
            raise ValueError(f"Token '{name}' is not set in the credential store")
        used[name] = secret
        return secret
    return SECRET_REF.sub(sub, value)


def resolve(agent: str, repo: str, mcp_names: list[str] | None, secret_names: list[str] | None) -> Access:
    """Build env vars and CLI args for one agent run. None = nothing (least privilege)."""
    access = Access()
    used: dict[str, str] = {}
    index = secrets()
    for name in secret_names or []:
        meta = index.get(name)
        if not meta or not in_scope(meta, repo):
            continue
        value = secret_value(name)
        if value is None:
            raise ValueError(f"Token '{name}' is not set in the credential store")
        access.env[meta["env"]] = value
        used[name] = value

    servers = {n: s for n, s in mcp_servers().items()
               if n in (mcp_names or []) and s.get("enabled", True) and in_scope(s, repo) and agent in s.get("agents", [])}
    if servers and mcp_support(agent):
        if agent == "claude":
            payload = {"mcpServers": {}}
            for name, s in servers.items():
                if s["type"] == "http":
                    entry = {"type": "http", "url": s["url"]}
                    if s.get("bearer_secret"):
                        entry["headers"] = {"Authorization": "Bearer " + _resolve_value("${secret:" + s["bearer_secret"] + "}", used)}
                else:
                    entry = {"command": s["command"], "args": s.get("args", []),
                             "env": {k: _resolve_value(v, used) for k, v in s.get("env", {}).items()}}
                payload["mcpServers"][name] = entry
            fd, path = tempfile.mkstemp(prefix="nexo-mcp-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            access.files.append(path)
            access.args += ["--mcp-config", path]
        elif agent == "codex":
            for name, s in servers.items():
                key = f"mcp_servers.{name}"
                if s["type"] == "http":
                    access.args += ["-c", f'{key}.url={json.dumps(s["url"])}']
                    if s.get("bearer_secret"):
                        env_name = f"NEXO_MCP_{name.upper().replace('-', '_')}_TOKEN"
                        access.env[env_name] = _resolve_value("${secret:" + s["bearer_secret"] + "}", used)
                        access.args += ["-c", f'{key}.bearer_token_env_var="{env_name}"']
                else:
                    access.args += ["-c", f'{key}.command={json.dumps(s["command"])}',
                                    "-c", f'{key}.args={json.dumps(s.get("args", []))}']
                    env = {k: _resolve_value(v, used) for k, v in s.get("env", {}).items()}
                    if env:
                        inline = ", ".join(f"{k} = {json.dumps(v)}" for k, v in env.items())
                        access.args += ["-c", f"{key}.env={{ {inline} }}"]
    access.redact = [v for v in used.values() if len(v) >= 6]
    access.summary = {"mcp": sorted(servers) if mcp_support(agent) else [], "secrets": sorted(n for n in (secret_names or []) if n in used),
                      "env": sorted(access.env)}
    return access
