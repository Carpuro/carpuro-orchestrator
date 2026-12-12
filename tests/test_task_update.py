"""Task updates use real disposable Git repos and never a paid agent."""
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo import agents, gitops, graph, mergeflow, queueing, server, settings, store, trail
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


def checkpoint(task_id):
    saver = graph._saver()
    try:
        return dict(graph.build(saver).get_state(graph._thread(task_id)).values)
    finally:
        saver.conn.close()


@pytest.mark.parametrize("legacy_receipt", [False, True])
@pytest.mark.parametrize("integration", ["rebase", "merge"])
def test_neighboring_main_change_keeps_review_receipt_and_findings(repo, monkeypatch, legacy_receipt, integration):
    save(repo, "README.md", "first\n" + "middle\n" * 20 + "last\n")
    calls = []
    original = agents.run
    def counted(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)
    monkeypatch.setattr(agents, "run", counted)
    tid = task(repo)
    state = checkpoint(tid)
    wt = Path(state["worktree"])
    save(wt, "README.md", "task first\n" + "middle\n" * 20 + "last\n")
    state.update(graph.review(state))
    if legacy_receipt:
        state["reviewed_patch"] = gitops.task_patch_id(wt, "main", context=None)
    state["findings"] = [{"severity": "P3", "text": "Keep this finding", "status": "open"}]
    before = {k: state[k] for k in ("review", "verdict", "findings")}
    save(repo, "README.md", "first\nmiddle\nmain neighbor\n" + "middle\n" * 18 + "last\n")
    if integration == "merge":
        monkeypatch.setattr(gitops, "update_task", gitops.prepare_task_merge)
    reviewed_calls = calls.count("reviewer")
    result = graph._update_from_main(state, "rebase")
    assert {k: result[k] for k in before} == before
    assert result["reviewed_patch"] == gitops.task_patch_id(wt, "main")
    assert len(gitops.git("rev-list", "--parents", "-n", "1", "HEAD", cwd=wt).split()) == (3 if integration == "merge" else 2)
    assert calls.count("reviewer") == reviewed_calls
    assert any(e["summary"] == "Review kept (same change)" for e in trail.events(f"task:{tid}"))


def test_resolved_replacement_invalidates_reviewed_patch(repo, monkeypatch):
    tid, wt = conflict(repo, "task replacement\n", "main replacement\n")
    state = checkpoint(tid)
    state.update(graph.review(state))
    def resolve(*args, **kwargs):
        assert args[1] == "worker"
        (args[3] / "README.md").write_text("resolved replacement\n")
        return SimpleNamespace(exit_code=0)
    monkeypatch.setattr(agents, "run", resolve)
    result = graph._update_from_main(state, "resolve")
    assert result["verdict"] is None and result["review"] == ""
    assert result["findings"] == []
    assert any(e["summary"] == "Review needed again (change modified by conflict resolution)"
               for e in trail.events(f"task:{tid}"))


def test_affected_tests_include_names_imports_and_dependents(tmp_path):
    files = {
        "src/nexo/alpha.py": "VALUE = 1\n",
        "src/nexo/beta.py": "from . import alpha\n",
        "src/nexo/entry.py": "from . import beta\n",
        "tests/test_alpha_extra.py": "",
        "tests/test_importer.py": "from nexo.alpha import VALUE\n",
        "tests/test_dependent.py": "from nexo import beta\n",
        "tests/test_unrelated.py": "",
        "tests/test_owned.py": "",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    changed = {"src/nexo/alpha.py", "tests/test_owned.py"}
    expected = ["tests/test_alpha_extra.py", "tests/test_dependent.py", "tests/test_importer.py", "tests/test_owned.py"]
    assert graph._affected_tests(tmp_path, changed) == expected
    state = {"worktree": str(tmp_path), "opts": {"check_cmd": "python -m pytest -q"}}
    assert graph._update_check_command(state, changed) == 'python -m pytest -q ' + " ".join(f'"{p}"' for p in expected)
    for unknown in ("pyproject.toml", "tests/conftest.py", "src/nexo/missing.py", "src/nexo/__init__.py"):
        assert graph._affected_tests(tmp_path, {unknown}) is None
    state["opts"]["check_cmd"] = "python -m pytest -q && custom-check"
    assert graph._update_check_command(state, changed) == state["opts"]["check_cmd"]


@pytest.mark.parametrize("location", ["conftest.py", "tests/conftest.py", "tests/nested/conftest.py"])
@pytest.mark.parametrize("dependency", ["alpha", "beta"])
def test_affected_tests_fall_back_for_shared_fixture_dependencies(tmp_path, location, dependency):
    files = {
        "src/nexo/alpha.py": "VALUE = 1\n",
        "src/nexo/beta.py": "from nexo.alpha import VALUE\n",
        "tests/test_alpha.py": "",
        "tests/nested/test_consumer.py": "def test_value(shared_value):\n    assert shared_value == 1\n",
        location: ("import pytest\n\n@pytest.fixture\ndef shared_value():\n"
                   f"    from nexo.{dependency} import VALUE\n    return VALUE\n"),
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    changed = {"src/nexo/alpha.py"}
    # A matching test filename must not hide consumers of shared fixtures.
    assert graph._affected_tests(tmp_path, changed) is None
    command = "python -m pytest -q"
    state = {"worktree": str(tmp_path), "opts": {"check_cmd": command}}
    assert graph._update_check_command(state, changed) == command


@pytest.mark.parametrize("fixture_source", ["import pytest\n", "def broken(\n"])
def test_affected_tests_check_conftest_parseability(tmp_path, fixture_source):
    for name, content in {
        "src/nexo/alpha.py": "VALUE = 1\n",
        "tests/test_alpha.py": "",
        "tests/conftest.py": fixture_source,
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    expected = ["tests/test_alpha.py"] if fixture_source == "import pytest\n" else None
    assert graph._affected_tests(tmp_path, {"src/nexo/alpha.py"}) == expected


@pytest.mark.parametrize("fail_full", [False, True])
def test_update_selects_main_and_task_tests_then_full_suite_at_merge(repo, monkeypatch, fail_full):
    for name, content in {"src/nexo/alpha.py": "VALUE = 1\n", "tests/test_alpha.py": "",
                          "tests/test_owned.py": ""}.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        save(repo, name, content)
    tid = graph.start("Create FILE=tests/test_owned.py", repo, "fake", "fake")
    # The fake worker writes a task-owned test file; replace its text with Python.
    wt = Path(store.get(tid)["worktree"])
    save(wt, "tests/test_owned.py", "# task test\n")
    command = "python -m pytest -q"
    store.update(tid, options=json.dumps({"check_cmd": command}))
    save(repo, "src/nexo/alpha.py", "VALUE = 2\n")
    calls = []
    def check(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=int(fail_full and len(calls) == 2), stdout="result", stderr="")
    monkeypatch.setattr(graph, "run_check", check)
    graph.recover(tid, "rebase")
    assert calls == ['python -m pytest -q "tests/test_alpha.py" "tests/test_owned.py"']
    graph.resume(tid, "approve")
    assert calls == ['python -m pytest -q "tests/test_alpha.py" "tests/test_owned.py"', command]
    assert store.get(tid)["status"] == ("merge_failed" if fail_full else "merged")
    if fail_full:
        assert (repo / "tests/test_owned.py").read_text() == ""


@pytest.mark.parametrize("status", ["awaiting_approval", "merge_failed", "error", "failed"])
def test_clean_update_rebases_keeps_review_and_runs_checks(repo, monkeypatch, status):
    save(repo, ".gitignore", "count\n")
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
    queueing.rebase_pending(repo=str(repo))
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
    assert store.get(second)["rebase_pending"] == 1
    queueing.rebase_pending(repo=str(repo))
    row = store.get(second)
    assert row["status"] == "awaiting_approval"
    assert (Path(row["worktree"]) / "first.txt").exists()
    assert row["rebase_pending"] == 0
    assert gitops.git("rev-list", "--count", f"{row['branch']}..main", cwd=repo).strip() == "0"
    # The refreshed checkpoint still supports the owner's final approval.
    graph.resume(second, "approve")
    assert store.get(second)["status"] == "merged"


@pytest.mark.parametrize("kind", ["clean", "union", "conflict"])
def test_pending_update_runs_at_live_gate(repo, monkeypatch, kind):
    original_run, original_checks = agents.run, graph.checks
    calls = []

    def checks(state, **kwargs):
        calls.append("checks")
        return original_checks(state, **kwargs)

    def run(agent, role, prompt, cwd, log_path, **kwargs):
        result = original_run(agent, role, prompt, cwd, log_path, **kwargs)
        calls.append(role)
        if role == "reviewer":
            if kind == "clean":
                save(repo, "main.txt", "new main\n")
            else:
                save(Path(cwd), "README.md", "demo\ntask addition\n" if kind == "union" else "task replacement\n")
                save(repo, "README.md", "demo\nmain addition\n" if kind == "union" else "main replacement\n")
            queueing.after_merge(str(repo))
            assert store.all_tasks()[0]["rebase_pending"]
        return result

    monkeypatch.setattr(agents, "run", run)
    monkeypatch.setattr(graph, "checks", checks)
    task_id = task(repo)
    row = store.get(task_id)
    assert not row["rebase_pending"]
    assert calls.count("worker") == calls.count("reviewer") == 1
    assert row["status"] == ("merge_failed" if kind == "conflict" else "awaiting_approval")
    assert calls.count("checks") == (1 if kind == "conflict" else 2)
    saver = graph._saver()
    try:
        state = graph.build(saver).get_state(graph._thread(task_id))
        assert state.values["verdict"] == (None if kind == "union" else "APPROVE")
        assert bool(state.values.get("merge_unresolved")) == (kind == "conflict")
    finally:
        saver.conn.close()


def test_recovery_holds_shared_repo_lock(repo, monkeypatch):
    task_id = task(repo)
    save(repo, "main.txt", "new base\n")
    update = gitops.update_task
    observed = []

    def locked_update(*args):
        def probe():
            from nexo import operations
            try:
                with gitops._repo_lock(repo, blocking=False):
                    observed.append(True)
            except operations.Busy:
                observed.append(False)
        thread = threading.Thread(target=probe)
        thread.start()
        thread.join(timeout=2)
        return update(*args)

    monkeypatch.setattr(gitops, "update_task", locked_update)
    forbid_agents(monkeypatch)
    graph.recover(task_id, "rebase")
    assert observed == [False]
    assert store.get(task_id)["status"] == "awaiting_approval"


@pytest.mark.parametrize("failure", ["rev-list", "merge-tree"])
def test_approve_git_errors_are_actionable(repo, monkeypatch, failure):
    task_id = task(repo)
    from nexo import runtime
    monkeypatch.setattr(runtime, "require_current", lambda: None)
    original = gitops.git

    def fail(*args, **kwargs):
        if args[0] == failure:
            raise gitops.GitError("branch missing")
        return original(*args, **kwargs)

    monkeypatch.setattr(gitops, "git", fail)
    if failure == "merge-tree":
        def predict(*args):
            raise gitops.GitError("branch missing")
        monkeypatch.setattr(mergeflow, "predict_conflicts", predict)
    with pytest.raises(ValueError, match="Cannot merge yet:.*branch missing"):
        graph.check_decision(task_id, "approve")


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


def test_checks_card_is_informational_and_legacy_auto_resolve_is_ignored(repo):
    task_id = task(repo)
    store.update(task_id, check_status="failed")
    readiness = server._detail(task_id)["readiness"]
    check = next(c for c in readiness["checks"] if c["key"] == "checks")
    assert check["state"] == "warn" and "failed" in check["label"]
    assert readiness["ready"]
    assert "auto_resolve_conflicts" not in settings.save({"auto_resolve_conflicts": True})
    assert "auto_resolve_conflicts" not in settings.load()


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
    queueing.rebase_pending(repo=str(repo))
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
    ui_dir = Path(__file__).resolve().parents[1] / "src/nexo/ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    detail_js = (ui_dir / "js/detail.js").read_text(encoding="utf-8")
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.S) + [detail_js]
    recovery = "function mergeRecoveryBox(" + detail_js.split("function mergeRecoveryBox(", 1)[1].split("function attentionNote", 1)[0]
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
