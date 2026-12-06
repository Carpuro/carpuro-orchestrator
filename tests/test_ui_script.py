"""The dashboard's inline script must parse (catches broken escapes in edits)."""

import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "src" / "nexo" / "ui" / "index.html"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_script_parses():
    html = PAGE.read_text(encoding="utf-8")
    script = html.split("<script>")[1].split("</script>")[0]
    check = "const src = require('fs').readFileSync(0, 'utf8'); new Function(src);"
    proc = subprocess.run(["node", "-e", check], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
