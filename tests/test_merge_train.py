import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexo import gitops, merge_train, store


def task(repo, tmp_path, number, name=None, content=None, command="full-check"):
    task_id = f"{number:08x}"
    wt = tmp_path / f"task-{task_id}"
    branch = f"nexo/{task_id}"
    gitops.create_worktree(repo, wt, branch, "main")
    (wt / (name or f"{number}.txt")).write_text(content or str(number), encoding="utf-8")
    gitops.commit_all(wt, f"Task {number}")
    store.create(id=task_id, task=f"Task {number}", repo=str(repo), base="main",
                 branch=branch, worktree=str(wt), agent="fake", status="awaiting_approval",
                 options=json.dumps({"check_cmd": command}))
    merge_train.add(task_id)
    return task_id


def checker(monkeypatch, failing=None):
    calls = []
    def check(command, cwd, **kwargs):
        calls.append((command, cwd))
        bad = failing and (Path(cwd) / failing).exists()
        return SimpleNamespace(returncode=int(bool(bad)), stdout="failure detail" if bad else "green", stderr="")
    monkeypatch.setattr(merge_train, "run_check", check)
    # An accidental worker or reviewer call fails without spending tokens.
    from nexo import agents
    monkeypatch.setattr(agents, "get", lambda *a, **k: pytest.fail("Agent called by merge train"))
    return calls


def test_three_clean_tasks_one_check(repo, tmp_path, monkeypatch):
    ids = [task(repo, tmp_path, n) for n in (1, 2, 3)]
    calls = checker(monkeypatch)
    notifications = []
    monkeypatch.setattr(merge_train.queueing, "after_merge", lambda *a: notifications.append(a))
    merge_train.run(repo)
    assert len(calls) == len(notifications) == 1
    for n, task_id in enumerate(ids, 1):
        assert (repo / f"{n}.txt").exists()
        row = store.get(task_id)
        assert row["status"] == row["train_state"] == "merged"
    assert gitops.current_branch(repo) == "main"
    assert not gitops.git("branch", "--list", "nexo/train/*", cwd=repo).strip()


@pytest.mark.parametrize("command", [None, "", " \t "])
def test_missing_batch_check_blocks_before_integration(repo, tmp_path, monkeypatch, command):
    ids = [task(repo, tmp_path, n, command=command) for n in (1, 2, 3)]
    original = gitops.git("rev-parse", "main", cwd=repo).strip()
    calls = checker(monkeypatch)
    monkeypatch.setattr(gitops, "create_worktree", lambda *a: pytest.fail("Integration started without a check"))
    with pytest.raises(ValueError, match="full batch check command"):
        merge_train.run(repo)
    assert not calls
    assert gitops.git("rev-parse", "main", cwd=repo).strip() == original
    for task_id in ids:
        row = store.get(task_id)
        assert row["train_state"] == "queued"
        assert row["check_status"] != "passed"


def test_recovery_keeps_batch_check_after_command_task_ejected(repo, tmp_path, monkeypatch):
    bad = task(repo, tmp_path, 1)
    good = task(repo, tmp_path, 2, command=None)
    calls = checker(monkeypatch, "1.txt")
    merge_train.run(repo)
    assert len(calls) == 3
    assert all(command == "full-check" for command, _ in calls)
    assert store.get(bad)["train_state"] == "ejected"
    assert store.get(good)["train_state"] == "merged"


@pytest.mark.parametrize("bad", [1, 2, 3])
def test_check_outputs_do_not_block_recovery_or_enter_commits(repo, tmp_path, monkeypatch, bad):
    (repo / ".gitignore").write_text("ignored-output/\n", encoding="utf-8")
    gitops.commit_all(repo, "Ignore generated check output")
    ids = [task(repo, tmp_path, n) for n in (1, 2, 3)]
    # Cleanup must be confined to the disposable integration worktree.
    owner_output = repo / "owner-output.txt"
    owner_output.write_text("keep")
    task_output = Path(store.get(ids[0])["worktree"]) / "task-output.txt"
    task_output.write_text("keep")
    calls = []

    def check(command, cwd, **kwargs):
        wt = Path(cwd)
        assert not (wt / "report.json").exists()
        assert not (wt / "ignored-output").exists()
        calls.append(command)
        (wt / "report.json").write_text("generated")
        (wt / "ignored-output").mkdir()
        (wt / "ignored-output/cache.txt").write_text("generated")
        failed = (wt / f"{bad}.txt").exists()
        return SimpleNamespace(returncode=int(failed), stdout="failure detail" if failed else "green", stderr="")

    checker(monkeypatch)  # Guard against any agent invocation.
    monkeypatch.setattr(merge_train, "run_check", check)
    merge_train.run(repo)
    assert len(calls) > 1
    for n, task_id in enumerate(ids, 1):
        assert store.get(task_id)["train_state"] == ("ejected" if n == bad else "merged")
        assert (repo / f"{n}.txt").exists() == (n != bad)
    tracked = gitops.git("ls-tree", "-r", "--name-only", "main", cwd=repo).splitlines()
    assert "report.json" not in tracked
    assert "ignored-output/cache.txt" not in tracked
    assert owner_output.read_text() == task_output.read_text() == "keep"


@pytest.mark.parametrize("bad", [1, 2, 3])
def test_failing_task_ejected_rest_continue(repo, tmp_path, monkeypatch, bad):
    ids = [task(repo, tmp_path, n) for n in (1, 2, 3)]
    calls = checker(monkeypatch, f"{bad}.txt")
    merge_train.run(repo)
    assert len(calls) > 1
    for n, task_id in enumerate(ids, 1):
        row = store.get(task_id)
        assert row["train_state"] == ("ejected" if n == bad else "merged")
        assert (repo / f"{n}.txt").exists() == (n != bad)
    from nexo import config
    assert any("failure detail" in p.read_text() for p in config.logs_dir(ids[bad-1]).glob("train-*.log"))


def test_conflict_ejected_without_agents(repo, tmp_path, monkeypatch):
    first = task(repo, tmp_path, 1, "README.md", "first\n")
    conflict = task(repo, tmp_path, 2, "README.md", "second\n")
    last = task(repo, tmp_path, 3)
    calls = checker(monkeypatch)
    merge_train.run(repo)
    row = store.get(conflict)
    assert row["train_state"] == "ejected"
    assert row["rebase_state"] == "needs conflict resolution"
    assert json.loads(row["merge_conflicts"]) == ["README.md"]
    assert store.get(first)["status"] == store.get(last)["status"] == "merged"
    assert len(calls) == 1
    assert (repo / "README.md").read_text() == "first\n"
    assert Path(row["worktree"]).exists()


def test_base_moves_during_checks_requeues(repo, tmp_path, monkeypatch):
    task_id = task(repo, tmp_path, 1)
    def check(*args, **kwargs):
        (repo / "owner.txt").write_text("owner")
        gitops.commit_all(repo, "Owner changed base")
        return SimpleNamespace(returncode=0, stdout="green", stderr="")
    monkeypatch.setattr(merge_train, "run_check", check)
    with pytest.raises(ValueError, match="Base advanced"):
        merge_train.run(repo)
    assert store.get(task_id)["train_state"] == "queued"
    assert not (repo / "1.txt").exists()


def test_queue_is_idempotent_and_rejects_dirty(repo, tmp_path):
    task_id = task(repo, tmp_path, 1)
    merge_train.add(task_id)
    row = store.get(task_id)
    store.update(task_id, status="awaiting_approval", train_state=None)
    (Path(row["worktree"]) / "dirty").write_text("dirty")
    with pytest.raises(ValueError, match="Commit or resolve"):
        merge_train.add(task_id)


def test_real_check_process(repo, tmp_path):
    task_id = task(repo, tmp_path, 1, command=f'"{sys.executable}" -c "print(123)"')
    merge_train.run(repo)
    assert store.get(task_id)["status"] == "merged"


def test_changed_task_requires_new_approval(repo, tmp_path, monkeypatch):
    task_id = task(repo, tmp_path, 1)
    wt = Path(store.get(task_id)["worktree"])
    (wt / "unapproved.txt").write_text("new commits")
    gitops.commit_all(wt, "Changed after approval")
    calls = checker(monkeypatch)
    merge_train.run(repo)
    assert not calls
    assert store.get(task_id)["train_state"] == "ejected"
    assert not (repo / "unapproved.txt").exists()


def test_ui_and_routes():
    root = Path(__file__).parents[1] / "src/nexo"
    detail = (root / "ui/js/detail.js").read_text(encoding="utf-8")
    objective = (root / "ui/interface.js").read_text(encoding="utf-8")
    assert "Add to merge train" in detail and "Run merge train" in detail
    assert "Merge train: ${d.train_state}" in detail
    assert "Approve all ready" in objective
    from nexo.server import TASK_PATH
    assert TASK_PATH.match("/api/tasks/12345678/train_add")
    assert TASK_PATH.match("/api/tasks/12345678/train_run")
