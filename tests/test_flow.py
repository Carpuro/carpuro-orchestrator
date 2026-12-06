import subprocess
import sys
from pathlib import Path

import pytest

from orch import agents, gitops, graph, store

FAKE = str(Path(__file__).with_name("fake_agent.py"))


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCH_HOME", str(tmp_path / "orch-home"))
    fake = agents.Agent(
        "fake",
        sys.executable,
        worker=lambda p, cwd: ([sys.executable, FAKE, "worker"], p),
        reviewer=lambda p, cwd: ([sys.executable, FAKE, "reviewer"], p),
    )
    monkeypatch.setitem(agents.AGENTS, "fake", fake)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return path


def test_approve_merges_into_base(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", "fake")
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval"
    assert row["verdict"] == "APPROVE"
    assert not (repo / "hello.txt").exists()

    graph.resume(task_id, "approve")
    assert store.get(task_id)["status"] == "merged"
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "hello\n"
    assert not Path(row["worktree"]).exists()
    assert "orch/" not in gitops.git("branch", cwd=repo)


def test_reject_discards_branch_and_worktree(repo):
    task_id = graph.start("Create hello.txt PLEASE_REJECT", repo, "fake", "fake")
    assert store.get(task_id)["verdict"] == "CHANGES"
    graph.resume(task_id, "reject")
    row = store.get(task_id)
    assert row["status"] == "rejected"
    assert not (repo / "hello.txt").exists()
    assert not Path(row["worktree"]).exists()


def test_revise_runs_worker_again_with_feedback(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    graph.resume(task_id, "revise", "make it say revised")
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval"
    assert (Path(row["worktree"]) / "hello.txt").read_text(encoding="utf-8") == "revised\n"
    graph.resume(task_id, "approve")
    assert (repo / "hello.txt").read_text(encoding="utf-8") == "revised\n"


def test_no_changes_finishes_without_approval(repo):
    task_id = graph.start("NOOP", repo, "fake", "fake")
    row = store.get(task_id)
    assert row["status"] == "no_changes"
    assert not Path(row["worktree"]).exists()


def test_merge_blocked_when_base_dirty(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    assert gitops.merge_blockers(repo, "main") is not None
