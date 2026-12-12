"""Cross-process exclusion for task lifecycles and short repository operations.

Kernel locks have no expiry and are released on process death. Agent process
receipts outlive the parent lock: an orphaned, live (or unverifiable) CLI must
never be mistaken for permission to start another worker.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from . import config


class Busy(ValueError):
    pass


_locks = {}
_guard = threading.Lock()
_depth = threading.local()


@contextmanager
def lock(key: str, *, blocking: bool = False, timeout: float = 30):
    digest = hashlib.sha256(key.encode()).hexdigest()
    with _guard:
        local = _locks.setdefault(digest, threading.RLock())
    deadline = time.monotonic() + timeout
    acquired = local.acquire(timeout=timeout) if blocking else local.acquire(blocking=False)
    if not acquired:
        raise Busy("Operation is already running")
    handle = None
    depths = getattr(_depth, "held", None)
    if depths is None:
        depths = _depth.held = {}
    try:
        if not depths.get(digest):
            folder = config.home() / "operation-locks"
            folder.mkdir(exist_ok=True)
            handle = (folder / digest).open("a+b")
            handle.seek(0, 2)
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    # LK_LOCK has a ten-second retry limit; poll explicitly for
                    # repository operations, and fail immediately for tasks.
                    while True:
                        try:
                            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                            break
                        except OSError as exc:
                            if not blocking or time.monotonic() >= deadline or exc.errno not in (13, 36):
                                raise
                            time.sleep(.05)
                else:
                    import fcntl
                    while True:
                        try:
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if not blocking or time.monotonic() >= deadline:
                                raise
                            time.sleep(.05)
            except OSError as exc:
                raise Busy("Operation is already running in another process") from exc
        depths[digest] = depths.get(digest, 0) + 1
        try:
            yield
        finally:
            depths[digest] -= 1
    finally:
        if handle is not None:
            # Closing releases the kernel lock even when the operation raised.
            handle.close()
        local.release()


def process_identity(pid: int) -> str | None:
    """Return a creation identity, None for dead, or raise if not observable."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:  # ERROR_INVALID_PARAMETER: no such process
                return None
            raise OSError(error, "Cannot inspect agent process")
        try:
            created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                         ctypes.byref(system), ctypes.byref(user)):
                raise ctypes.WinError(ctypes.get_last_error())
            if exited.dwHighDateTime or exited.dwLowDateTime:
                return None
            return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        # starttime disambiguates PID reuse, including a previous parent crash.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        return None


def receipt(path: Path, **data) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    temporary.replace(path)


def assert_no_agent(task_id: str) -> None:
    for path in config.logs_dir(task_id).glob("*.process.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data["state"] == "exited":
                continue
            if not data.get("pid"):
                raise ValueError("Process launch was not confirmed")
            identity = process_identity(data["pid"])
            if identity is None:
                # A dead root does not prove its descendants exited after a
                # parent crash. Require inspection, never silently replay it.
                raise ValueError("Process exit was not recorded")
            if data.get("identity") and identity != data["identity"]:
                continue  # original process died and its PID was reused
        except (OSError, ValueError, KeyError, TypeError):
            pass
        else:
            raise Busy("Agent process is still live. Wait for it to exit before retrying.")
        raise Busy(f"Process state is unknown. Inspect the process tree and archive {path.name} in the task logs before retrying; worktree retained.")


@contextmanager
def task(task_id: str):
    with lock(f"task:{task_id}"):
        assert_no_agent(task_id)
        yield


def exclusive(fn):
    @wraps(fn)
    def wrapped(task_id, *args, **kwargs):
        from . import store
        row = store.get(task_id)
        if row is None:
            raise ValueError(f"No task matching '{task_id}'")
        task_id = row["id"]  # CLI/API prefixes must share the full ID's claim.
        # Acquire before opening a checkpoint or changing status. Busy callers
        # must not mark the operation they lost to as failed.
        with task(task_id):
            return fn(task_id, *args, **kwargs)
    return wrapped
