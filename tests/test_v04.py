"""Options, checks, auto-merge, compare mode, scoreboard, roles and the bench suite."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nexo import agents, bench, gitops, graph, insights, roles, store

PY = f'"{sys.executable}"'
CHECK_REVISED = PY + ' -c "import sys; sys.exit(0 if open(\'hello.txt\').read().strip() == \'revised\' else 1)"'


def test_builders_pass_model_effort_and_permission():
    argv, stdin = agents.AGENTS["claude"].worker("p", Path("."), {"model": "opus", "effort": "high", "permission": "auto"})
    assert argv[:4] == ["claude", "-p", "--permission-mode", "auto"]
    assert ["--model", "opus"] == argv[4:6] and ["--effort", "high"] == argv[6:8]
    argv, _ = agents.AGENTS["codex"].worker("p", Path("."), {"model": "gpt-x", "effort": "low"})
    assert "-m" in argv and "model_reasoning_effort=low" in argv
    argv, _ = agents.AGENTS["codex"].reviewer("p", Path("."), {"permission": "auto"})
    assert "network_access" not in " ".join(argv) and "read-only" in argv
    argv, stdin = agents.AGENTS["kimi"].worker("p", Path("."), {"model": "kimi-code/k3"})
    assert argv == ["kimi", "-m", "kimi-code/k3", "-p", "p"] and stdin is None


def test_failed_check_is_sent_back_to_the_worker(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", None,
                          options={"check_cmd": CHECK_REVISED, "max_rounds": 3})
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval"
    assert row["rounds"] == 2                       # round 1 failed the check, round 2 fixed it
    assert row["check_status"] == "passed"
    assert (Path(row["worktree"]) / "hello.txt").read_text(encoding="utf-8") == "revised\n"


def test_check_failure_without_auto_fix_goes_to_review(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", "fake",
                          options={"check_cmd": CHECK_REVISED, "auto_fix": False})
    row = store.get(task_id)
    assert row["rounds"] == 1 and row["check_status"] == "failed"
    assert row["status"] == "awaiting_approval"


def test_auto_merge_when_review_approves_and_checks_pass(repo):
    task_id = graph.start("Create hello.txt", repo, "fake", "fake",
                          options={"check_cmd": PY + " -c \"print('ok')\"", "auto_merge": True})
    row = store.get(task_id)
    assert row["status"] == "merged" and "auto-merged" in row["note"]
    assert (repo / "hello.txt").exists()


def test_auto_merge_skipped_when_review_requests_changes(repo):
    task_id = graph.start("Create hello.txt PLEASE_REJECT", repo, "fake", "fake", options={"auto_merge": True})
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval" and "auto-merge skipped" in row["note"]


def test_python_caches_are_never_committed(repo):
    task_id = graph.create("Create hello.txt", repo, "fake", None)
    row = store.get(task_id)
    graph.execute(task_id)
    wt = Path(row["worktree"])
    (wt / "__pycache__").mkdir()
    (wt / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"\0")
    (wt / "real.txt").write_text("x", encoding="utf-8")
    assert gitops.commit_all(wt, "round 2")
    files = gitops.git("ls-files", cwd=wt).split()
    assert "real.txt" in files and not any("__pycache__" in f for f in files)
    (wt / "__pycache__" / "y.cpython-313.pyc").write_bytes(b"\0")
    assert gitops.commit_all(wt, "round 3") is False  # only caches changed: no empty commit


def test_bad_base_branch_fails_early(repo):
    with pytest.raises(gitops.GitError):
        graph.create("x", repo, "fake", None, "does-not-exist")


def test_branches_and_discovery(repo, tmp_path):
    info = gitops.branches(repo)
    assert info == {"current": "main", "branches": ["main"]}
    assert str(repo) in gitops.discover_repos(tmp_path)


def test_parallel_tasks_in_one_repo(repo):
    import threading

    ids = [graph.create("Create hello.txt", repo, "fake", None, group_id="cmp-test") for _ in range(3)]
    threads = [threading.Thread(target=graph.execute, args=(i,)) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(store.get(i)["status"] == "awaiting_approval" for i in ids)


def test_scoreboard_ranks_workers_and_reviewers(repo):
    for i in range(3):
        tid = graph.start(f"Create FILE=f{i}.txt", repo, "fake", "fake", options={"planner": "claude:opus"})
        graph.resume(tid, "approve")
    tid = graph.start("Create FILE=x.txt PLEASE_REJECT", repo, "fake", "fake")
    graph.resume(tid, "reject")
    board = insights.scoreboard()
    worker = board["worker"][0]
    assert worker["candidate"] == "fake:default" and worker["n"] == 4 and worker["success"] == 0.75
    assert worker["recommended"]
    reviewer = board["reviewer"][0]
    assert reviewer["n"] == 4 and reviewer["agreement"] == 1.0
    assert board["planner"][0]["candidate"] == "claude:opus" and board["planner"][0]["success"] == 1.0


def test_unpicked_compare_runs_and_login_errors_are_not_scored(repo):
    ids = [graph.create("Create FILE=c.txt", repo, "fake", None, group_id="cmp-x") for _ in range(2)]
    for i in ids:
        graph.execute(i)
    graph.resume(ids[0], "approve")
    graph.resume(ids[1], "reject")
    store.update(ids[1], status="rejected")
    failed = graph.create("Create FILE=d.txt", repo, "fake", None)
    store.update(failed, status="failed", note=graph.LOGIN_ERROR_NOTE + ": fake is not signed in")
    worker = insights.scoreboard()["worker"][0]
    assert worker["n"] == 1 and worker["success"] == 1.0


def test_roles_defaults_and_save():
    assert roles.load()["reviewer"]["agent"] == "codex"
    saved = roles.save("worker", "codex", "gpt-x", "high")
    assert saved["worker"] == {"agent": "codex", "model": "gpt-x", "effort": "high"}
    assert roles.load()["worker"]["model"] == "gpt-x"
    with pytest.raises(ValueError):
        roles.save("boss", "claude")


REFERENCE = {
    "text_utils.py": (
        "import re, unicodedata\n"
        "def slugify(text):\n"
        "    t = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()\n"
        "    return re.sub(r'[^a-z0-9]+', '-', t).strip('-')\n"
    ),
    "stats.py": (
        "def mean(v):\n    return sum(v) / len(v)\n"
        "def median(v):\n    if not v:\n        raise ValueError('empty')\n"
        "    s = sorted(v); m = len(s) // 2\n    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2\n"
    ),
    "durations.py": (
        "import re\n"
        "def parse_duration(text):\n"
        "    t = text.replace(' ', '')\n"
        "    if not re.fullmatch(r'(\\d+h)?(\\d+m)?(\\d+s)?', t) or not t:\n"
        "        raise ValueError(text)\n"
        "    unit = {'h': 3600, 'm': 60, 's': 1}\n"
        "    return sum(int(n) * unit[u] for n, u in re.findall(r'(\\d+)([hms])', t))\n"
    ),
    "intervals.py": (
        "def merge_intervals(items):\n"
        "    out = []\n"
        "    for s, e in sorted(items):\n"
        "        if out and s <= out[-1][1]:\n"
        "            out[-1] = (out[-1][0], max(out[-1][1], e))\n"
        "        else:\n"
        "            out.append((s, e))\n"
        "    return out\n"
    ),
}


def test_bench_suite_hidden_tests_are_passable_and_strict(tmp_path):
    """A reference solution passes every hidden test; the buggy starter fails."""
    for name, code in REFERENCE.items():
        (tmp_path / name).write_text(code, encoding="utf-8")
    for item in bench.SUITE:
        proc = subprocess.run([sys.executable, str(bench._suite_file(item["test"]))], cwd=tmp_path, capture_output=True)
        assert proc.returncode == 0, (item["name"], proc.stderr)
    starter = tmp_path / "starter"
    starter.mkdir()
    shutil.copy(bench._suite_file("starter_stats.py"), starter / "stats.py")
    proc = subprocess.run([sys.executable, str(bench._suite_file("test_median.py"))], cwd=starter, capture_output=True)
    assert proc.returncode != 0
