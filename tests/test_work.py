import subprocess
from pathlib import Path

import pytest

from nexo import cli, gitops, graph, work


def _commit(wt: Path, name: str, text: str = "x\n") -> None:
    (wt / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=wt, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=A", "commit", "-q", "-m", name], cwd=wt, check=True)


def test_start_creates_isolated_worktree_and_branch(repo):
    item = work.start(repo, "claude", "Redesign the agents page")
    wt = Path(item["worktree"])
    assert wt.exists() and item["status"] == "active"
    assert item["branch"].startswith("nexo/claude/redesign-the-agents-page-")
    assert gitops.current_branch(repo) == "main"          # the main checkout is untouched
    with pytest.raises(ValueError):
        work.start(repo, "Claude Code", "x")               # agent ids are slugs
    with pytest.raises(ValueError):
        work.start(repo, "codex", "  ")                    # an intent is required


def test_files_touched_include_committed_and_uncommitted(repo):
    item = work.start(repo, "codex", "Add helpers")
    wt = Path(item["worktree"])
    _commit(wt, "a.py")
    (wt / "b.py").write_text("y\n", encoding="utf-8")
    (wt / "__pycache__").mkdir()
    (wt / "__pycache__" / "c.pyc").write_bytes(b"0")
    assert work.items(str(repo))[0]["files"] == ["a.py", "b.py"]


def test_overlapping_files_are_reported_both_ways(repo):
    a = work.start(repo, "claude", "Edit shared file")
    b = work.start(repo, "codex", "Also edit shared file")
    (Path(a["worktree"]) / "shared.js").write_text("1", encoding="utf-8")
    (Path(b["worktree"]) / "shared.js").write_text("2", encoding="utf-8")
    (Path(b["worktree"]) / "own.js").write_text("3", encoding="utf-8")
    rows = {r["id"]: r for r in work.items(str(repo))}
    assert rows[a["id"]]["conflicts"][0]["files"] == ["shared.js"]
    assert rows[b["id"]]["conflicts"][0]["agent"] == "claude"
    assert work.conflicts(str(repo))


def test_running_nexo_tasks_count_as_peers(repo):
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    graph.execute(task_id)                                  # pauses for approval with hello.txt changed
    item = work.start(repo, "claude", "Touch hello too")
    (Path(item["worktree"]) / "hello.txt").write_text("mine", encoding="utf-8")
    conflict = work.items(str(repo))[0]["conflicts"][0]
    assert conflict["with"] == f"task:{task_id}" and conflict["files"] == ["hello.txt"]


def test_submit_requires_commits_then_merge_lands_on_base(repo):
    item = work.start(repo, "claude", "Add feature file")
    wt = Path(item["worktree"])
    with pytest.raises(ValueError, match="Nothing to submit"):
        work.submit(item["id"])
    _commit(wt, "feature.txt")
    (wt / "feature.txt").write_text("changed but not committed", encoding="utf-8")
    with pytest.raises(ValueError, match="Commit your changes"):
        work.submit(item["id"])
    subprocess.run(["git", "checkout", "--", "feature.txt"], cwd=wt, check=True)
    assert work.submit(item["id"], "adds feature.txt")["status"] == "submitted"
    with pytest.raises(ValueError):
        work.abandon("nope")
    merged = work.merge(item["id"])
    assert merged["status"] == "merged" and (repo / "feature.txt").exists()
    assert not wt.exists() and "nexo/claude" not in gitops.git("branch", cwd=repo)
    assert work.items(str(repo)) == []                     # closed work leaves the board


def test_reopen_and_abandon(repo):
    item = work.start(repo, "kimi", "Try something")
    _commit(Path(item["worktree"]), "try.txt")
    work.submit(item["id"])
    assert work.reopen(item["id"])["status"] == "active"
    gone = work.abandon(item["id"])
    assert gone["status"] == "abandoned" and not Path(item["worktree"]).exists()
    assert not (repo / "try.txt").exists()


def test_for_path_finds_work_from_inside_its_worktree(repo):
    item = work.start(repo, "claude", "Nested lookup")
    sub = Path(item["worktree"]) / "src" / "deep"
    sub.mkdir(parents=True)
    assert work.for_path(sub)["id"] == item["id"]
    assert work.for_path(repo) is None


def test_cli_start_status_and_submit(repo, capsys, monkeypatch):
    cli.main(["work", "start", "--agent", "codex", "--repo", str(repo), "CLI flow"])
    out = capsys.readouterr().out
    item = work.items(str(repo))[0]
    assert item["worktree"] in out
    monkeypatch.chdir(item["worktree"])
    cli.main(["work", "status"])                            # id inferred from the folder
    assert item["id"] in capsys.readouterr().out
    _commit(Path(item["worktree"]), "cli.txt")
    cli.main(["work", "submit", "--note", "done"])
    assert work.get(item["id"])["status"] == "submitted"


def test_locked_worktree_folder_does_not_fail_the_merge(repo, monkeypatch):
    item = work.start(repo, "claude", "Locked folder")
    _commit(Path(item["worktree"]), "locked.txt")
    work.submit(item["id"])

    def locked(repo_, worktree):
        raise gitops.GitError("failed to delete: Permission denied")
    monkeypatch.setattr(gitops, "remove_worktree", locked)
    merged = work.merge(item["id"])
    assert merged["status"] == "merged" and "in use" in merged["note"]
    assert (repo / "locked.txt").exists()


def test_merge_finishes_bookkeeping_when_branch_already_merged(repo):
    item = work.start(repo, "codex", "Interrupted cleanup")
    _commit(Path(item["worktree"]), "done.txt")
    work.submit(item["id"])
    gitops.merge(repo, item["branch"], "merged by hand")      # merge happened, bookkeeping did not
    merged = work.merge(item["id"])
    assert merged["status"] == "merged"
    assert gitops.git("log", "--oneline", cwd=repo).count("merged by hand") == 1   # no second merge


def test_leftover_worktree_folder_is_reported_clearly(repo, monkeypatch):
    from nexo import workspace

    item = work.start(repo, "claude", "Leftover folder")
    wt = Path(item["worktree"])
    assert workspace.target(repo=str(wt)) == wt.resolve()          # a live worktree opens
    assert work.items(str(repo))[0]["exists"] is True
    (wt / ".git").unlink()                                           # what a locked, merged worktree leaves behind
    assert work.items(str(repo))[0]["exists"] is False
    with pytest.raises(ValueError, match="already merged or removed"):
        workspace.target(repo=str(wt))


def test_stacked_work_moves_to_main_when_its_base_is_merged(repo):
    first = work.start(repo, "claude", "First change")
    _commit(Path(first["worktree"]), "first.txt")
    stacked = work.start(repo, "claude", "Stacked change", base=first["branch"])
    _commit(Path(stacked["worktree"]), "stacked.txt")
    work.submit(first["id"])
    work.merge(first["id"])                                   # deletes first's branch
    moved = work.get(stacked["id"])
    assert moved["base"] == "main" and "base moved to main" in moved["note"]
    assert work.items(str(repo))[0]["activity"]["commits"][0]["subject"] == "stacked.txt"
    work.submit(stacked["id"])
    assert work.merge(stacked["id"])["status"] == "merged" and (repo / "stacked.txt").exists()


def test_missing_base_is_a_blocker_and_can_be_retargeted(repo):
    from nexo import mergeflow

    first = work.start(repo, "codex", "Base work")
    _commit(Path(first["worktree"]), "base.txt")
    stacked = work.start(repo, "codex", "On top", base=first["branch"])
    _commit(Path(stacked["worktree"]), "top.txt")
    work.submit(stacked["id"])
    gitops.cleanup_worktree(repo, Path(first["worktree"]), first["branch"])   # base vanished outside Nexo
    r = mergeflow.readiness(stacked["id"])
    assert not r["ready"] and r["checks"][0]["key"] == "base_missing" and r["suggested_base"] == "main"
    mergeflow.retarget(stacked["id"])
    assert work.get(stacked["id"])["base"] == "main"
