"""Benchmark: run the same small coding tasks on several agent/model candidates.

Each task is judged by hidden tests the worker never sees (run as the task's
check command), with one round and no reviewer, so results measure first-try
correctness and time. Results land in the normal task table (options.bench),
where the scoreboard picks them up.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from pathlib import Path

from . import config, gitops, graph, store
from .proc import HIDDEN

SUITE = [
    {
        "name": "slugify",
        "task": "Create text_utils.py with a function slugify(text) that lowercases the text, "
                "removes accents (e.g. 'Café' -> 'cafe'), replaces runs of non-alphanumeric "
                "characters with a single '-', and strips leading/trailing '-'.",
        "test": "test_slugify.py",
    },
    {
        "name": "median-bug",
        "task": "stats.py has a bug: median() is wrong for even-length lists. Fix it so it "
                "returns the average of the two middle values, and make median([]) raise ValueError.",
        "test": "test_median.py",
    },
    {
        "name": "durations",
        "task": "Create durations.py with parse_duration(text) that converts strings like '90s', "
                "'45m', '2h', '1h30m' or '1h 2m 3s' to total seconds (int). Raise ValueError for "
                "empty, negative or malformed input.",
        "test": "test_duration.py",
    },
    {
        "name": "intervals",
        "task": "Create intervals.py with merge_intervals(intervals) that takes a list of (start, end) "
                "tuples in any order and returns the merged, sorted list of tuples. Touching intervals "
                "like (1, 4) and (4, 5) merge.",
        "test": "test_intervals.py",
    },
]

_progress: dict[str, dict] = {}
_lock = threading.Lock()


def _suite_file(name: str) -> Path:
    return Path(str(resources.files("nexo").joinpath(f"bench_suite/{name}")))


def _bench_repo() -> Path:
    """A throwaway git repo with the starter files, recreated for each run."""
    repo = config.home() / "bench" / "repo"
    if repo.exists():
        for wt in (config.worktrees_dir()).glob("repo-*"):
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, capture_output=True, **HIDDEN)
        shutil.rmtree(repo, ignore_errors=True)
    repo.mkdir(parents=True)
    gitops.git("init", "-q", "-b", "main", cwd=repo)
    gitops.git("config", "user.email", "bench@nexo.local", cwd=repo)
    gitops.git("config", "user.name", "nexo bench", cwd=repo)
    (repo / "README.md").write_text("# nexo benchmark sandbox\n", encoding="utf-8")
    shutil.copy(_suite_file("starter_stats.py"), repo / "stats.py")
    gitops.git("add", "-A", cwd=repo)
    gitops.git("commit", "-q", "-m", "bench starter", cwd=repo)
    return repo


def _check_cmd(test_file: str) -> str:
    return f'"{sys.executable}" "{_suite_file(test_file)}"'


def run(candidates: list[dict], tasks: list[str] | None = None, parallel: int = 2,
        timeout_min: int = 10) -> str:
    """Run the suite for each candidate {agent, model, effort}. Returns the run id."""
    if not candidates:
        raise ValueError("Pick at least one candidate")
    suite = [t for t in SUITE if not tasks or t["name"] in tasks]
    if not suite:
        raise ValueError("No benchmark tasks selected")
    run_id = "bench-" + store.new_id()
    repo = _bench_repo()
    with _lock:
        _progress[run_id] = {"total": len(suite) * len(candidates), "done": 0, "running": True}

    def one_candidate(cand: dict) -> None:
        for item in suite:
            task_id = graph.create(
                item["task"], repo, cand["agent"], None, "main",
                title=f"bench · {item['name']}", model=cand.get("model") or None,
                options={"check_cmd": _check_cmd(item["test"]), "max_rounds": 1, "auto_fix": False,
                         "bench": True, "effort": cand.get("effort"), "timeout_min": timeout_min},
                group_id=run_id,
            )
            try:
                graph.execute(task_id)
                if store.get(task_id)["status"] == "awaiting_approval":
                    graph.resume(task_id, "reject")  # judged by the hidden tests; just clean up
            except Exception as exc:  # keep benchmarking the remaining tasks
                store.update(task_id, status="error", note=str(exc))
            with _lock:
                _progress[run_id]["done"] += 1

    def runner() -> None:
        try:
            with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
                list(pool.map(one_candidate, candidates))
        finally:
            with _lock:
                _progress[run_id]["running"] = False

    threading.Thread(target=runner, name=run_id, daemon=True).start()
    return run_id


def progress() -> dict:
    with _lock:
        return {k: dict(v) for k, v in _progress.items()}
