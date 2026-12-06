"""Local web dashboard: JSON API plus a single-page UI.

Binds to 127.0.0.1 only. Every API call must carry the per-process token that
is embedded in the served page, and the Host header must be local, so other
websites open in the browser cannot start agents (CSRF / DNS rebinding).
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import traceback
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import availability, config, gitops, graph, store

TOKEN = secrets.token_urlsafe(24)
MAX_LOG_CHARS = 40_000
MAX_DIFF_CHARS = 200_000
TASK_PATH = re.compile(r"^/api/tasks/([0-9a-f]{4,32})(?:/(approve|reject|revise))?$")
AGENT_PATH = re.compile(r"^/api/agents/([a-z0-9-]{1,32})/verify$")
LOGO_PATH = re.compile(r"^/logos/([a-z0-9-]{1,40})\.svg$")
STALE_SECONDS = 600

_refreshing = threading.Lock()


def _stale(entry: dict) -> bool:
    checked = entry.get("checked_at")
    if not checked:
        return True
    return (datetime.now(timezone.utc) - datetime.fromisoformat(checked)).total_seconds() > STALE_SECONDS


def _refresh_in_background() -> None:
    """Run the free availability checks once at a time, off the request thread."""
    if not _refreshing.acquire(blocking=False):
        return

    def target():
        try:
            availability.refresh()
        except Exception:
            traceback.print_exc()
        finally:
            _refreshing.release()

    threading.Thread(target=target, daemon=True).start()

# Task ids with a worker/merge thread running in this process.
_active: set[str] = set()
_active_lock = threading.Lock()


def _row(row) -> dict:
    data = dict(row)
    with _active_lock:
        data["running"] = row["id"] in _active
    return data


def _in_background(task_id: str, fn, *args) -> None:
    def target():
        with _active_lock:
            _active.add(task_id)
        try:
            fn(*args)
        except Exception:
            traceback.print_exc()
        finally:
            with _active_lock:
                _active.discard(task_id)

    threading.Thread(target=target, name=f"orch-{task_id}", daemon=True).start()


def _detail(task_id: str) -> dict | None:
    row = store.get(task_id)
    if row is None:
        return None
    data = _row(row)
    wt = Path(row["worktree"])
    data["diff_stat"] = data["diff"] = ""
    if wt.exists():
        try:
            data["diff_stat"] = gitops.diff_stat(wt, row["base"])
            data["diff"] = gitops.diff(wt, row["base"])[:MAX_DIFF_CHARS]
        except gitops.GitError as exc:
            data["diff_stat"] = str(exc)
    log_dir = config.home() / "logs" / row["id"]
    archived = log_dir / "final.diff"
    if not data["diff"] and archived.exists():
        stat, _, body = archived.read_text(encoding="utf-8", errors="replace").partition("\n\n")
        data["diff_stat"], data["diff"] = stat, body[:MAX_DIFF_CHARS]
    logs = []
    if log_dir.exists():
        for path in sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime):
            text = path.read_text(encoding="utf-8", errors="replace")
            logs.append({"name": path.name, "text": text[-MAX_LOG_CHARS:]})
    data["logs"] = logs
    return data


class Handler(BaseHTTPRequestHandler):
    server_version = "orch"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload, default=str).encode("utf-8"), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _local_host(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def _authorized(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Orch-Token", ""), TOKEN)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        if not self._local_host():
            return self._error(HTTPStatus.FORBIDDEN, "Host not allowed")
        path = self.path.split("?", 1)[0]
        if path == "/":
            html = resources.files("orch").joinpath("ui/index.html").read_text(encoding="utf-8")
            return self._send(200, html.replace("__ORCH_TOKEN__", TOKEN).encode("utf-8"), "text/html; charset=utf-8")
        logo = LOGO_PATH.match(path)
        if logo:
            file = resources.files("orch").joinpath(f"ui/logos/{logo.group(1)}.svg")
            if file.is_file():
                return self._send(200, file.read_bytes(), "image/svg+xml")
            return self._error(404, "Not found")
        if not self._authorized():
            return self._error(HTTPStatus.UNAUTHORIZED, "Missing or invalid token")
        if path == "/api/tasks":
            return self._json(200, [_row(r) for r in store.all_tasks(200)])
        if path == "/api/agents":
            snap = availability.snapshot()
            if any(_stale(e) for e in snap.values()):
                _refresh_in_background()
            return self._json(200, list(snap.values()))
        if path == "/api/repos":
            return self._json(200, store.recent_repos())
        match = TASK_PATH.match(path)
        if match and not match.group(2):
            detail = _detail(match.group(1))
            return self._json(200, detail) if detail else self._error(404, "Task not found")
        return self._error(404, "Not found")

    def do_POST(self):
        if not self._local_host():
            return self._error(HTTPStatus.FORBIDDEN, "Host not allowed")
        if not self._authorized():
            return self._error(HTTPStatus.UNAUTHORIZED, "Missing or invalid token")
        try:
            body = self._body()
        except (ValueError, UnicodeDecodeError):
            return self._error(400, "Invalid JSON")
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/agents/refresh":
                return self._json(200, list(availability.refresh().values()))
            agent = AGENT_PATH.match(path)
            if agent:
                name = agent.group(1)
                if name not in availability.LOGIN_HINT:
                    raise ValueError(f"Unknown agent '{name}'")
                threading.Thread(target=availability.verify, args=(name,), daemon=True).start()
                return self._json(202, {"name": name, "verifying": True})
            if path == "/api/tasks":
                snap = availability.snapshot()
                for role in ("agent", "reviewer"):
                    name = body.get(role)
                    if name in snap and snap[name]["state"] in ("signed_out", "missing"):
                        raise ValueError(f"{name} is {snap[name]['state'].replace('_', ' ')}: {snap[name]['login_hint']}")
                task_id = graph.create(
                    body.get("task", ""),
                    Path(body.get("repo") or "."),
                    body.get("agent", "claude"),
                    body.get("reviewer") or None,
                    body.get("base") or None,
                )
                _in_background(task_id, graph.execute, task_id)
                return self._json(201, {"id": task_id})
            match = TASK_PATH.match(path)
            if match and match.group(2):
                action = match.group(2)
                row = graph.check_decision(match.group(1), action)
                feedback = (body.get("feedback") or "").strip()
                if action == "revise" and not feedback:
                    raise ValueError("Revise needs feedback for the worker")
                store.update(row["id"], status=f"{action}…")
                _in_background(row["id"], graph.resume, row["id"], action, feedback)
                return self._json(202, {"id": row["id"], "action": action})
        except (ValueError, gitops.GitError, FileNotFoundError) as exc:
            return self._error(400, str(exc))
        return self._error(404, "Not found")


def serve(port: int = 8765, open_browser: bool = True) -> None:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"orch dashboard on {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
