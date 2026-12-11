"""Real isolated repos, fake CLIs and barriers; no production state or tokens."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from nexo import agents, config, gitops, graph, operations, queueing, server, store, trail
from nexo.proc import HIDDEN


def until(predicate, seconds=25):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "Synchronization barrier timed out"
        time.sleep(.02)


@contextmanager
def background(fn, *args, **kwargs):
    errors = []
    def run():
        try:
            fn(*args, **kwargs)
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        yield thread
    finally:
        thread.join(35)
        assert not thread.is_alive(), "Lifecycle did not finish"
        if errors:
            raise errors[0]


@contextmanager
def child(code, *args):
    env = {**os.environ, "PYTHONPATH": str(Path(graph.__file__).resolve().parents[1])}
    proc = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **HIDDEN)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        stdout, stderr = proc.communicate(timeout=10)
        assert proc.returncode in (0, 7), stdout + stderr


HOLD_LOCK = """
import os,sys,time
from pathlib import Path
from nexo import operations
key,ready,release,crash=sys.argv[1:]
with operations.lock(key):
    Path(ready).write_text('ready')
    while not Path(release).exists(): time.sleep(.02)
    if crash == 'yes': os._exit(7)
"""


@pytest.mark.parametrize("crash", [False, True])
def test_task_exclusion_across_processes_and_crash_release(repo, tmp_path, crash):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    ready, release = tmp_path / "ready", tmp_path / "release"
    before = dict(store.get(tid))
    with child(HOLD_LOCK, f"task:{tid}", ready, release, "yes" if crash else "no") as proc:
        until(ready.exists)
        try:
            for action in [lambda: graph.recover(tid, "rebase"), lambda: graph.recover(tid[:4], "rebase"),
                           lambda: graph.resume(tid, "approve")]:
                with pytest.raises(operations.Busy):
                    action()
            assert dict(store.get(tid)) == before
            # A second process cannot steal the live operation either.
            code = "from nexo import graph,operations; import sys\ntry: graph.recover(sys.argv[1],'rebase')\nexcept operations.Busy: sys.exit(0)\nsys.exit(9)"
            with child(code, tid) as contender:
                assert contender.wait(15) == 0
        finally:
            release.touch()
        proc.wait(10)
    graph.recover(tid, "rebase")
    assert store.get(tid)["status"] == "awaiting_approval"


def test_repository_exclusion_is_shared_by_worktrees(repo, tmp_path):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    wt = Path(store.get(tid)["worktree"])
    common = (repo / gitops.git("rev-parse", "--git-common-dir", cwd=repo).strip()).resolve()
    ready, release = tmp_path / "ready", tmp_path / "release"
    entered = threading.Event()
    def lock_worktree():
        with gitops._repo_lock(wt):
            entered.set()
    with child(HOLD_LOCK, "repo:" + str(common).casefold(), ready, release, "no") as proc:
        until(ready.exists)
        with background(lock_worktree):
            assert not entered.wait(.2)
            release.touch()
        proc.wait(10)
    assert entered.is_set()


def set_command(tid, cmd):
    store.update(tid, options=json.dumps({"check_cmd": cmd, "auto_fix": False}))


def counter_command(tmp_path, *, fail=False):
    script, counter = tmp_path / "check.py", tmp_path / "count"
    script.write_text("from pathlib import Path\nimport sys\np=Path(sys.argv[1])\n"
                      "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
                      + ("sys.exit(1)\n" if fail else ""))
    return f'"{sys.executable}" "{script}" "{counter}"', counter


@pytest.mark.parametrize("fail", [False, True])
def test_identical_state_reuses_success_and_failure_but_new_base_checks_once(repo, tmp_path, fail):
    tid = graph.start("Create hello.txt", repo, "fake", "fake")
    command, count = counter_command(tmp_path, fail=fail)
    set_command(tid, command)
    graph.recover(tid, "rebase")
    for _ in range(3):
        graph.recover(tid, "rebase")
    assert count.read_text() == "1"
    assert store.get(tid)["check_status"] == ("failed" if fail else "passed")
    # Three merge notifications for one genuinely new integrated state.
    (repo / "new-base.txt").write_text("new integration dependency")
    gitops.commit_all(repo, "Advance base")
    for _ in range(3):
        queueing.after_merge(str(repo))
    assert count.read_text() == "1"  # merge notification never runs checks
    queueing.rebase_pending(repo=str(repo))
    graph.recover(tid, "rebase")
    assert count.read_text() == "2"
    events = trail.events(f"task:{tid}")
    assert sum(e["kind"] == "check_started" for e in events) == 2
    assert sum(e["kind"] == "check_reused" for e in events) == 4
    assert store.get(tid)["verdict"] == "APPROVE"
    # Command/timeout changes invalidate identity even if tree and base match.
    opts = store.options(store.get(tid))
    opts["timeout_min"] = 2
    store.update(tid, options=json.dumps(opts))
    graph.recover(tid, "rebase")
    assert count.read_text() == "3"
    set_command(tid, command + " changed-option")
    graph.recover(tid, "rebase")
    assert count.read_text() == "4"


def test_merge_during_check_cannot_rewrite_tree_and_newer_request_survives(repo, tmp_path):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    ready, release = tmp_path / "ready", tmp_path / "release"
    command, count = counter_command(tmp_path)
    script = tmp_path / "check.py"
    script.write_text(script.read_text() + "import time\n"
                      + f"Path({str(ready)!r}).touch()\n"
                      + f"while not Path({str(release)!r}).exists(): time.sleep(.02)\n")
    set_command(tid, command)
    wt = Path(store.get(tid)["worktree"])
    before = gitops.git("rev-parse", "HEAD", cwd=wt)
    try:
        with background(graph.recover, tid, "rebase"):
            until(ready.exists)
            (repo / "new-base.txt").write_text("new base")
            gitops.commit_all(repo, "Advance base while checks run")
            for _ in range(3):
                queueing.after_merge(str(repo))
                queueing.rebase_pending(repo=str(repo))
            with pytest.raises(operations.Busy):
                graph.recover(tid, "rebase")
            code = "from nexo import graph,operations; import sys\ntry: graph.recover(sys.argv[1],'rebase')\nexcept operations.Busy: sys.exit(0)\nsys.exit(9)"
            with child(code, tid) as contender:
                assert contender.wait(15) == 0
            assert gitops.git("rev-parse", "HEAD", cwd=wt) == before
            assert not (wt / "new-base.txt").exists()
            release.touch()
    finally:
        release.touch()
    assert store.get(tid)["rebase_pending"]
    queueing.rebase_pending(repo=str(repo))
    assert count.read_text() == "2"
    assert (wt / "new-base.txt").exists()
    assert not store.get(tid)["rebase_pending"]


def test_other_merge_preserves_live_worker_summary_edits_pid_and_round(repo, tmp_path, monkeypatch):
    other = graph.start("Create FILE=other.txt", repo, "fake", None)
    tid = graph.create("Create FILE=worker.txt", repo, "fake", None)
    ready, release = tmp_path / "ready", tmp_path / "release"
    monkeypatch.setenv("NEXO_FAKE_READY", str(ready))
    monkeypatch.setenv("NEXO_FAKE_RELEASE", str(release))
    wt = Path(store.get(tid)["worktree"])
    try:
        with background(graph.execute, tid):
            until(ready.exists)
            pid = int(ready.read_text())
            identity = operations.process_identity(pid)
            before = gitops.git("rev-parse", "HEAD", cwd=wt)
            graph.resume(other, "approve")
            for _ in range(3):
                queueing.rebase_pending(repo=str(repo))
            assert (wt / "worker.txt").read_text() == "hello\n"
            assert gitops.git("rev-parse", "HEAD", cwd=wt) == before
            assert operations.process_identity(pid) == identity
            row = store.get(tid)
            assert row["rounds"] == 1 and row["status"].startswith("working")
            assert "process exited" not in (config.logs_dir(tid) / "worker-1.log").read_text()
            # A second app startup cannot interrupt/replay a still-owned worker.
            server._recover_orphans()
            assert store.get(tid)["status"].startswith("working")
            release.touch()
    finally:
        release.touch()
    assert store.get(tid)["status"] == "awaiting_approval"
    assert store.get(tid)["rounds"] == 1
    events = trail.events(f"task:{tid}")
    assert sum(e["kind"] == "process_exited" for e in events) == 1
    assert sum(e["kind"] == "finished" and e["actor"] == "worker" for e in events) == 1
    with pytest.raises(ValueError, match="already executed"):
        graph.execute(tid)


def test_orphaned_live_or_unknown_agent_never_replays(repo, tmp_path, monkeypatch):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    process_file = config.logs_dir(tid) / "worker-2.process.json"
    for data in ({"state": "running", "pid": os.getpid(), "identity": operations.process_identity(os.getpid())},
                 {"state": "spawning"}):
        operations.receipt(process_file, **data)
        store.update(tid, status="working (round 2)")
        monkeypatch.setattr(graph, "work", lambda s: pytest.fail("Worker replayed"))
        server._recover_orphans()
        assert store.get(tid)["status"] == "interrupted"
        assert store.get(tid)["note"]
        with pytest.raises(operations.Busy):
            graph.retry(tid)


def test_large_unread_prompt_is_supervised_and_receipt_records_exit(tmp_path):
    def command(*args):
        return [sys.executable, "-c", "import time; print('summary',flush=True); time.sleep(30)"], "x" * 2_000_000
    agent = agents.Agent("unread", sys.executable, command, command)
    result = agents.run(agent, "worker", "unused", tmp_path, tmp_path / "worker.log", timeout=1)
    assert result.timed_out
    data = json.loads((tmp_path / "worker.process.json").read_text())
    assert data["state"] == "exited" and data["timed_out"]


def test_mutation_during_check_is_failed_and_not_cached(repo, tmp_path):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    set_command(tid, f'''"{sys.executable}" -c "from pathlib import Path; Path('hello.txt').write_text('mutated')"''')
    graph.recover(tid, "rebase")
    assert store.get(tid)["check_status"] == "failed"
    with store.connect() as conn:
        assert not conn.execute("SELECT 1 FROM validations WHERE task_id=?", (tid,)).fetchone()
    assert "changed during checks" in (config.logs_dir(tid) / "check-1.log").read_text()


def test_check_launch_exception_releases_operation_and_preserves_failure(repo, monkeypatch):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    set_command(tid, "deliberately unavailable")
    def fail(*args, **kwargs):
        raise OSError("controlled launch failure")
    monkeypatch.setattr(graph, "run_check", fail)
    graph.recover(tid, "rebase")
    assert store.get(tid)["check_status"] == "failed"
    graph.recover(tid, "rebase")
    assert any(e["kind"] == "check_reused" for e in trail.events(f"task:{tid}"))


def test_fresh_merge_cli_finishes_while_another_suite_is_blocked(repo, tmp_path):
    first = graph.start("Create FILE=first.txt", repo, "fake", None)
    other = graph.start("Create FILE=other.txt", repo, "fake", None)
    ready, release = tmp_path / "ready", tmp_path / "release"
    command, _ = counter_command(tmp_path)
    script = tmp_path / "check.py"
    script.write_text(script.read_text() + "import time\n"
                      + f"Path({str(ready)!r}).touch()\n"
                      + f"while not Path({str(release)!r}).exists(): time.sleep(.02)\n")
    set_command(other, command)
    try:
        with background(graph.recover, other, "rebase") as checking:
            until(ready.exists)
            started = time.monotonic()
            server._merge_on_disk(first)
            assert time.monotonic() - started < 20
            assert store.get(first)["status"] == "merged"
            assert checking.is_alive() and not release.exists()
            assert store.get(other)["status"] == "checking"
            release.touch()
    finally:
        release.touch()
    assert store.get(other)["check_status"] == "passed"


def test_tree_change_requires_new_validation_and_invalidates_review(repo, tmp_path):
    command, count = counter_command(tmp_path)
    tid = graph.start("Create hello.txt", repo, "fake", "fake", options={"check_cmd": command})
    wt = Path(store.get(tid)["worktree"])
    (wt / "hello.txt").write_text("changed since validation and review")
    gitops.commit_all(wt, "Change tested tree")
    graph.resume(tid, "approve")
    assert store.get(tid)["status"] == "merge_failed"
    assert not (repo / "hello.txt").exists()
    graph.recover(tid, "rebase")
    assert count.read_text() == "2"
    assert store.get(tid)["verdict"] is None


def test_recovery_exception_releases_claim(repo, monkeypatch):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    original = gitops.update_task
    def fail(*args):
        raise RuntimeError("controlled integration failure")
    monkeypatch.setattr(gitops, "update_task", fail)
    with pytest.raises(RuntimeError, match="controlled"):
        graph.recover(tid, "rebase")
    assert store.get(tid)["status"] == "merge_failed"
    monkeypatch.setattr(gitops, "update_task", original)
    graph.recover(tid, "rebase")
    assert store.get(tid)["status"] == "awaiting_approval"


def test_maintenance_notification_failure_cannot_undo_successful_merge(repo, monkeypatch):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    def fail(*args):
        raise RuntimeError("notification failed")
    monkeypatch.setattr(queueing, "after_merge", fail)
    graph.resume(tid, "approve")
    assert store.get(tid)["status"] == "merged"
    assert (repo / "hello.txt").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows kernel job lifecycle")
def test_parent_crash_stops_owned_tools_without_replaying_worker(tmp_path):
    ready, release, pidfile = (tmp_path / name for name in ("ready", "release", "pid"))
    code = """
import os,sys,time
from pathlib import Path
from nexo.proc import spawn
ready,release,pidfile=sys.argv[1:]
worker="import os,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(40)"
proc=spawn([sys.executable,'-c',worker,pidfile])
while not Path(pidfile).exists(): time.sleep(.02)
Path(ready).touch()
while not Path(release).exists(): time.sleep(.02)
os._exit(7)
"""
    with child(code, ready, release, pidfile) as proc:
        until(ready.exists)
        pid = int(pidfile.read_text())
        assert operations.process_identity(pid)
        release.touch()
        assert proc.wait(10) == 7
        until(lambda: operations.process_identity(pid) is None)


def test_unknown_check_receipt_stops_restart_and_new_checks(repo):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    operations.receipt(config.logs_dir(tid) / "check-1.process.json", state="spawning", role="checks")
    store.update(tid, status="checking")
    server._recover_orphans()
    assert store.get(tid)["status"] == "interrupted"
    assert "Inspect" in store.get(tid)["note"]
    with pytest.raises(operations.Busy):
        graph.recover(tid, "rebase")


def test_interrupted_update_is_actionable_without_replaying_worker(repo, monkeypatch):
    tid = graph.start("Create hello.txt", repo, "fake", None)
    store.update(tid, status="rebase…")
    monkeypatch.setattr(graph, "work", lambda state: pytest.fail("Worker replayed"))
    server._recover_orphans()
    assert store.get(tid)["status"] == "merge_failed"
    assert "Update interrupted" in store.get(tid)["note"]


def test_exited_worker_finalizes_once_even_when_availability_bookkeeping_fails(repo, monkeypatch):
    def fail(*args):
        raise OSError("controlled account-cache failure")
    monkeypatch.setattr(graph.availability, "note_run", fail)
    tid = graph.start("Create hello.txt", repo, "fake", None)
    assert store.get(tid)["status"] == "awaiting_approval"
    events = trail.events(f"task:{tid}")
    assert sum(e["kind"] == "process_exited" for e in events) == 1
    assert sum(e["kind"] == "finished" and e["actor"] == "worker" for e in events) == 1
    assert any(e["summary"] == "Availability update failed after worker exit" for e in events)
