"""Subprocess options shared by every background command.

The desktop app runs under pythonw.exe (no console). On Windows, each console
program it starts (git, claude, codex, kimi, check commands) would otherwise
open its own terminal window. CREATE_NO_WINDOW gives the child a hidden console,
which its own children inherit, so nothing pops up.
"""

from __future__ import annotations

import subprocess
import sys

HIDDEN: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
