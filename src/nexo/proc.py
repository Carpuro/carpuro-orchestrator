"""Subprocess options shared by every background command.

The desktop app runs under pythonw.exe (no console). On Windows, each console
program it starts (git, claude, codex, kimi, check commands) would otherwise
open its own terminal window. CREATE_NO_WINDOW gives the child a hidden console,
which its own children inherit, so nothing pops up.
"""

from __future__ import annotations

import subprocess
import sys
import os
import signal
import tempfile
import time

HIDDEN: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


class _WindowsJob:
    """Own descendants, including when the supervising app dies mid-check."""
    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        class Limits(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                        ("flags", w.DWORD), ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t),
                        ("active", w.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", w.DWORD), ("scheduling", w.DWORD)]
        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("read_ops", "write_ops", "other_ops", "read", "write", "other")]
        class Extended(ctypes.Structure):
            _fields_ = [("limits", Limits), ("io", IO), ("process_memory", ctypes.c_size_t),
                        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]
        class Accounting(ctypes.Structure):
            _fields_ = [(name, ctypes.c_int64) for name in ("user", "kernel", "period_user", "period_kernel")] + [
                (name, w.DWORD) for name in ("faults", "total", "active", "terminated")]
        self.ctypes, self.Accounting = ctypes, Accounting
        self.error = None
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
            "SetInformationJobObject": ([w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            "QueryInformationJobObject": ([w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p], w.BOOL),
            "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
            "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
            "CloseHandle": ([w.HANDLE], w.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = args, result
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Extended()
        info.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            self.kernel.CloseHandle(self.handle)
            raise ctypes.WinError(error)

    def attach(self, proc):
        c = self.ctypes
        if not self.kernel.AssignProcessToJobObject(self.handle, int(proc._handle)):
            raise c.WinError(c.get_last_error())
        # Start suspended so no tool can escape before assignment.
        from ctypes import wintypes
        resume = c.WinDLL("ntdll").NtResumeProcess
        resume.argtypes, resume.restype = [wintypes.HANDLE], c.c_long
        if resume(int(proc._handle)) != 0:
            raise OSError("Could not resume the supervised process")

    def close(self):
        if self.error:
            raise self.error
        if not self.handle:
            return
        c = self.ctypes
        try:
            if not self.kernel.TerminateJobObject(self.handle, 1):
                raise c.WinError(c.get_last_error())
            deadline = time.monotonic() + 15
            while True:
                info = self.Accounting()
                if not self.kernel.QueryInformationJobObject(self.handle, 1, c.byref(info), c.sizeof(info), None):
                    raise c.WinError(c.get_last_error())
                if info.active == 0:
                    break
                if time.monotonic() > deadline:
                    raise OSError("Supervised tools did not stop; inspect before retrying")
                time.sleep(.02)
        except BaseException as exc:
            self.error = exc
            raise
        finally:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def spawn(argv, **kwargs):
    job = _WindowsJob() if os.name == "nt" else None
    proc = None
    try:
        flags = {**HIDDEN, **kwargs}
        if job:
            flags["creationflags"] = flags.get("creationflags", 0) | 0x4  # CREATE_SUSPENDED
        else:
            flags["start_new_session"] = True
        proc = subprocess.Popen(argv, **flags)  # HIDDEN is included in flags above.
        if job:
            job.attach(proc)
            proc._nexo_job = job
        return proc
    except BaseException:
        try:
            if proc is not None:
                proc.kill()
                proc.wait(timeout=15)
        finally:
            if job:
                job.close()
        raise


def finish_tree(proc):
    if os.name == "nt":
        proc._nexo_job.close()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def terminate_tree(proc) -> None:
    """Stop a supervised process and its checks/tools before releasing its tree."""
    finish_tree(proc)
    proc.wait(timeout=15)


def check(cmd, *, cwd, env, timeout, receipt_path):
    """Supervise checks without pipe or shell-child lifetime leaks."""
    from . import operations
    operations.receipt(receipt_path, state="spawning", role="checks")
    proc = None
    try:
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as output:
            proc = spawn(cmd, shell=True, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT)
            try:
                identity = operations.process_identity(proc.pid)
            except OSError:
                identity = None
            operations.receipt(receipt_path, state="running", role="checks", pid=proc.pid, identity=identity)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                terminate_tree(proc)
                raise
            finally:
                if proc.poll() is not None:
                    finish_tree(proc)
                    operations.receipt(receipt_path, state="exited", role="checks", pid=proc.pid, exit_code=proc.returncode)
            output.seek(0)
            return subprocess.CompletedProcess(cmd, proc.returncode, output.read(), "")
    except BaseException:
        if proc is None:
            operations.receipt(receipt_path, state="exited", role="checks", error="Check launch failed")
        elif proc.poll() is None:
            # If termination cannot be proved, leave the running receipt so
            # subsequent recovery stops with an actionable interruption.
            terminate_tree(proc)
            operations.receipt(receipt_path, state="exited", role="checks", pid=proc.pid, exit_code=proc.returncode)
        raise
