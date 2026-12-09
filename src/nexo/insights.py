"""Model scoreboard: which agent/model works best in each role, from real outcomes.

Scores are transparent and simple (no hidden weighting):
- worker:   60% success rate + 25% first-try rate + 15% speed
            success = merged, or (benchmark run and the hidden tests passed)
- reviewer: agreement with the final outcome (APPROVE -> merged, CHANGES ->
            rejected/revised) and with the check command when there was one
- planner:  success rate of tasks whose instructions it wrote

Not scored: runs that failed because the agent was signed out (infrastructure,
not model quality), and compare-mode runs that were rejected because the owner
merged a sibling run instead (not chosen is not the same as wrong).

A candidate needs MIN_SAMPLES outcomes before it can be recommended.
`by_kind` repeats the worker and reviewer ranking per task kind (routing.classify)
so automatic routing can prefer the model that does best on similar work.
"""

from __future__ import annotations

from collections import defaultdict

from . import routing, store

MIN_SAMPLES = 3
SUCCESS = {"merged"}
FAILED = {"failed", "error", "no_changes"}


def _key(agent: str | None, model: str | None) -> str:
    return f"{agent}:{model or 'default'}"


def _worker_success(row, opts: dict) -> bool | None:
    if opts.get("bench"):
        return row["check_status"] == "passed"
    if row["status"] in SUCCESS:
        return True
    if row["status"] in FAILED or row["status"] == "rejected":
        return False
    return None  # still awaiting approval: no outcome yet


def _scored(rows) -> list:
    merged_groups = {r["group_id"] for r in rows if r["group_id"] and r["status"] == "merged"}
    keep = []
    for r in rows:
        if (r["note"] or "").startswith("login error"):
            continue
        if r["status"] == "rejected" and r["group_id"] in merged_groups:
            continue
        keep.append(r)
    return keep


def scoreboard() -> dict:
    rows = _scored(store.finished_tasks())
    worker = defaultdict(lambda: {"n": 0, "ok": 0, "first_try": 0, "seconds": 0.0, "bench_n": 0, "bench_ok": 0})
    reviewer = defaultdict(lambda: {"n": 0, "agree": 0})
    planner = defaultdict(lambda: {"n": 0, "ok": 0})
    worker_kind = defaultdict(lambda: defaultdict(lambda: {"n": 0, "ok": 0, "first_try": 0, "seconds": 0.0,
                                                           "bench_n": 0, "bench_ok": 0}))
    reviewer_kind = defaultdict(lambda: defaultdict(lambda: {"n": 0, "agree": 0}))

    for row in rows:
        opts = store.options(row)
        kind = opts.get("kind") or routing.classify(row["task"])
        ok = _worker_success(row, opts)
        if ok is not None:
            for w in (worker[_key(row["agent"], row["model"])], worker_kind[kind][_key(row["agent"], row["model"])]):
                _add_worker(w, row, opts, ok)
            if opts.get("planner"):
                p = planner[opts["planner"]]
                p["n"] += 1
                p["ok"] += ok

        if row["reviewer"] and row["verdict"] in ("APPROVE", "APPROVE_WITH_FOLLOWUPS", "CHANGES") and row["status"] != "awaiting_approval":
            approved = row["verdict"] in ("APPROVE", "APPROVE_WITH_FOLLOWUPS")
            good = row["status"] in SUCCESS and row["check_status"] != "failed"
            for r in (reviewer[_key(row["reviewer"], row["reviewer_model"])],
                      reviewer_kind[kind][_key(row["reviewer"], row["reviewer_model"])]):
                r["n"] += 1
                r["agree"] += approved == good

    return {
        "worker": _rank({k: _worker_score(v) for k, v in worker.items()}),
        "reviewer": _rank({k: _reviewer_score(v) for k, v in reviewer.items()}),
        "planner": _rank({k: {"n": v["n"], "success": v["ok"] / v["n"],
                              "score": round(100 * v["ok"] / v["n"], 1)} for k, v in planner.items()}),
        "by_kind": {
            "worker": {kind: _rank({k: _worker_score(v) for k, v in stats.items()}) for kind, stats in worker_kind.items()},
            "reviewer": {kind: _rank({k: _reviewer_score(v) for k, v in stats.items()})
                         for kind, stats in reviewer_kind.items()},
        },
        "min_samples": MIN_SAMPLES,
    }


def _add_worker(w: dict, row, opts: dict, ok: bool) -> None:
    w["n"] += 1
    w["ok"] += ok
    w["first_try"] += bool(ok and (row["rounds"] or 1) == 1)
    w["seconds"] += row["worker_seconds"] or 0.0
    if opts.get("bench"):
        w["bench_n"] += 1
        w["bench_ok"] += ok


def _reviewer_score(v: dict) -> dict:
    return {"n": v["n"], "agreement": v["agree"] / v["n"], "score": round(100 * v["agree"] / v["n"], 1)}


def _worker_score(v: dict) -> dict:
    n = v["n"]
    success = v["ok"] / n
    first_try = v["first_try"] / n
    avg_seconds = v["seconds"] / n
    speed = max(0.0, 1 - avg_seconds / 600)  # 0 s -> 1.0, 10 min or more -> 0
    return {
        "n": n, "success": success, "first_try": first_try, "avg_seconds": round(avg_seconds, 1),
        "bench": f"{v['bench_ok']}/{v['bench_n']}" if v["bench_n"] else None,
        "score": round(100 * (0.6 * success + 0.25 * first_try + 0.15 * speed), 1),
    }


def _rank(items: dict) -> list[dict]:
    ranked = sorted(
        ({"candidate": k, **v} for k, v in items.items()),
        key=lambda c: (c["n"] >= MIN_SAMPLES, c["score"], c["n"]),
        reverse=True,
    )
    for i, c in enumerate(ranked):
        agent, _, model = c["candidate"].partition(":")
        c["agent"], c["model"] = agent, "" if model == "default" else model
        c["recommended"] = i == 0 and c["n"] >= MIN_SAMPLES
    return ranked
