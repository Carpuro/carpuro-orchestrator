"""Desktop app: the dashboard in its own native window (WebView2 via pywebview).

- Reuses a dashboard already running on the port, otherwise serves it in-process.
- Closing the window stops the in-process server; if agent tasks are still
  running, it asks first (closing would interrupt them).
- Falls back to Edge app mode, then the default browser, if no native window
  is available.
- Launched with pythonw.exe from the Desktop shortcut, so output goes to
  ~/.orch/app.log instead of a console.
"""

from __future__ import annotations

import ctypes
import logging
import shutil
import subprocess
import sys
import threading
import urllib.request
from importlib import resources
from pathlib import Path

from . import __version__, config

APP_ID = "carpuro.orchestrator"
TITLE = "Orchestrator"


def _log() -> logging.Logger:
    log_path = config.home() / "app.log"
    logging.basicConfig(filename=log_path, level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    if sys.stdout is None or not sys.stdout.isatty():  # pythonw: no console
        sys.stdout = sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)
    return logging.getLogger("orch.app")


def _already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as res:
            return "orch · dashboard" in res.read(4000).decode("utf-8", "replace")
    except OSError:
        return False


def _icon() -> str:
    return str(resources.files("orch").joinpath("ui/orch.ico"))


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

        try:
            httpd = server.Server(("127.0.0.1", port), server.Handler)
        except OSError as exc:
            log.error("port %s busy and not an orch dashboard: %s", port, exc)
            _message(f"Port {port} is used by another program.\nClose it or start with: orch app --port 8775")
            return
        threading.Thread(target=httpd.serve_forever, name="orch-server", daemon=True).start()
        log.info("orch %s dashboard serving on %s", __version__, url)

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


def _native_window(url: str, httpd, log) -> None:
    import webview

    window = webview.create_window(TITLE, url, width=1440, height=920, min_size=(960, 640),
                                   background_color="#141413", text_select=True)

    def on_shown():
        try:  # WinForms window: set the title-bar/taskbar icon
            import clr  # noqa: F401  (pythonnet, bundled with pywebview on Windows)
            from System.Drawing import Icon

            window.native.Icon = Icon(_icon())
        except Exception as exc:
            log.info("could not set window icon: %s", exc)

    def on_closing():
        from . import server

        if httpd and server._active:
            n = len(server._active)
            keep = not window.create_confirmation_dialog(
                "Tasks are still running",
                f"{n} agent task(s) are running. Closing the app stops them.\n\nClose anyway?")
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
        proc = subprocess.Popen([str(edge), f"--app={url}", f"--user-data-dir={profile}", "--window-size=1440,920"])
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
