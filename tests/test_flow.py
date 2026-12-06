from pathlib import Path

from nexo import gitops, graph, store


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
    assert "nexo/" not in gitops.git("branch", cwd=repo)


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
    assert "worker done" in row["note"]
    assert not Path(row["worktree"]).exists()


def test_merge_blocked_when_base_dirty(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    assert gitops.merge_blockers(repo, "main") is not None
