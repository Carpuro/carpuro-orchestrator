"""Desktop app: the dashboard in its own native window (WebView2 via pywebview).

- Reuses a dashboard already running on the port, otherwise serves it in-process.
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
import shutil
import subprocess
import sys
import threading
import urllib.request
from importlib import resources
from pathlib import Path

from . import __version__, config, runtime
from .proc import HIDDEN

APP_ID = "carpuro.nexo"
TITLE = "Nexo"
PORT_TRIES = 15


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
    url = f"http://127.0.0.1:{port}/"
    if sys.platform == "win32":
        # Own taskbar group and icon instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    httpd = None
    if _already_running(url):
        log.info("dashboard already running on %s, attaching a window", url)
    else:
        from . import server

        # The usual port may be held by something that is not a working Nexo
        # (another program, or an old window still open): use the next free one.
        for candidate in range(port, port + PORT_TRIES):
            url = f"http://127.0.0.1:{candidate}/"
            if candidate != port and _already_running(url):
                httpd = None
                log.info("found a running dashboard on %s, attaching a window", url)
                break
            try:
                httpd = server.Server(("127.0.0.1", candidate), server.Handler)
                break
            except OSError as exc:
                log.warning("port %s busy and not a Nexo dashboard: %s", candidate, exc)
        else:
            _message(f"Ports {port}-{port + PORT_TRIES - 1} are all in use.\n"
                     f"Close other Nexo windows, or start with: nexo app --port 9000")
            return
        if httpd:
            threading.Thread(target=httpd.serve_forever, name="nexo-server", daemon=True).start()
            server.start_background(httpd)
            log.info("nexo %s dashboard serving on %s", __version__, url)

    try:
        _native_window(url, httpd, log)
    except Exception as exc:  # no WebView2 / pywebview: degrade gracefully
        log.exception("native window failed (%s); falling back", exc)
        _fallback_window(url, httpd, log)
    finally:
        if httpd:
            httpd.shutdown()
            httpd.server_close()
            log.info("dashboard stopped")
            if getattr(httpd, "restart_requested", False):
                launch("app", httpd.server_address[1])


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
