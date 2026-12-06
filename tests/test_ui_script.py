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
    for file in [PAGE.with_name("workspace.js"), PAGE.parent / "vendor" / "xterm.js"]:
        proc = subprocess.run(["node", "-e", check], input=file.read_text(encoding="utf-8"), capture_output=True, text=True, encoding="utf-8")
        assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_usage_cards_render_cached_unknown_and_limited_data():
    html = PAGE.read_text(encoding="utf-8")
    functions = "function usageBars" + html.split("function usageBars", 1)[1].split("const yesNo", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function el(tag, cls, text) {
  return {tag, cls, text, style: {}, children: [], append(...items) { this.children.push(...items); }};
}
const fmtTime = x => x || 'never';
let usageLoaded = 0;
let usageData = {agents: {
  codex: {level: 'reserve', source: 'cache', windows: [{name: '5-hour', used: 110}], runs_today: 1},
  kimi: {level: 'unknown', windows: [], runs_today: 3},
  claude: {level: 'limited', limited: {until: 'tomorrow'}, windows: [], runs_today: 2}
}};
''' + functions + r'''
const known = usageBars('codex');
assert.equal(known.cls, 'usage reserve');
assert.equal(known.children[1].children[0].style.width, '100%');
assert.equal(usageBars('kimi').children[0].children[0].text, 'Usage not reported');
assert.equal(usageBars('kimi').children[0].children[1].text, '3 runs today');
assert.match(usageBars('claude').children[0].text, /Limit reached/);
assert.equal(usageBars('missing').textContent, 'Usage unavailable');
'''
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
