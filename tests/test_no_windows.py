"""Every background process must start hidden (no terminal pop-ups in the desktop app)."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
ALLOWED = {"app.py"}  # the Edge fallback is a real, visible window


def test_every_subprocess_call_is_hidden():
    offenders = []
    for path in SRC.rglob("*.py"):
        if path.name in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"subprocess\.(run|Popen)\(", text):
            # inspect the call up to its closing parenthesis (calls here never nest deeper than a few lines)
            call = text[match.start(): text.find("\n)", match.start()) + 2 if "\n)" in text[match.start():match.start() + 600] else match.start() + 600]
            if "HIDDEN" not in call:
                line = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{path.relative_to(SRC)}:{line}")
    assert not offenders, f"subprocess calls without **HIDDEN: {offenders}"
