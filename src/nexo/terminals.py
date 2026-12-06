"""Interactive ConPTY sessions; local authenticated API, bounded replay, no disk logs."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import threading
import uuid
from collections import deque
from pathlib import Path

from . import agents
from .proc import HIDDEN

MAX_BUFFER = 1_000_000
MAX_SESSIONS = 8


def _spawn(argv: list[str], cwd: Path, rows: int, cols: int):
    try:
        from winpty import PtyProcess
    except ImportError as exc:
        raise ValueError("Interactive terminals need pywinpty on Windows. Install Nexo's dependencies and restart") from exc
    return PtyProcess.spawn(argv, cwd=str(cwd), dimensions=(rows, cols),
                            env={**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"})


def command(profile: str) -> list[str]:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        raise ValueError("PowerShell is not installed or is missing from PATH")
    argv = [shell, "-NoLogo", "-NoExit"]
    if profile != "shell":
        executable = shutil.which(agents.get(profile).executable)
        if not executable:
            raise ValueError(f"{profile} is not installed")
        # Use PowerShell to launch .cmd shims as well as native agent binaries.
        argv += ["-Command", "& '" + executable.replace("'", "''") + "'"]
    return argv


def dimensions(rows, cols) -> tuple[int, int]:
    try:
        return max(4, min(200, int(rows))), max(20, min(400, int(cols)))
    except (ValueError, TypeError) as exc:
        raise ValueError("Terminal rows and columns must be numbers") from exc


class Session:
    def __init__(self, process, root: Path, profile: str, task_id: str):
        self.id = uuid.uuid4().hex[:12]
        self.process, self.root, self.profile, self.task_id = process, str(root), profile, task_id
        self.chunks = deque()
        self.cursor = 0
        self.alive = True
        self.lock = threading.Lock()
        self.input_lock = threading.Lock()
        self.error = ""
        threading.Thread(target=self._read, name=f"terminal-{self.id}", daemon=True).start()

    def _read(self):
        try:
            while True:
                data = self.process.read(8192)
                if data:
                    with self.lock:
                        self.chunks.append((self.cursor, data))
                        self.cursor += len(data)
                        while self.chunks and self.cursor - self.chunks[0][0] > MAX_BUFFER:
                            self.chunks.popleft()
        except EOFError:
            pass
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.alive = False

    def info(self):
        return {"id": self.id, "root": self.root, "profile": self.profile,
                "task_id": self.task_id, "alive": self.alive, "error": self.error}

    def poll(self, cursor: int):
        with self.lock:
            start = self.chunks[0][0] if self.chunks else self.cursor
            cursor = max(0, cursor)
            data = "".join(s[max(0, cursor - n):] for n, s in self.chunks if n + len(s) > cursor)
            return {**self.info(), "data": data, "cursor": self.cursor, "truncated": cursor < start}

    def write(self, data: str):
        if not isinstance(data, str) or len(data) > 65536:
            raise ValueError("Terminal input is too large")
        if not self.alive:
            raise ValueError("This terminal has exited")
        with self.input_lock:
            self.process.write(data)

    def resize(self, rows, cols):
        rows, cols = dimensions(rows, cols)
        with self.input_lock:
            self.process.setwinsize(rows, cols)

    def close(self):
        self.alive = False
        # Agents launched through PowerShell may own child processes. Stop only
        # this terminal's process tree before releasing its console handles.
        try:
            if sys.platform == "win32" and getattr(self.process, "pid", None) and self.process.isalive():
                subprocess.run(
                    ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                    **HIDDEN, capture_output=True, timeout=5,
                )
        finally:
            self.process.close(force=True)


class Manager:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.Lock()

    def create(self, root: Path, profile="shell", task_id="", rows=24, cols=100):
        with self.lock:
            if len(self.sessions) >= MAX_SESSIONS:
                raise ValueError("Close an existing terminal first (maximum 8 tabs)")
            rows, cols = dimensions(rows, cols)
            session = Session(_spawn(command(profile), root, rows, cols), root, profile, task_id)
            self.sessions[session.id] = session
            return session.info()

    def get(self, session_id):
        with self.lock:
            session = self.sessions.get(session_id)
        if session is None:
            raise ValueError("Terminal not found; it may have closed when Nexo restarted")
        return session

    def list(self):
        with self.lock:
            return [s.info() for s in self.sessions.values()]

    def close(self, session_id):
        session = self.get(session_id)
        session.close()
        with self.lock:
            self.sessions.pop(session_id, None)

    def close_all(self):
        for item in self.list():
            try:
                self.close(item["id"])
            except Exception:
                pass


manager = Manager()
atexit.register(manager.close_all)
