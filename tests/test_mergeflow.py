import subprocess
from pathlib import Path

from nexo import coord, gitops, mergeflow, work

GIT = ["git", "-c", "user.email=a@b", "-c", "user.name=A"]


def _commit(path: Path, name: str, text: str) -> None:
    (path / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run(GIT + ["commit", "-q", "-m", f"edit {name}"], cwd=path, check=True)


def _states(result: dict) -> dict:
    return {c["key"]: c["state"] for c in result["checks"]}


def test_ready_when_committed_clean_and_conflict_free(repo):
    item = work.start(repo, "codex", "Clean change")
    _commit(Path(item["worktree"]), "new.txt", "x\n")
    work.submit(item["id"])
    r = mergeflow.readiness(item["id"])
    assert r["ready"] and r["summary"] == "Ready to merge"
    assert _states(r) == {"committed": "ok", "commits": "ok", "base": "ok", "conflicts": "ok"}


def test_blockers_uncommitted_and_dirty_main(repo):
    item = work.start(repo, "codex", "Dirty")
    wt = Path(item["worktree"])
    _commit(wt, "a.txt", "1\n")
    work.submit(item["id"])
    (wt / "b.txt").write_text("uncommitted\n", encoding="utf-8")
    (repo / "README.md").write_text("dirty main\n", encoding="utf-8")
    r = mergeflow.readiness(item["id"])
    assert not r["ready"]
    assert _states(r)["committed"] == "fail" and _states(r)["base"] == "fail"
    assert next(c for c in r["checks"] if c["key"] == "committed")["action"] == "ask_commit"


def test_conflicts_are_predicted_without_touching_files(repo):
    item = work.start(repo, "claude", "Edit README")
    _commit(Path(item["worktree"]), "README.md", "from the agent\n")
    work.submit(item["id"])
    _commit(repo, "README.md", "from main\n")                      # main moved on the same file
    r = mergeflow.readiness(item["id"])
    assert not r["ready"] and r["conflicts"] == ["README.md"] and r["behind"] == 1
    assert _states(r)["conflicts"] == "fail"
    assert (repo / "README.md").read_text(encoding="utf-8") == "from main\n"   # dry run only
    assert not (repo / ".git" / "MERGE_HEAD").exists()


def test_behind_without_conflicts_is_a_warning_and_rebase_fixes_it(repo):
    item = work.start(repo, "codex", "Own file")
    _commit(Path(item["worktree"]), "own.txt", "mine\n")
    work.submit(item["id"])
    _commit(repo, "other.txt", "main moved\n")
    r = mergeflow.readiness(item["id"])
    assert r["ready"] and r["summary"] == "Ready (with warnings)" and _states(r)["behind"] == "warn"
    assert mergeflow.rebase(item["id"])["ok"]
    assert "behind" not in _states(mergeflow.readiness(item["id"]))


def test_conflicting_rebase_is_undone_and_reported(repo):
    item = work.start(repo, "claude", "Conflict")
    wt = Path(item["worktree"])
    _commit(wt, "README.md", "agent\n")
    work.submit(item["id"])
    _commit(repo, "README.md", "main\n")
    head = gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    r = mergeflow.rebase(item["id"])
    assert not r["ok"] and r["conflicts"] == ["README.md"]
    assert gitops.git("rev-parse", "HEAD", cwd=wt).strip() == head          # rebase aborted cleanly


def test_ask_agent_sends_message_and_reopens(repo):
    item = work.start(repo, "codex", "Needs fixing")
    _commit(Path(item["worktree"]), "x.txt", "1\n")
    work.submit(item["id"])
    mergeflow.ask_agent(item["id"], "rebase", "README.md")
    assert work.get(item["id"])["status"] == "active"
    msg = coord.inbox(str(repo), "codex")[0]
    assert msg["sender"] == "owner" and "rebase onto main" in msg["body"]


def test_already_merged_work_offers_close(repo):
    item = work.start(repo, "claude", "Merged by hand")
    _commit(Path(item["worktree"]), "m.txt", "1\n")
    work.submit(item["id"])
    gitops.merge(repo, item["branch"], "manual")
    r = mergeflow.readiness(item["id"])
    assert r["ready"] and r["already_merged"]


def test_cached_readiness_recomputes_only_when_heads_move(repo, monkeypatch):
    item = work.start(repo, "codex", "Cache")
    _commit(Path(item["worktree"]), "c.txt", "1\n")
    work.submit(item["id"])
    calls = []
    real = mergeflow.readiness
    monkeypatch.setattr(mergeflow, "readiness", lambda wid: calls.append(wid) or real(wid))
    row = {**work.get(item["id"]), "files": ["c.txt"]}
    mergeflow.cached_readiness(row)
    mergeflow.cached_readiness(row)
    assert len(calls) == 1
    _commit(repo, "moved.txt", "main\n")
    mergeflow.cached_readiness(row)
    assert len(calls) == 2


def test_installed_version_is_read_from_disk():
    from nexo import __version__, server

    assert server._installed_version() == __version__
