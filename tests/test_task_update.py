"""Task updates use real disposable Git repos and never a paid agent."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo import agents, gitops, graph, mergeflow, queueing, server, store
from nexo.proc import HIDDEN


def save(repo, name, data):
    (repo / name).write_text(data, encoding="utf-8")
    gitops.commit_all(repo, "fixture change")


def task(repo, **kwargs):
    return graph.start("Create hello.txt", repo, "fake", "fake", **kwargs)


def forbid_agents(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Update must not call an agent")
    monkeypatch.setattr(agents, "run", fail)


@pytest.mark.parametrize("status", ["awaiting_approval", "merge_failed", "error", "failed"])
def test_clean_update_rebases_keeps_review_and_runs_checks(repo, monkeypatch, status):
    command = f'"{sys.executable}" -c "from pathlib import Path; p=Path(\'count\'); p.write_text(str(int(p.read_text())+1) if p.exists() else \'1\')"'
    task_id = task(repo, options={"check_cmd": command})
    row = store.get(task_id)
    wt = Path(row["worktree"])
    # The check's counter is deliberately excluded from Git status.
    exclude = Path(gitops.git("rev-parse", "--git-path", "info/exclude", cwd=wt).strip())
    if not exclude.is_absolute():
        exclude = wt / exclude
    with exclude.open("a", encoding="utf-8") as out:
        out.write("\ncount\n")
    save(repo, "main.txt", "new base\n")
    store.update(task_id, status=status)
    for action in ("rebase", "resolve"):
        assert graph.check_decision(task_id, action)["id"] == task_id
    forbid_agents(monkeypatch)
    graph.recover(task_id, "rebase")
    updated = store.get(task_id)
    assert updated["status"] == "awaiting_approval"
    assert updated["verdict"] == row["verdict"] == "APPROVE"
    assert updated["check_status"] == "passed"
    assert (wt / "count").read_text() == "2"
    assert gitops.git("rev-parse", "HEAD^", cwd=wt) == gitops.git("rev-parse", "main", cwd=repo)
    assert mergeflow.item_readiness(dict(updated), task=True)["behind"] == 0


def conflict(repo, ours, theirs):
    task_id = task(repo)
    row = store.get(task_id)
    save(Path(row["worktree"]), "README.md", ours)
    save(repo, "README.md", theirs)
    return task_id, Path(row["worktree"])


def test_both_added_conflict_uses_no_agent(repo, monkeypatch):
    task_id, wt = conflict(repo, "demo\ntask addition\n", "demo\nmain addition\n")
    forbid_agents(monkeypatch)
    graph.recover(task_id, "resolve")
    assert store.get(task_id)["status"] == "awaiting_approval"
    content = (wt / "README.md").read_text()
    assert "task addition" in content and "main addition" in content
    assert "<<<<<<<" not in content
    assert not gitops.merge_pending(wt)


def test_real_conflict_one_scoped_attempt_then_needs_owner(repo, monkeypatch):
    task_id, wt = conflict(repo, "task replacement\n", "main replacement\n")
    calls = []
    def run(agent, role, prompt, cwd, log_path, **kwargs):
        calls.append(prompt)
        assert cwd != wt and not (cwd / ".git").exists()
        assert "README.md" in prompt and "Create hello.txt" not in prompt
        assert kwargs["opts"]["permission"] == "edit"
        return SimpleNamespace(exit_code=0, output="unable to resolve")
    monkeypatch.setattr(agents, "run", run)
    graph.recover(task_id, "resolve")
    assert len(calls) == 1
    row = store.get(task_id)
    assert row["status"] == "merge_failed" and "Needs owner" in row["note"]
    assert json.loads(row["merge_conflicts"]) == ["README.md"]


def test_automatic_conflict_does_not_call_agent(repo, monkeypatch):
    task_id, wt = conflict(repo, "task replacement\n", "main replacement\n")
    forbid_agents(monkeypatch)
    queueing.after_merge(str(repo))
    row = store.get(task_id)
    assert row["status"] == "merge_failed"
    assert json.loads(row["merge_conflicts"]) == ["README.md"]
    assert gitops.merge_pending(wt)


def test_auto_update_after_another_task_merges(repo, monkeypatch):
    first = graph.start("Create FILE=first.txt", repo, "fake", "fake")
    second = task(repo)
    forbid_agents(monkeypatch)
    graph.resume(first, "approve")
    assert store.get(first)["status"] == "merged"
    row = store.get(second)
    assert row["status"] == "awaiting_approval"
    assert (Path(row["worktree"]) / "first.txt").exists()
    assert row["rebase_pending"] == 0
    assert gitops.git("rev-list", "--count", f"{row['branch']}..main", cwd=repo).strip() == "0"
    # The refreshed checkpoint still supports the owner's final approval.
    graph.resume(second, "approve")
    assert store.get(second)["status"] == "merged"


def test_approve_behind_reports_recovery_and_live_readiness(repo, monkeypatch):
    task_id = task(repo)
    save(repo, "new.txt", "main advanced\n")
    from nexo import runtime
    monkeypatch.setattr(runtime, "require_current", lambda: None)
    with pytest.raises(ValueError, match="Behind main by 1 commits.*Update from main"):
        graph.check_decision(task_id, "approve")
    detail = server._detail(task_id)
    assert detail["readiness"]["behind"] == 1
    assert not detail["readiness"]["ready"]
    assert any(c["key"] == "checks" for c in detail["readiness"]["checks"])


@pytest.mark.parametrize("action", ["rebase", "resolve"])
def test_http_reserved_status_can_recover(repo, monkeypatch, action):
    task_id = task(repo)
    save(repo, "main.txt", "new base\n")
    store.update(task_id, status=f"{action}…")
    forbid_agents(monkeypatch)
    graph.recover(task_id, action)
    assert store.get(task_id)["status"] == "awaiting_approval"


def test_successful_agent_resolution_stops_at_approval(repo, monkeypatch):
    task_id, wt = conflict(repo, "task replacement\n", "main replacement\n")
    calls = []
    def run(agent, role, prompt, cwd, log_path, **kwargs):
        calls.append(role)
        (cwd / "README.md").write_text("both intentions\n")
        return SimpleNamespace(exit_code=0)
    monkeypatch.setattr(agents, "run", run)
    graph.recover(task_id, "resolve")
    assert calls == ["worker"]
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert store.get(task_id)["verdict"] is None
    assert (wt / "README.md").read_text() == "both intentions\n"
    assert not gitops.merge_pending(wt)


def test_auto_union_after_merge_uses_zero_tokens(repo, monkeypatch):
    task_id, wt = conflict(repo, "demo\ntask addition\n", "demo\nmain addition\n")
    forbid_agents(monkeypatch)
    queueing.after_merge(str(repo))
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert "main addition" in (wt / "README.md").read_text()
    assert not gitops.merge_pending(wt)


def test_union_leaves_replacement_hunk_for_owner(repo):
    save(repo, "README.md", "first\n" + "middle\n" * 30 + "last\n")
    task_id, wt = conflict(repo, "first\ninsert task\n" + "middle\n" * 30 + "task replacement\n",
                           "first\ninsert main\n" + "middle\n" * 30 + "main replacement\n")
    assert gitops.update_task(wt, "main") == ["README.md"]
    text = (wt / "README.md").read_text()
    assert "insert task" in text and "insert main" in text
    assert text.count("<<<<<<<") == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_recovery_buttons_post_inline_and_dashboard_parses():
    page = Path(__file__).resolve().parents[1] / "src/nexo/ui/index.html"
    html = page.read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.S)
    recovery = "function mergeRecoveryBox(" + html.split("function mergeRecoveryBox(", 1)[1].split("function attentionNote", 1)[0]
    code = "\n".join("new Function(" + json.dumps(s) + ");" for s in scripts)
    code += recovery + r'''
const assert = require('node:assert/strict');
function el(tag,cls,text) { return {tag,textContent:text || '',children:[],append(...xs){this.children.push(...xs);}}; }
const calls=[]; async function post(url,body){calls.push(url);} async function refresh(){}
const d={id:'abcd',base:'main',readiness:{behind:3,conflicts:['src/a.py']}};
const box=mergeRecoveryBox(d), buttons=box.children.filter(n=>n.tag==='button');
assert.match(box.children[0].textContent,/Behind main by 3 commits.*conflicts in src\/a.py/);
assert.deepEqual(buttons.map(n=>n.textContent),['Update from main','Resolve conflicts']);
(async()=>{
  await buttons[0].onclick(); await buttons[1].onclick();
  assert.deepEqual(calls,['/api/tasks/abcd/rebase','/api/tasks/abcd/resolve']);
})().catch(e=>{console.error(e);process.exitCode=1;});
'''
    proc = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert proc.returncode == 0, proc.stderr
