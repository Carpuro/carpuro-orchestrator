from pathlib import Path

import json
import pytest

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
    assert Path(row["worktree"]).exists()  # retained for Retry with instructions / Discard


def test_owner_revise_at_max_rounds_keeps_branch(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None, options={"max_rounds": 1})
    original = store.get(task_id)
    graph.resume(task_id, "revise", "make it say revised")
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval"
    assert row["rounds"] == 2
    assert row["branch"] == original["branch"]
    assert Path(row["worktree"]).exists()
    assert gitops.git("rev-parse", "--verify", row["branch"], cwd=repo).strip()
    assert (Path(row["worktree"]) / "hello.txt").read_text() == "revised\n"


def test_merge_blocked_when_base_dirty(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    assert gitops.merge_blockers(repo, "main") is not None


def conflicting_task(repo, task="Create hello.txt"):
    from nexo import settings
    settings.save({"auto_resolve_conflicts": False})  # these tests exercise owner recovery
    task_id = graph.start(task, repo, "fake", "fake")
    (repo / "hello.txt").write_text("owner version\n", encoding="utf-8")
    gitops.commit_all(repo, "Owner adds hello")
    return task_id


def test_conflicting_approval_leaves_main_unchanged(repo):
    task_id = conflicting_task(repo)
    head = gitops.git("rev-parse", "HEAD", cwd=repo)
    graph.resume(task_id, "approve")
    row = store.get(task_id)
    assert row["status"] == "merge_failed"
    assert json.loads(row["merge_conflicts"]) == ["hello.txt"]
    assert gitops.git("rev-parse", "HEAD", cwd=repo) == head
    assert gitops.git("status", "--porcelain", cwd=repo) == ""
    with pytest.raises(gitops.GitError):
        gitops.git("rev-parse", "--verify", "MERGE_HEAD", cwd=repo)


@pytest.mark.parametrize("fallback", [False, True])
def test_failed_real_merge_is_aborted(repo, monkeypatch, fallback):
    from nexo import mergeflow

    task_id = conflicting_task(repo)
    # Exercise the rollback when prediction misses a conflict (e.g. a race).
    monkeypatch.setattr(mergeflow, "predict_conflicts", lambda *args: [])
    original = gitops.git

    def git(*args, **kwargs):
        if fallback and args == ("merge", "--abort"):
            raise gitops.GitError("Abort unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr(gitops, "git", git)
    graph.resume(task_id, "approve")
    assert store.get(task_id)["status"] == "merge_failed"
    assert json.loads(store.get(task_id)["merge_conflicts"]) == ["hello.txt"]
    assert gitops.git("status", "--porcelain", cwd=repo) == ""
    with pytest.raises(gitops.GitError):
        gitops.git("rev-parse", "--verify", "MERGE_HEAD", cwd=repo)


def test_rebase_retry_merges_stale_nonconflicting_task(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    (repo / "new.txt").write_text("new base\n", encoding="utf-8")
    gitops.commit_all(repo, "Advance base")
    # Simulate a previous failed merge (e.g. main had been busy).
    store.update(task_id, status="merge_failed")
    graph.check_decision(task_id, "rebase")
    graph.recover(task_id, "rebase")
    assert store.get(task_id)["status"] == "merged"
    assert (repo / "hello.txt").exists()
    assert (repo / "new.txt").exists()


@pytest.mark.parametrize("action", ["rebase", "resolve"])
def test_recovery_prepares_markers_before_worker_and_completes_merge(repo, monkeypatch, action):
    from nexo import agents

    task_id = conflicting_task(repo, "Create hello.txt RESOLVE_REBASE")
    graph.resume(task_id, "approve")
    row = store.get(task_id)
    wt = Path(row["worktree"])
    main_head = gitops.git("rev-parse", "HEAD", cwd=repo)
    worker_head = gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    prompts = []
    original = agents.run

    def run(agent, role, prompt, *args, **kwargs):
        if role == "worker":
            prompts.append(prompt)
            assert gitops.merge_pending(wt)
            assert "<<<<<<<" in (wt / "hello.txt").read_text()
            assert "owner version" in (wt / "hello.txt").read_text()
            assert "hello.txt" in prompt and "Resolve the markers, do not run git" in prompt
            assert "you may run git" not in prompt.lower()
        return original(agent, role, prompt, *args, **kwargs)

    monkeypatch.setattr(agents, "run", run)
    graph.recover(task_id, action)
    row = store.get(task_id)
    assert len(prompts) == 1
    assert row["status"] == "awaiting_approval" and row["rounds"] == 2
    assert Path(row["worktree"]) == wt and row["verdict"] == "APPROVE"
    assert not gitops.merge_pending(wt)
    assert gitops.git("status", "--porcelain", cwd=wt) == ""
    parents = gitops.git("rev-list", "--parents", "-n", "1", "HEAD", cwd=wt).split()
    assert parents[1:] == [worker_head, main_head.strip()]
    assert (wt / "hello.txt").read_text() == "resolved: owner and worker\n"
    assert gitops.git("rev-parse", "HEAD", cwd=repo) == main_head
    assert gitops.git("status", "--porcelain", cwd=repo) == ""
    graph.resume(task_id, "approve")
    assert store.get(task_id)["status"] == "merged"


def test_legacy_unfinished_task_merge_can_be_recovered(repo):
    task_id = conflicting_task(repo, "Create hello.txt RESOLVE_REBASE")
    row = store.get(task_id)
    # Older Nexo versions ended the graph without aborting the real merge.
    graph.resume(task_id, "approve")
    with pytest.raises(gitops.GitError):
        gitops.git("merge", "--no-ff", "-m", "Legacy merge", row["branch"], cwd=repo)
    saver = graph._saver()
    try:
        graph.build(saver).update_state(graph._thread(task_id),
                                       {"round": 10, "opts": {"max_rounds": 10, "auto_merge": True}}, as_node="merge")
    finally:
        saver.conn.close()
    graph.recover(task_id, "resolve")
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert store.get(task_id)["rounds"] == 11
    assert gitops.git("status", "--porcelain", cwd=repo) == ""
    with pytest.raises(gitops.GitError):
        gitops.git("rev-parse", "--verify", "MERGE_HEAD", cwd=repo)
