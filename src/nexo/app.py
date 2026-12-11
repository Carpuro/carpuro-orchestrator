"""Desktop app: the dashboard in its own native window (WebView2 via pywebview).

- Holds a per-home instance lock; attaches only after a health response.
- Closing the window stops the in-process server; if agent tasks are still
  running, it asks first (closing would interrupt them).
- Falls back to Edge app mode, then the default browser, if no native window
  is available.
- Launched with pythonw.exe from the Desktop shortcut, so output goes to
  ~/.nexo/app.log instead of a console.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from importlib import resources
from pathlib import Path

from . import __version__, config, runtime
from .proc import HIDDEN

APP_ID = "carpuro.nexo"
TITLE = "Nexo"
PORT_TRIES = 15


class InstanceLock:
    """Keep one stable inode: unlinking a lock file races other launchers.

    The first byte is reserved for Windows' byte lock; JSON follows it.
    The OS releases the lock when its owning PID exits, including crashes.
    """

    def __init__(self):
        self.file = os.fdopen(os.open(config.home() / "app.lock", os.O_RDWR | os.O_CREAT, 0o600),
                              "r+b", buffering=0)
        self.held = False
        self.started = time.time()

    def acquire(self, port):
        self.file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        self.held = True
        self.write(port)
        return True

    def write(self, port):
        self.file.seek(0)
        self.file.truncate()
        self.file.write(b" " + json.dumps({"pid": os.getpid(), "port": port,
                                    "start_time": self.started}).encode())
        self.file.flush()

    def owner(self):
        try:
            self.file.seek(1)
            record = json.loads(self.file.read())
            if (type(record["pid"]) is int and record["pid"] > 0
                    and type(record["port"]) is int and 0 <= record["port"] <= 65535):
                return record
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def close(self):
        if self.held:
            self.file.seek(1)
            self.file.truncate()
            self.file.flush()
            self.file.seek(0)
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.held = False
        self.file.close()


def _health(url, timeout):
    with urllib.request.urlopen(url.rstrip("/") + "/api/health", timeout=timeout) as res:
        health = json.loads(res.read(16384))
    if not isinstance(health, dict) or health.get("app") != "nexo":
        raise ValueError("The port did not return Nexo health")


def _wait_health(url, seconds):
    deadline = time.monotonic() + seconds
    reason = "No health response"
    while time.monotonic() < deadline:
        try:
            _health(url, min(1, max(.01, deadline - time.monotonic())))
            return True, ""
        except (OSError, ValueError) as exc:
            reason = str(exc)
        time.sleep(min(.1, max(0, deadline - time.monotonic())))
    return False, reason


def _offer_replace(owner):
    text = (f"Nexo instance PID {owner['pid']} is unresponsive.\n"
            "Replace it? This stops its running tasks and terminals.")
    if sys.platform == "win32":
        return ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x34) == 6
    _message(text)
    return False


def _terminate_instance(owner):
    if owner["pid"] == os.getpid():
        raise RuntimeError("Cannot replace this process")
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(owner["pid"]), "/T", "/F"],
                       capture_output=True, timeout=10, check=True, **HIDDEN)
    else:
        import signal
        result = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True,
                                text=True, timeout=5, check=True, **HIDDEN)
        parents = [tuple(map(int, line.split())) for line in result.stdout.splitlines()]
        tree = [owner["pid"]]
        for parent in tree:
            tree.extend(pid for pid, ppid in parents if ppid == parent and pid not in tree)
        for pid in reversed(tree):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


class Dashboard:
    """Serialize watchdog recovery and final shutdown around one server."""

    def __init__(self, httpd, log):
        self.httpd, self.log = httpd, log
        self.guard = threading.Lock()
        self.stop = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       name="nexo-server", daemon=True)
        self.thread.start()

    def background(self, timeout):
        from . import server

        initialized = threading.Event()
        errors = []

        def initialize():
            try:
                stop = server.start_background(self.httpd)
                # Startup may finish after its deadline and the window's exit.
                if self.stop.is_set() and stop is not None:
                    stop.set()
            except Exception as exc:
                errors.append(exc)
            finally:
                initialized.set()

        threading.Thread(target=initialize, name="nexo-startup", daemon=True).start()
        if not initialized.wait(timeout):
            raise RuntimeError("Background startup timed out")
        if errors:
            raise RuntimeError(f"Background startup failed: {errors[0]}")

    def halt(self, close=True):
        # shutdown() can itself block if serve_forever has failed or hung.
        shutdown = threading.Thread(target=self.httpd.shutdown, daemon=True,
                                    name="nexo-shutdown")
        shutdown.start()
        shutdown.join(3)
        if close:
            self.httpd.server_close()
        self.thread.join(3)
        if shutdown.is_alive() or self.thread.is_alive():
            raise RuntimeError("Server thread did not stop within 6 seconds")

    def watchdog(self, url):
        failures = 0
        while not self.stop.wait(30):
            healthy, reason = _wait_health(url, 3)
            failures = 0 if healthy else failures + 1
            if failures < 3:
                continue
            with self.guard:
                if self.stop.is_set():
                    return
                self.log.error("Server watchdog: three health failures: %s; restarting thread once", reason)
                try:
                    self.halt(close=False)
                    from . import server
                    queue = getattr(server, "_queue_thread", None)
                    if queue:
                        queue.join(3)
                        if queue.is_alive():
                            raise RuntimeError("Queue thread did not stop")
                    self.start()
                    self.background(10)
                    healthy, reason = _wait_health(url, 10)
                    if not healthy:
                        raise RuntimeError(reason)
                except Exception:
                    self.log.exception("Server watchdog recovery failed")
            return  # one recovery attempt per desktop process


def _log() -> logging.Logger:
    log_path = config.home() / "app.log"
    logging.basicConfig(filename=log_path, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    if sys.stdout is None or not sys.stdout.isatty():  # pythonw: no console
        sys.stdout = sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)
    return logging.getLogger("nexo.app")


def _already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/health", timeout=2) as res:
            health = json.loads(res.read(4096))
            return (health.get("app") == "nexo" and health.get("version") == __version__
                    and health.get("running_code") == runtime.RUNNING and not health.get("stale"))
    except (OSError, ValueError, AttributeError):
        return False


def _icon() -> str:
    return str(resources.files("nexo").joinpath("ui/nexo.ico"))


def run(port: int = 8765) -> None:
    log = _log()
    if sys.platform == "win32":
        # Own taskbar group and icon instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    lock = InstanceLock()
    httpd = dashboard = watchdog = None
    restart = False
    try:
        if not lock.acquire(0):
            # Allow the winner to publish its selected port before probing it.
            deadline = time.monotonic() + 3
            owner = None
            healthy, reason = False, "Instance has not published its listening port"
            while time.monotonic() < deadline:
                owner = lock.owner()
                if owner and owner["port"]:
                    url = f"http://127.0.0.1:{owner['port']}/"
                    healthy, reason = _wait_health(url, min(.5, max(.01, deadline - time.monotonic())))
                    if healthy:
                        break
                time.sleep(min(.05, max(0, deadline - time.monotonic())))
            if owner is None:
                raise RuntimeError("Another Nexo instance holds the startup lock without valid metadata")
            if healthy:
                log.info("dashboard already running on %s, attaching a window", url)
                _open_window(url, None, log)
                return
            log.error("Instance PID %s unresponsive: %s", owner['pid'], reason)
            if not _offer_replace(owner):
                return
            # Recheck after the dialog: never kill a different, newer owner.
            if lock.acquire(0):
                pass
            elif lock.owner() != owner:
                raise RuntimeError("Nexo's owner changed; reopen the app to attach")
            else:
                _terminate_instance(owner)
                deadline = time.monotonic() + 5
                while not lock.acquire(0):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Replaced instance did not release its lock")
                    time.sleep(.05)

        from . import server
        for candidate in range(port, port + PORT_TRIES):
            try:
                httpd = server.Server(("127.0.0.1", candidate), server.Handler)
                break
            except OSError as exc:
                log.warning("port %s busy: %s", candidate, exc)
        else:
            raise RuntimeError(f"Ports {port}-{port + PORT_TRIES - 1} are all in use")
        port = httpd.server_address[1]
        lock.write(port)
        url = f"http://127.0.0.1:{port}/"
        dashboard = Dashboard(httpd, log)
        dashboard.start()
        deadline = time.monotonic() + 10
        healthy, reason = _wait_health(url, 10)
        if not healthy:
            raise RuntimeError(f"Dashboard readiness timed out after 10 seconds: {reason}")
        dashboard.background(max(0, deadline - time.monotonic()))
        log.info("nexo %s dashboard serving on %s", __version__, url)
        watchdog = threading.Thread(target=dashboard.watchdog, args=(url,),
                                    name="nexo-watchdog", daemon=True)
        watchdog.start()
        _open_window(url, httpd, log)
        restart = bool(getattr(httpd, "restart_requested", False))
    except Exception as exc:
        log.exception("Desktop startup/run failed")
        _message(f"Nexo could not start: {exc}\n\nLog: {config.home() / 'app.log'}")
    finally:
        try:
            if dashboard:
                dashboard.stop.set()
                with dashboard.guard:
                    dashboard.halt()
                if watchdog:
                    watchdog.join(4)
                log.info("dashboard stopped")
            elif httpd:
                httpd.server_close()
        except Exception:
            restart = False
            log.exception("Dashboard shutdown failed; restart cancelled")
        finally:
            lock.close()
    if restart:
        launch("app", port)


def _open_window(url, httpd, log):
    try:
        _native_window(url, httpd, log)
    except Exception as exc:
        log.exception("native window failed (%s); falling back", exc)
        _fallback_window(url, httpd, log)


def launch(mode: str, port: int) -> None:
    """Use the same module entry point as the desktop shortcut, without a console."""
    executable = Path(sys.executable)
    windowless = executable.with_name("pythonw.exe")
    if sys.platform == "win32" and windowless.exists():
        executable = windowless
    subprocess.Popen(
        [str(executable), "-m", "nexo.cli", mode, "--port", str(port)],
        cwd=Path(__file__).resolve().parents[2], **HIDDEN,
    )


def _native_window(url: str, httpd, log) -> None:
    import webview

    window = webview.create_window(TITLE, url, width=1440, height=920, min_size=(960, 640),
                                   background_color="#141413", text_select=True)
    if httpd:
        def restart():
            httpd.restart_requested = True
            window.destroy()
        httpd.restart_callback = restart

    def on_shown():
        try:  # WinForms window: set the title-bar/taskbar icon
            import clr  # noqa: F401  (pythonnet, bundled with pywebview on Windows)
            from System.Drawing import Icon

            window.native.Icon = Icon(_icon())
        except Exception as exc:
            log.info("could not set window icon: %s", exc)

    def on_closing():
        from . import server

        terminal_count = sum(t["alive"] for t in server.terminals.manager.list())
        if httpd and (server._active or terminal_count):
            n = len(server._active)
            keep = not window.create_confirmation_dialog(
                "Work is still running",
                f"{n} agent task(s) and {terminal_count} terminal(s) are running. Closing the app stops them.\n\nClose anyway?")
            if keep:
                return False
        return True

    window.events.shown += on_shown
    window.events.closing += on_closing
    webview.start(gui="edgechromium" if sys.platform == "win32" else None,
                  private_mode=False, storage_path=str(config.home() / "webview"))


def _fallback_window(url: str, httpd, log) -> None:
    edge = shutil.which("msedge") or next(
        (p for p in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
                     Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")) if p.exists()), None)
    if edge:
        profile = config.home() / "edge-app"
        proc = subprocess.Popen([str(edge), f"--app={url}", f"--user-data-dir={profile}", "--window-size=1440,920"], **HIDDEN)
        if httpd:
            def restart():
                httpd.restart_requested = True
                proc.terminate()
            httpd.restart_callback = restart
        log.info("opened Edge app window (pid %s)", proc.pid)
        if httpd:
            proc.wait()  # own profile -> own process tree; returns when the window closes
        return
    import webbrowser

    webbrowser.open(url)
    if httpd:
        _message("The dashboard opened in your browser.\nClose this message to stop the dashboard.")


def _message(text: str) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x40)
    else:
        print(text)
