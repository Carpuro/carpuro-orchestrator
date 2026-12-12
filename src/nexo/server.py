"""Local web dashboard: JSON API plus a single-page UI.

Binds to 127.0.0.1 only. Every API call must carry the per-process token that
is embedded in the served page, and the Host header must be local, so other
websites open in the browser cannot start agents (CSRF / DNS rebinding).
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import advisor, agents, availability, bench, config, connections, context, gitops, graph, insights, navigation, operations, planner, roles, store, terminals, trail, usage, work, workspace
from . import coord, mergeflow, review, queueing, merge_train
from . import __version__
from . import runtime, settings
from . import activity, chat, projects, objectives
from .proc import HIDDEN

TOKEN = secrets.token_urlsafe(24)
MAX_LOG_CHARS = 40_000
MAX_DIFF_CHARS = 200_000
TASK_PATH = re.compile(r"^/api/tasks/([0-9a-f]{4,32})(?:/(approve|reject|revise|rebase|resolve|retry|discard|trail|resume_step|queue_approve|train_add|train_run))?$")
WORK_REVIEW = re.compile(r"^/api/work/([0-9a-f]{8})/(diff|summary)$")
WORK_FLOW = re.compile(r"^/api/work/([0-9a-f]{8})/(readiness|rebase|ask|retarget)$")
WORK_PATH = re.compile(r"^/api/work/([0-9a-f]{8})/(merge|abandon|reopen|nudge|reassign|pause|archive|supersede)$")
CUSTOM_DELETE = re.compile(r"^/api/custom-agents/([a-z][a-z0-9-]{1,24})/delete$")
DELETE_PATH = re.compile(r"^/api/(mcp|secrets)/([a-z0-9][a-z0-9_-]{0,40})/delete$")
FACT_PATH = re.compile(r"^/api/context/facts/([0-9a-f]{8})$")
AGENT_PATH = re.compile(r"^/api/agents/([a-z0-9-]{1,32})/verify$")
LOGO_PATH = re.compile(r"^/logos/([a-z0-9-]{1,40})\.svg$")
UI_STATIC_PATH = re.compile(r"^/(css|js)/([a-z0-9][a-z0-9-]{0,60})\.(css|js)$")
TERMINAL_PATH = re.compile(r"^/api/terminals/([0-9a-f]{12})(?:/(input|resize|close))?$")
CHAT_THREAD_PATH = re.compile(r"^/api/chat/threads/([0-9a-f]{4,32})(?:/(delete))?$")
ASSETS = {"/vendor/radix-colors.css": ("ui/vendor/radix-colors.css", "text/css"),
          "/design-system.css": ("ui/design-system.css", "text/css"),
          "/theme.js": ("ui/theme.js", "text/javascript"),
          "/workspace.js": ("ui/workspace.js", "text/javascript"),
          "/interface.js": ("ui/interface.js", "text/javascript"),
          "/chat.js": ("ui/chat.js", "text/javascript"),
          "/vendor/xterm.js": ("ui/vendor/xterm.js", "text/javascript"),
          "/vendor/xterm.css": ("ui/vendor/xterm.css", "text/css")}
STALE_SECONDS = 600
REPOS_ROOT = Path.home() / "GitHub"

_refreshing = threading.Lock()


def _stale(entry: dict) -> bool:
    checked = entry.get("checked_at")
    if not checked:
        return True
    return (datetime.now(timezone.utc) - datetime.fromisoformat(checked)).total_seconds() > STALE_SECONDS


def _refresh_in_background() -> None:
    """Run the free availability checks once at a time, off the request thread."""
    if not _refreshing.acquire(blocking=False):
        return

    def target():
        try:
            availability.refresh()
        except Exception:
            traceback.print_exc()
        finally:
            _refreshing.release()

    threading.Thread(target=target, daemon=True).start()

# Task ids with a worker/merge thread running in this process.
_active: set[str] = set()
_active_lock = threading.RLock()
_restart_pending = False
_restart_drain = False
_restart_httpd = None
_restart_cancelled_code = None
_background_lock = threading.Lock()
_queue_thread: threading.Thread | None = None
_queue_stop: threading.Event | None = None
_recovered_startup = False

# Ephemeral planning results: never create tasks until the owner accepts a draft.
_plan_jobs: dict[str, dict] = {}
_plan_jobs_lock = threading.RLock()
PLAN_JOB_TTL = 30 * 60


def _expire_plan_jobs() -> None:
    now = time.monotonic()
    for job_id, job in list(_plan_jobs.items()):
        # Keep the reservation while an advisor is running. Cache its result for
        # 30 minutes after completion so expiry cannot start duplicate calls.
        if job["state"] != "running" and now - job["finished"] >= PLAN_JOB_TTL:
            del _plan_jobs[job_id]


def _start_plan_job(obj: dict, indices: list[int], repo: str, role: dict) -> str:
    with _plan_jobs_lock:
        _expire_plan_jobs()
        for job_id, job in _plan_jobs.items():
            if job["objective_id"] == obj["id"] and job["state"] == "running":
                return job_id
        job_id = secrets.token_hex(8)
        job = {"objective_id": obj["id"], "state": "running", "started": time.monotonic(),
               "drafts": [], "error": "", "messages": [], "count": len(indices),
               "planner": f"{role['agent']} {role.get('model') or 'default'}"}
        _plan_jobs[job_id] = job

        def target():
            try:
                _ensure_available([role["agent"]])
                result = planner.plan_criteria(obj, indices, Path(repo), role["agent"],
                                               role.get("model") or "", role.get("effort") or "")
                with _plan_jobs_lock:
                    job.update(result, state="done", finished=time.monotonic())
                    if not result["drafts"]:
                        job.update(state="error", error="The advisor returned no valid drafts. Try planning again.")
            except Exception as exc:
                with _plan_jobs_lock:
                    job.update(state="error", error=f"Planning failed: {exc}", finished=time.monotonic())

        threading.Thread(target=target, name=f"objective-plan-{job_id}", daemon=True).start()
        return job_id


def _plan_job(objective_id: str, job_id: str) -> dict | None:
    with _plan_jobs_lock:
        _expire_plan_jobs()
        job = _plan_jobs.get(job_id)
        if not job or job["objective_id"] != objective_id:
            return None
        return {"state": job["state"], "elapsed": round(job.get("finished", time.monotonic()) - job["started"], 1),
                "drafts": list(job["drafts"]), "error": job["error"], "messages": list(job["messages"]),
                "count": job["count"], "planner": job["planner"]}


def _row(row, *, rows=None, predictions=None) -> dict:
    data = dict(row)
    if row["status"] not in queueing.CLOSED:
        data.update(queueing.plan(row, store.all_tasks(-1) if rows is None else rows,
                                 active_ids=_active, predictions=predictions))
    with _active_lock:
        data["running"] = row["id"] in _active
    if row["status"] in ATTENTION_STATUSES and not data["running"]:
        data["attention"] = graph.explain_error(row["note"], row["status"])
    if row["status"] in ("backlog", "ready"):
        data["blocked_by"] = []
        for task_id in json.loads(row["depends_on"] or "[]"):
            dependency = store.get(task_id)
            if not dependency or dependency["status"] != "merged":
                data["blocked_by"].append((dependency["title"] or dependency["task"].splitlines()[0]) if dependency else task_id)
    return data


ATTENTION_STATUSES = ("failed", "error", "merge_failed", "no_changes", "interrupted")


def _task_rows(rows) -> list[dict]:
    all_rows = store.all_tasks(-1)
    predictions = {}
    return [_row(row, rows=all_rows, predictions=predictions) for row in rows]


def pending_approve_path() -> Path:
    return config.home() / "pending_approve.json"


def queue_approve(task_id: str, cancel: bool = False) -> None:
    """Remember an approve to perform once, right after the next restart."""
    path = pending_approve_path()
    if cancel:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"task_id": task_id}), encoding="utf-8")


def run_pending_approve(skip_task_ids=()) -> str | None:
    """Perform the queued approve once (the flag is cleared first). Returns the task id or None."""
    path = pending_approve_path()
    try:
        task_id = json.loads(path.read_text(encoding="utf-8")).get("task_id")
    except (OSError, ValueError, AttributeError):
        task_id = None
    path.unlink(missing_ok=True)
    if not task_id or task_id in skip_task_ids:
        return None
    try:
        row = graph.check_decision(task_id, "approve")
        _in_background(row["id"], graph.resume, row["id"], "approve", "")
    except (ValueError, gitops.GitError, OSError) as exc:
        trail.safe_add(f"task:{task_id}", "orchestrator", "error", "Approve after restart was not performed", str(exc))
        return None
    return task_id


def _merge_on_disk(task_id: str) -> None:
    """Run approval with fresh imports while the app keeps its running tasks."""
    source = Path(__file__).resolve().parent.parent
    env = os.environ.copy()
    env["PYTHONPATH"] = str(source) + os.pathsep + env.get("PYTHONPATH", "")
    # pythonw has no console streams; use its console sibling with HIDDEN.
    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        executable = executable.with_name("python.exe")
    try:
        result = subprocess.run(
            [str(executable), "-m", "nexo.cli", "merge", task_id],
            cwd=source.parent, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, **HIDDEN,
        )
        if result.returncode == 0:
            return
        note = (result.stderr or result.stdout or "Merge subprocess failed").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        note = f"Merge subprocess failed: {exc}"
    row = store.get(task_id)
    # The graph owns normal merge failures, including their conflict details.
    if row and row["status"] not in ("merged", "merge_failed"):
        store.update(task_id, status="merge_failed", note=note)
        trail.safe_add(f"task:{task_id}", "orchestrator", "merge", "Merge failed", note)


def _in_background(task_id: str, fn, *args) -> None:
    with _active_lock:
        if _restart_pending or _restart_drain:
            raise ValueError("Nexo is restarting")
        if task_id in _active:
            raise ValueError("Task is already running")
        _active.add(task_id)
    ready = threading.Event()
    launch_errors = []
    def target():
        try:
            if fn is _merge_on_disk:
                # The fresh CLI owns the durable claim; never hold it in its
                # waiting parent, which would deadlock the subprocess.
                ready.set()
                fn(*args)
            else:
                with operations.task(task_id):
                    if fn is graph.recover:
                        store.update(task_id, status=f"{args[1]}…")
                    elif fn is graph.resume:
                        store.update(task_id, status=f"{args[1]}…")
                    elif fn is graph.resume_step:
                        node = graph.pending_node(task_id)
                        if node in graph.STEP_STATUS:
                            store.update(task_id, status=graph.STEP_STATUS[node])
                    ready.set()
                    fn(*args)
        except Exception as exc:
            if not ready.is_set():
                launch_errors.append(exc)
            else:
                traceback.print_exc()
        finally:
            ready.set()
            with _active_lock:
                _active.discard(task_id)
            if _restart_httpd is not None:
                try:
                    _restart_tick(_restart_httpd)
                except Exception:
                    logging.getLogger(__name__).exception("Idle restart check failed")

    try:
        threading.Thread(target=target, name=f"nexo-{task_id}", daemon=True).start()
    except Exception:
        with _active_lock:
            _active.discard(task_id)
        raise
    if ready.wait(5) and launch_errors:
        raise launch_errors[0]


def _ensure_available(names) -> None:
    snap = availability.snapshot()
    for name in names:
        if name in snap and snap[name]["state"] in ("signed_out", "missing"):
            raise ValueError(f"{name} is {snap[name]['state'].replace('_', ' ')}: {snap[name]['login_hint']}")


def _create_tasks(body: dict) -> list[str]:
    """Create one task, or one per worker in compare mode (same group id)."""
    if not str(body.get("repo") or "").strip():
        raise ValueError("Select the repository to change before starting a task")
    # Missing worker/reviewer -> the saved roles (agent, model and effort). In "auto"
    # mode they are only the preference: graph.route_on_start picks when it starts.
    profiles = roles.load()
    auto = {}
    if body.get("workers") or body.get("agent"):
        workers = body.get("workers") or [{"agent": body["agent"], "model": body.get("model"), "effort": body.get("effort")}]
    else:
        role = profiles["worker"]
        workers = [{"agent": role["agent"], "model": role.get("model"), "effort": role.get("effort")}]
        auto["auto_worker"] = roles.mode("worker", role) == "auto"
    if not 1 <= len(workers) <= 4:
        raise ValueError("Pick between 1 and 4 workers")
    base_options = dict(body.get("options") or {})
    if body.get("reviewer") is not None:  # "" = explicitly no review; missing/null = the role
        reviewer, reviewer_model = body.get("reviewer") or None, body.get("reviewer_model")
    else:
        role = profiles.get("reviewer") or {}
        reviewer, reviewer_model = role.get("agent") or None, role.get("model")
        if role.get("effort") and not base_options.get("reviewer_effort"):
            base_options["reviewer_effort"] = role["effort"]
        auto["auto_reviewer"] = bool(reviewer) and roles.mode("reviewer", role) == "auto" and len(workers) == 1
    if not body.get("backlog"):
        _ensure_available([w.get("agent") for w in workers if not auto.get("auto_worker")]
                          + [None if auto.get("auto_reviewer") else reviewer])
    group_id = "cmp-" + store.new_id() if len(workers) > 1 else None
    criterion_index = body.get("criterion_index", base_options.get("criterion_index"))
    if criterion_index is not None:
        objective = objectives.get(body.get("objective_id"))
        if (not objective or type(criterion_index) is not int
                or not 0 <= criterion_index < len(objective["criteria"])):
            raise ValueError("Select a valid objective criterion")
        base_options["criterion_index"] = criterion_index
    project = projects.for_repo(body["repo"])
    if project and "check_cmd" not in base_options:
        base_options["check_cmd"] = project["check_cmd"]
    ids = []
    for w in workers:
        options = {**base_options, "effort": w.get("effort") or base_options.get("effort"),
                   **{k: v for k, v in auto.items() if v}}
        if len(workers) > 1:
            options["auto_merge"] = False  # compare runs are always reviewed by the owner
        ids.append(graph.create(
            body.get("task", ""), Path(body.get("repo") or "."), w.get("agent") or profiles["worker"]["agent"], reviewer,
            body.get("base") or None, title=body.get("title"), model=w.get("model"),
            reviewer_model=reviewer_model, options=options, group_id=group_id, advice=body.get("advice"), plan=body.get("plan"),
            objective_id=body.get("objective_id") or None,
            backlog=bool(body.get("backlog")), priority=body.get("priority"),
            depends_on=body.get("depends_on"), estimate=body.get("estimate"),
            target_date=body.get("target_date"), acceptance=body.get("acceptance"),
        ))
        if criterion_index is not None:
            # The graph accepts only execution options. Keep this UI association
            # on the persisted task as well, without widening graph state.
            saved_options = store.options(store.get(ids[-1]))
            store.update(ids[-1], options=json.dumps({**saved_options, "criterion_index": criterion_index}))
    return ids


def _queue_candidates(rows):
    merged = {r["id"] for r in rows if r["status"] == "merged"}
    return sorted((r for r in rows if r["status"] == "ready"
                   and all(d in merged for d in json.loads(r["depends_on"] or "[]"))),
                  key=lambda r: (r["priority"] is None, r["priority"] or 0, r["created_at"], r["id"]))


def _queue_project(project):
    data = dict(project)
    data["queue_enabled"] = not data.get("archived") and store.queue_enabled(data["id"])
    data["max_parallel"] = store.max_parallel(data["id"])
    repos = {projects.repo_key(r) for r in data["repos"]}
    rows = store.all_tasks(-1)
    data["queue_ready_count"] = sum(r["status"] == "ready" and projects.repo_key(r["repo"]) in repos for r in rows)
    candidates = [r for r in _queue_candidates(rows) if projects.repo_key(r["repo"]) in repos]
    data["queue_running"] = sum((r["status"] in queueing.BUSY or r["id"] in _active)
                                and projects.repo_key(r["repo"]) in repos for r in rows)
    data["queue_next"] = {"id": candidates[0]["id"], "title": queueing.title(candidates[0]),
                          **queueing.plan(candidates[0], rows, active_ids=_active)} if candidates else None
    return data


class ParallelLimitError(ValueError):
    def __init__(self, running: int, limit: int):
        self.running = running
        self.limit = limit
        super().__init__(f"{running} running · start anyway?")


def _agent_label(name: str | None, model: str | None = None) -> str:
    if not name:
        return "none"
    display = agents.DISPLAY_NAMES.get(name, name)
    return f"{display} ({model})" if model else display


def _start_task(task_id: str, body: dict | None = None) -> dict:
    """Start a backlog or ready task immediately, with optional agent/model/reviewer overrides."""
    body = body or {}
    with _active_lock:
        if _restart_pending:
            raise ValueError("Nexo is restarting")
        row = store.get(task_id)
        if not row:
            raise ValueError("Task not found")
        if row["id"] in _active or row["status"] not in ("ready", "backlog"):
            raise ValueError("Only idle backlog or ready tasks can be started")

        project = projects.for_repo(row["repo"])
        limit = store.max_parallel(project["id"]) if project else 2
        repos = ({projects.repo_key(r) for r in project["repos"]} if project
                 else {projects.repo_key(row["repo"])})
        rows = store.all_tasks(-1)
        running = sum((r["status"] in queueing.BUSY or r["id"] in _active)
                      and projects.repo_key(r["repo"]) in repos for r in rows)
        force = bool(body.get("force"))
        if running >= limit and not force:
            raise ParallelLimitError(running, limit)

        opts = store.options(row)
        agent = row["agent"]
        model = row["model"]
        reviewer = row["reviewer"]
        reviewer_model = row["reviewer_model"]

        if body.get("agent"):
            agent = str(body["agent"]).strip()
            agents.get(agent)
            if "model" in body:
                model = (str(body["model"]).strip() or None) if body["model"] is not None else None
            elif agent != row["agent"]:
                model = None
            opts.pop("auto_worker", None)
            if agent != row["agent"] and "effort" not in body:
                efforts = getattr(agents.get(agent), "efforts", ())
                if opts.get("effort") not in efforts:
                    opts.pop("effort", None)
        elif "model" in body:
            model = (str(body["model"]).strip() or None) if body["model"] is not None else None
            opts.pop("auto_worker", None)

        if "effort" in body:
            effort = str(body["effort"]).strip() if body["effort"] is not None else ""
            if effort:
                opts["effort"] = effort
            else:
                opts.pop("effort", None)

        if "reviewer" in body:
            raw_rev = body["reviewer"]
            reviewer = (str(raw_rev).strip() or None) if raw_rev is not None else None
            if reviewer:
                agents.get(reviewer)
                if "reviewer_model" in body:
                    reviewer_model = (str(body["reviewer_model"]).strip() or None) if body["reviewer_model"] is not None else None
                elif reviewer != row["reviewer"]:
                    reviewer_model = None
            else:
                reviewer_model = None
            opts.pop("auto_reviewer", None)
        elif "reviewer_model" in body:
            if reviewer:
                reviewer_model = (str(body["reviewer_model"]).strip() or None) if body["reviewer_model"] is not None else None
            opts.pop("auto_reviewer", None)

        to_check = []
        if not opts.get("auto_worker"):
            to_check.append(agent)
        if reviewer and not opts.get("auto_reviewer"):
            to_check.append(reviewer)
        _ensure_available(to_check)

        prev_status = row["status"]
        with store.connect() as conn:
            claimed = conn.execute(
                "UPDATE tasks SET status='queued', updated_at=? WHERE id=? AND status IN ('backlog', 'ready')",
                (store._now(), row["id"]),
            ).rowcount
        if not claimed:
            raise ValueError("Only idle backlog or ready tasks can be started")

        try:
            store.update(
                row["id"],
                agent=agent,
                model=model,
                reviewer=reviewer,
                reviewer_model=reviewer_model,
                options=json.dumps(opts),
            )
            worker_desc = _agent_label(agent, model)
            rev_desc = f", reviewed by {_agent_label(reviewer, reviewer_model)}" if reviewer else ", no reviewer"
            trail.safe_add(
                f"task:{row['id']}",
                "owner",
                "started",
                f"Started by owner with {worker_desc}{rev_desc}",
                "",
                {
                    "agent": agent,
                    "model": model,
                    "effort": opts.get("effort"),
                    "reviewer": reviewer,
                    "reviewer_model": reviewer_model,
                    "force": force,
                },
                agent,
            )
            _in_background(row["id"], graph.execute, row["id"])
        except Exception:
            store.update(
                row["id"],
                status=prev_status,
                agent=row["agent"],
                model=row["model"],
                reviewer=row["reviewer"],
                reviewer_model=row["reviewer_model"],
                options=row["options"],
            )
            raise
        return _row(store.get(row["id"]))


def _backlog_action(task_id: str, action: str, body: dict) -> dict:
    with _active_lock:
        row = store.get(task_id)
        if not row:
            raise ValueError("Task not found")
        if row["id"] in _active or row["status"] not in ("ready", "backlog"):
            raise ValueError("Only idle backlog or ready tasks can be changed")
        if action == "priority":
            project = projects.for_repo(row["repo"])
            repos = project["repos"] if project else [row["repo"]]
            if body == {"position": "last"}:
                keys = {projects.repo_key(repo) for repo in repos}
                pending = sorted((r for r in store.all_tasks(-1) if r["status"] in ("backlog", "ready")
                                  and projects.repo_key(r["repo"]) in keys and r["id"] != row["id"]),
                                 key=lambda r: (r["priority"] is None, r["priority"] or 0, r["created_at"], r["id"]))
                with store.connect() as conn:
                    for priority, item in enumerate([*pending, row]):
                        conn.execute("UPDATE tasks SET priority=?, updated_at=? WHERE id=?",
                                     (priority, store._now(), item["id"]))
            else:
                store.reorder(row["id"], repos, body)
        else:
            store.update(row["id"], status="ready" if action == "ready" else "backlog")
        return _row(store.get(row["id"]))


def _queue_tick(objective_id: str | None = None) -> list[str]:
    """Fill each repository's slots with tasks whose workers are available."""
    started = []
    with _active_lock:
        if _restart_pending or _restart_drain:
            return started
        rows = [dict(r) for r in store.all_tasks(-1)]
        busy = {}
        for r in rows:
            if r["id"] in _active or r["status"] in queueing.BUSY:
                key = projects.repo_key(r["repo"])
                busy[key] = busy.get(key, 0) + 1
        for row in _queue_candidates(rows):
            if objective_id and row["objective_id"] != objective_id:
                continue
            repo = projects.repo_key(row["repo"])
            project = projects.for_repo(row["repo"])
            limit = store.max_parallel(project["id"]) if project else 2
            if (busy.get(repo, 0) >= limit or (project and project.get("archived"))
                    or (not objective_id and project and not store.queue_enabled(project["id"]))):
                continue
            if queueing.plan(row, rows, active_ids=_active)["queue_waiting"]:
                continue
            opts = store.options(row)
            try:
                # Reviewer quota and fallback are resolved at review time.
                _ensure_available([None if opts.get("auto_worker") else row["agent"]])
            except ValueError:
                continue
            # Commit the reservation before starting the worker; another tick cannot
            # observe this task as ready, even if execution has not reached prepare.
            with store.connect() as conn:
                claimed = conn.execute("UPDATE tasks SET status='queued', updated_at=? WHERE id=? AND status='ready'",
                                       (store._now(), row["id"])).rowcount
            if not claimed:
                continue
            try:
                _in_background(row["id"], graph.execute, row["id"])
            except Exception:
                store.update(row["id"], status="ready")
                raise
            busy[repo] = busy.get(repo, 0) + 1
            row["status"] = "queued"
            started.append(row["id"])
            if objective_id:
                break
    return started


def _restart_status() -> dict:
    with _active_lock:
        return {"draining": _restart_drain, "restarting": _restart_pending,
                "running": len(_active),
                "terminals": sum(bool(t["alive"]) for t in terminals.manager.list())}


def _restart_tick(httpd) -> None:
    """Reserve idle shutdown atomically with task and terminal starts."""
    global _restart_drain, _restart_pending
    with _active_lock:
        callback = getattr(httpd, "restart_callback", None)
        if _restart_pending or not callback:
            return
        if not _restart_drain and settings.load()["auto_restart"]:
            health = runtime.health()
            if health["stale"] and health.get("disk_code") != _restart_cancelled_code:
                _restart_drain = True
        if not _restart_drain or _active or any(t["alive"] for t in terminals.manager.list()):
            return
        _restart_pending = True

        def restart():
            global _restart_pending
            try:
                callback()
            except Exception:
                with _active_lock:
                    _restart_pending = False
                logging.getLogger(__name__).exception("Idle restart failed")

        threading.Thread(target=restart, name="nexo-restart", daemon=True).start()


def _queue_runner(stop: threading.Event) -> None:
    next_queue = time.monotonic() + 10
    while not stop.wait(1):
        try:
            if _restart_httpd is not None and (_restart_drain or time.monotonic() >= next_queue):
                _restart_tick(_restart_httpd)
            if time.monotonic() >= next_queue:
                next_queue = time.monotonic() + 10
                with _active_lock:
                    if _restart_drain or _restart_pending:
                        continue
                queueing.rebase_pending(schedule=_in_background)
                _queue_tick()
        except Exception:
            traceback.print_exc()


def _recover_orphans() -> set[str]:
    """Continue saved orchestration steps without silently replaying a worker."""
    recovered = set()
    for row in store.all_tasks(-1):
        status, task_id = row["status"], row["id"]
        if (status not in ("queued", "preparing", "committing", "checking", "reviewing", "merging", "rebase…", "resolve…", "resolving conflicts")
                and not status.startswith(("working", "auto-resolving"))):
            continue
        try:
            with _active_lock:
                if task_id in _active:
                    continue
            with operations.lock(f"task:{task_id}"):
                try:
                    operations.assert_no_agent(task_id)
                except operations.Busy as exc:
                    # The parent died, but a CLI may still own the edits. Leave
                    # its process alone and expose why automatic replay stopped.
                    store.update(task_id, status="interrupted", note=str(exc))
                    trail.safe_add(f"task:{task_id}", "orchestrator", "note", "Agent state needs inspection", str(exc))
                    continue
                if status in ("rebase…", "resolve…", "resolving conflicts"):
                    note = "Update interrupted. Inspect the retained worktree, then use Update from main or Resolve conflicts."
                    store.update(task_id, status="merge_failed", note=note)
                    trail.safe_add(f"task:{task_id}", "orchestrator", "note", "Update interrupted", note)
                    continue
                node = graph.pending_node(task_id)
                if node is None and status == "queued":
                    continue
                if node is None or node in graph.WORKER_STEPS:
                    note = ("Nexo restarted during the worker round. Resume starts a new round in the same worktree."
                            if node in graph.WORKER_STEPS else "Nexo restarted without a resumable checkpoint. Resume starts a new round in the same worktree.")
                    store.update(task_id, status="interrupted", note=note)
                    trail.safe_add(f"task:{task_id}", "orchestrator", "note", "Task interrupted by restart", note,
                                   {"node": node, "round": row["rounds"] or 0})
                    logging.getLogger(__name__).info("Startup recovery: task %s interrupted (%s)", task_id, node)
                    continue
            # The execution entrypoint acquires its own claim and rechecks the
            # receipt. Never retain a claim in the launching thread.
            with _active_lock:
                if task_id in _active:
                    continue
                _in_background(task_id, graph.resume_step, task_id, True)
                recovered.add(task_id)
        except operations.Busy:
            continue  # another process still owns the lifecycle
        except Exception:
            # A damaged checkpoint must not prevent recovery of the other tasks
            # or stop the queue runner from starting.
            logging.getLogger(__name__).exception("Startup recovery failed for task %s", task_id)
    return recovered


def start_background(httpd: Server) -> threading.Event:
    """Recover orphan tasks once, then start pending approvals and the queue."""
    global _queue_thread, _queue_stop, _recovered_startup, _restart_httpd
    with _background_lock:
        _restart_httpd = httpd
        recovered = set()
        if not _recovered_startup:
            recovered = _recover_orphans()
            _recovered_startup = True
        if _queue_thread is None or not _queue_thread.is_alive():
            # Exclude even recoveries that finished before this call: they may
            # already have merged or returned to approval after a conflict.
            if recovered:
                run_pending_approve(skip_task_ids=recovered)
            else:
                run_pending_approve()
            _queue_stop = threading.Event()
            _queue_thread = threading.Thread(
                target=_queue_runner, args=(_queue_stop,), name="nexo-queue", daemon=True,
            )
            _queue_thread.start()
        httpd.queue_stop = _queue_stop
        return _queue_stop


def _detail(task_id: str) -> dict | None:
    row = store.get(task_id)
    if row is None:
        return None
    data = _row(row)
    data["options"] = store.options(row)
    data["objective"] = objectives.get(row["objective_id"]) if row["objective_id"] else None
    data["merge_conflicts"] = json.loads(row["merge_conflicts"] or "[]")
    if row["status"] in ("failed", "error") and not data["running"]:
        data["pending_node"] = graph.pending_node(row["id"])
    if row["status"] in ("awaiting_approval", "merge_failed", "failed", "error"):
        try:
            data["readiness"] = mergeflow.item_readiness(dict(row), task=True)
            live_conflicts = data["readiness"].get("conflicts", [])
            data["merge_conflicts"] = (live_conflicts if row["status"] == "awaiting_approval"
                                       else live_conflicts or data["merge_conflicts"])
        except (gitops.GitError, OSError) as exc:
            data["readiness"] = {"ready": False, "summary": str(exc), "checks": []}
    wt = Path(row["worktree"])
    data["diff_stat"] = data["diff"] = ""
    if wt.exists():
        try:
            data["diff_stat"] = gitops.diff_stat(wt, row["base"])
            data["diff"] = gitops.diff(wt, row["base"])[:MAX_DIFF_CHARS]
        except gitops.GitError as exc:
            data["diff_stat"] = str(exc)
        if data["running"]:
            try:
                # Compare the branch's starting point to the working tree so
                # staged and unstaged edits are counted together with commits.
                base = gitops.git("merge-base", row["base"], "HEAD", cwd=wt).strip()
                stats = gitops.git("diff", "--numstat", "--no-renames", base, "--", cwd=wt)
                added = removed = 0
                for record in stats.splitlines():
                    parts = record.split("\t", 2)
                    if len(parts) == 3:
                        added += int(parts[0]) if parts[0].isdigit() else 0
                        removed += int(parts[1]) if parts[1].isdigit() else 0
                files = work.touched(dict(row))
                untracked = gitops.git("ls-files", "--others", "--exclude-standard", "-z", cwd=wt)
                for name in filter(None, untracked.split("\0")):
                    if name not in files:
                        continue
                    # --no-index returns 1 for a difference, including a new
                    # file. Let Git handle binary files and line counting.
                    result = subprocess.run(
                        ["git", "diff", "--no-index", "--numstat", "--", "/dev/null", name],
                        cwd=wt, capture_output=True, text=True, encoding="utf-8", errors="replace", **HIDDEN,
                    )
                    if result.returncode == 1:
                        for record in result.stdout.splitlines():
                            parts = record.split("\t", 2)
                            if len(parts) == 3:
                                added += int(parts[0]) if parts[0].isdigit() else 0
                                removed += int(parts[1]) if parts[1].isdigit() else 0
                data["live_changes"] = {"files": files, "added": added, "removed": removed}
            except (gitops.GitError, OSError):
                pass
    log_dir = config.home() / "logs" / row["id"]
    archived = log_dir / "final.diff"
    if not data["diff"] and archived.exists():
        stat, _, body = archived.read_text(encoding="utf-8", errors="replace").partition("\n\n")
        data["diff_stat"], data["diff"] = stat, body[:MAX_DIFF_CHARS]
    logs = []
    secret_values = connections.known_values()  # live logs: never show a stored token
    if log_dir.exists():
        for path in sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime):
            text = path.read_text(encoding="utf-8", errors="replace")
            logs.append({"name": path.name, "text": connections.redact(text[-MAX_LOG_CHARS:], secret_values)})
    data["trail"] = trail.events(row["id"])
    data["followups"] = store.followups(row["id"])
    if data["running"] and row["status"].startswith(("working", "auto-resolving")):
        started = next((event for event in reversed(data["trail"])
                        if event["actor"] == "worker" and event["kind"] == "started"
                        and event["round"] == row["rounds"]), None)
        if started:
            data["current_round_seconds"] = max(0, (
                datetime.now(timezone.utc) - datetime.fromisoformat(started["created_at"])
            ).total_seconds())
    data["logs"] = logs
    return data


class Handler(BaseHTTPRequestHandler):
    server_version = "nexo"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _asset(self, name: str) -> bytes:
        snapshot = getattr(self.server, "ui_files", {})
        return snapshot[name] if name in snapshot else resources.files("nexo").joinpath(name).read_bytes()

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(payload, default=str).encode("utf-8"), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _local_host(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")

    def _authorized(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Nexo-Token", ""), TOKEN)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self):
        if not self._local_host():
            return self._error(HTTPStatus.FORBIDDEN, "Host not allowed")
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            return self._json(200, {"app": "nexo", "version": __version__, "installed": _installed_version(),
                                    **runtime.health(), "restart_available": bool(getattr(self.server, "restart_callback", None))})
        if path == "/":
            html = self._asset("ui/index.html").decode("utf-8")
            return self._send(200, html.replace("__NEXO_TOKEN__", TOKEN).encode("utf-8"), "text/html; charset=utf-8")
        if path in ("/favicon.png", "/favicon.ico"):
            return self._send(200, resources.files("nexo").joinpath("ui/nexo.png").read_bytes(), "image/png")
        if path in ASSETS:
            file, mime = ASSETS[path]
            return self._send(200, self._asset(file), mime)
        static = UI_STATIC_PATH.match(path)
        if static and static.group(1) == static.group(3):
            folder, stem, ext = static.groups()
            rel = f"ui/{folder}/{stem}.{ext}"
            mime = "text/css" if ext == "css" else "text/javascript"
            snapshot = getattr(self.server, "ui_files", {})
            if rel in snapshot:
                return self._send(200, snapshot[rel], mime)
            file = resources.files("nexo").joinpath(rel)
            if file.is_file():
                return self._send(200, file.read_bytes(), mime)
            return self._error(404, "Not found")
        logo = LOGO_PATH.match(path)
        if logo:
            file = resources.files("nexo").joinpath(f"ui/logos/{logo.group(1)}.svg")
            if file.is_file():
                return self._send(200, file.read_bytes(), "image/svg+xml")
            return self._error(404, "Not found")
        if not self._authorized():
            return self._error(HTTPStatus.UNAUTHORIZED, "Missing or invalid token")
        if path == "/api/restart":
            return self._json(200, _restart_status())
        activity_match = re.fullmatch(r"/api/tasks/([0-9a-f]{4,32})/activity", path)
        if activity_match:
            row = store.get(activity_match.group(1))
            if row is None:
                return self._error(404, "Task not found")
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            try:
                after = int(query.get("after", ["0"])[0])
                if after < 0:
                    raise ValueError
            except ValueError:
                return self._error(400, "after must be a nonnegative byte offset")
            return self._json(200, activity.page(dict(row), after, query.get("source", [None])[0],
                                                 running=row["id"] in _active))
        if path == "/api/tasks":
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            if "since" in query:
                try:
                    since = datetime.fromisoformat(query["since"][0].replace("Z", "+00:00"))
                    if since.tzinfo is None:
                        raise ValueError("Timezone required")
                except ValueError:
                    return self._error(400, "since must be an ISO timestamp with timezone")
                # Capture before reading so concurrent changes are seen next poll.
                server_time = datetime.now(timezone.utc).isoformat()
                rows = store.tasks_since(since.astimezone(timezone.utc).isoformat())
                return self._json(200, {"tasks": _task_rows(rows), "server_time": server_time})
            return self._json(200, _task_rows(store.all_tasks(200, include_pending=True)))
        if path == "/api/projects":
            return self._json(200, [_queue_project(p) for p in projects.all_projects(
                include_archived="archived" in parse_qs(urlsplit(self.path).query))])
        project = re.fullmatch(r"/api/projects/([0-9a-f]{8})", path)
        if project:
            result = projects.get(project.group(1))
            return self._json(200, _queue_project(result)) if result else self._error(404, "Project not found")
        if path == "/api/objectives":
            return self._json(200, objectives.all_objectives())
        planning = re.fullmatch(r"/api/objectives/([0-9a-f]{8})/plan/([0-9a-f]{16})", path)
        if planning:
            result = _plan_job(planning.group(1), planning.group(2))
            return self._json(200, result) if result else self._error(404, "Planning job expired or was not found; plan again")
        objective = re.fullmatch(r"/api/objectives/([0-9a-f]{8})", path)
        if objective:
            result = objectives.get(objective.group(1))
            return self._json(200, result) if result else self._error(404, "Objective not found")
        if path == "/api/agents":
            snap = availability.snapshot()
            if any(_stale(e) for e in snap.values()):
                _refresh_in_background()
            return self._json(200, list(snap.values()))
        query = parse_qs(urlsplit(self.path).query)
        if path in ("/api/workspace/tree", "/api/workspace/file", "/api/workspace/changes"):
            try:
                target_args = {key: (query.get(key) or [""])[0] for key in ("repo", "task_id", "work_id")}
                root = workspace.target(**target_args)
                relative = (query.get("path") or [""])[0]
                if path.endswith("/changes"):
                    return self._json(200, workspace.changes(**target_args, path=relative))
                result = workspace.tree(root, relative) if path.endswith("/tree") else workspace.read(root, relative)
                return self._json(200, result)
            except (ValueError, OSError, gitops.GitError) as exc:
                return self._error(400, str(exc))
        if path == "/api/terminals":
            return self._json(200, terminals.manager.list())
        terminal = TERMINAL_PATH.match(path)
        if terminal and not terminal.group(2):
            try:
                return self._json(200, terminals.manager.get(terminal.group(1)).poll(int((query.get("cursor") or ["0"])[0])))
            except (ValueError, OSError) as exc:
                return self._error(400, str(exc))
        if path == "/api/repos":
            recent = store.recent_repos()
            found = gitops.discover_repos(REPOS_ROOT)
            return self._json(200, {"recent": recent, "all": sorted(set(found) | set(recent), key=str.lower)})
        if path == "/api/branches":
            try:
                repo = gitops.repo_root(Path((query.get("repo") or ["."])[0]))
                return self._json(200, gitops.branches(repo))
            except (gitops.GitError, OSError) as exc:
                return self._error(400, f"Not a git repo: {exc}")
        if path == "/api/models":
            return self._json(200, {
                name: {"models": a.models(), "efforts": list(a.efforts),
                       "permissions": name in ("claude", "codex", "antigravity")}
                for name, a in ((n, agents.get(n)) for n in agents.names())
            })
        if path == "/api/roles":
            data = roles.load()
            for role, mode in roles.modes().items():
                data[role]["mode"] = mode
            return self._json(200, data)
        if path == "/api/routing/preview":
            from . import routing
            out = {}
            for role in ("advisor", "worker", "reviewer"):
                try:
                    out[role] = routing.preview(role)
                except Exception as exc:
                    out[role] = {"error": str(exc)}
            return self._json(200, out)
        if path == "/api/chat/threads":
            return self._json(200, chat.list_threads())
        chat_thread = CHAT_THREAD_PATH.match(path)
        if chat_thread and not chat_thread.group(2):
            result = chat.get_thread(chat_thread.group(1))
            return self._json(200, result) if result else self._error(404, "Thread not found")
        if path == "/api/settings":
            return self._json(200, settings.load())
        if path == "/api/navigation":
            return self._json(200, {**navigation.load(), "defaults": navigation.defaults()["items"]})
        work_review = WORK_REVIEW.match(path)
        if work_review:
            try:
                if work_review.group(2) == "diff":
                    return self._json(200, review.file_diff(work_review.group(1), (query.get("file") or [""])[0]))
                return self._json(200, review.cached_summary(work_review.group(1)) or {})
            except (ValueError, gitops.GitError) as exc:
                return self._error(400, str(exc))
        flow = WORK_FLOW.match(path)
        if flow and flow.group(2) == "readiness":
            try:
                return self._json(200, mergeflow.readiness(flow.group(1)))
            except (ValueError, gitops.GitError) as exc:
                return self._error(400, str(exc))
        if path == "/api/workers":
            data = work.workers((query.get("repo") or [None])[0])
            for item in data["workers"]:
                if item.get("kind") == "work" and item["status"] == "submitted":
                    try:
                        r = mergeflow.cached_readiness(item)
                        item["readiness"] = {"ready": r["ready"], "summary": r["summary"], "already_merged": r.get("already_merged")}
                        # "ready to merge" only when the checklist passes; otherwise it is in review.
                        item["activity"]["state"] = "ready to merge" if r["ready"] else "in review"
                    except (ValueError, gitops.GitError):
                        item["activity"]["state"] = "in review"
            states = [w["activity"]["state"] for w in data["workers"]]
            data["summary"]["ready"] = sum(1 for st in states if st in ("ready to merge", "awaiting approval"))
            data["summary"]["review"] = sum(1 for st in states if st == "in review")
            return self._json(200, data)
        if path == "/api/coord":
            return self._json(200, coord.overview())
        if path == "/api/work":
            repo = (query.get("repo") or [None])[0]
            return self._json(200, work.items(repo, include_closed=bool(query.get("all"))))
        if path == "/api/usage":
            return self._json(200, {"agents": usage.all_status(agents.names()), "policy": usage.policy()})
        if path == "/api/catalog":
            return self._json(200, [
                {"name": n, "display": agents.DISPLAY_NAMES.get(n, n), "builtin": n in agents.BUILTIN,
                 "logo": f"/logos/{agents.LOGOS[n]}.svg" if agents.LOGOS.get(n) else "",
                 "mcp": connections.mcp_support(n), "spec": agents.custom_spec(n)}
                for n in agents.names()])
        if path == "/api/agent-presets":
            added = set(agents.names())
            return self._json(200, [
                {"key": k, **p, "installed": bool(shutil.which(p["executable"])), "added": k in added}
                for k, p in agents.PRESETS.items()])
        if path == "/api/harnesses":
            return self._json(200, {n: agents.harness_info(n) for n in agents.names()})
        if path == "/api/connections":
            return self._json(200, {"mcp": connections.mcp_servers(), "secrets": connections.secrets(),
                                    "discovered": connections.discover(), "support": connections.support()})
        if path == "/api/access":
            return self._json(200, connections.available((query.get("repo") or [None])[0]))
        if path == "/api/context/graph":
            return self._json(200, context.graph())
        if path == "/api/context/pack":
            try:
                return self._json(200, context.pack((query.get("repo") or ["."])[0],
                                                    int((query.get("budget") or [context.DEFAULT_BUDGET_TOKENS])[0])))
            except (gitops.GitError, OSError, ValueError) as exc:
                return self._error(400, str(exc))
        if path == "/api/context/facts":
            return self._json(200, context.facts((query.get("repo") or [None])[0],
                                                 include_history=bool(query.get("history"))))
        if path == "/api/scoreboard":
            return self._json(200, {**insights.scoreboard(), "bench": bench.progress(),
                                    "suite": [{"name": t["name"], "task": t["task"]} for t in bench.SUITE]})
        match = TASK_PATH.match(path)
        if match and match.group(2) == "trail":
            row = store.get(match.group(1))
            return self._json(200, trail.events(row["id"])) if row else self._error(404, "Task not found")
        if match and not match.group(2):
            detail = _detail(match.group(1))
            return self._json(200, detail) if detail else self._error(404, "Task not found")
        return self._error(404, "Not found")

    def do_POST(self):
        global _restart_pending, _restart_drain, _restart_httpd, _restart_cancelled_code
        if not self._local_host():
            return self._error(HTTPStatus.FORBIDDEN, "Host not allowed")
        if not self._authorized():
            return self._error(HTTPStatus.UNAUTHORIZED, "Missing or invalid token")
        try:
            body = self._body()
        except (ValueError, UnicodeDecodeError):
            return self._error(400, "Invalid JSON")
        path = self.path.split("?", 1)[0]
        try:
            if _restart_pending:
                raise ValueError("Nexo is restarting")
            if path == "/api/projects":
                return self._json(201, _queue_project(projects.create(body.get("name", ""), body.get("repos"),
                                                                     body.get("check_cmd", ""), body.get("roles"),
                                                                     body.get("review_auto_fix"))))
            project_action = re.fullmatch(r"/api/projects/([0-9a-f]{8})/(archive|restore|delete)", path)
            if project_action:
                project_id, action = project_action.groups()
                with _active_lock:
                    project = projects.get(project_id)
                    if not project:
                        return self._error(404, "Project not found")
                    if action == "delete" and body.get("confirm_name") != project["name"]:
                        raise ValueError("Confirm deletion with the project name")
                    result = projects.lifecycle(project_id, action)
                return self._json(200, result)
            project = re.fullmatch(r"/api/projects/([0-9a-f]{8})", path)
            if project:
                if not projects.get(project.group(1)):
                    return self._error(404, "Project not found")
                return self._json(200, _queue_project(projects.update(project.group(1), body)))
            if path == "/api/objectives":
                return self._json(201, objectives.save(body))
            objective_action = re.fullmatch(r"/api/objectives/([0-9a-f]{8})/(plan|run_next|approve_ready)", path)
            if objective_action:
                obj = objectives.get(objective_action.group(1))
                if not obj:
                    return self._error(404, "Objective not found")
                if objective_action.group(2) == "approve_ready":
                    added, groups = [], {}
                    for task in store.all_tasks(-1):
                        if task["objective_id"] == obj["id"] and task["status"] in ("awaiting_approval", "approved", "train_queued"):
                            try:
                                row = merge_train.add(task["id"])
                            except (ValueError, gitops.GitError):
                                continue
                            added.append(row["id"])
                            groups[(row["repo"], row["base"])] = row["id"]
                    for (repo, base), task_id in groups.items():
                        _in_background(task_id, merge_train.run, repo, base)
                    return self._json(202, {"queued": added})
                if objective_action.group(2) == "run_next":
                    started = _queue_tick(obj["id"])
                    return self._json(200, {"started": started})
                indices = body.get("criteria", [])
                if (not isinstance(indices, list) or not indices
                        or any(type(i) is not int or not 0 <= i < len(obj["criteria"]) for i in indices)
                        or len(indices) != len(set(indices))):
                    raise ValueError("Select valid criteria to plan")
                project = projects.get(obj["project_id"])
                repo = body.get("repo") or project["repos"][0]
                objectives.validate_repo(obj["id"], repo)
                role = roles.load()["advisor"]
                job_id = _start_plan_job(obj, indices, repo, role)
                return self._json(200, {"job": job_id})
            objective = re.fullmatch(r"/api/objectives/([0-9a-f]{8})", path)
            if objective:
                if not objectives.get(objective.group(1)):
                    return self._error(404, "Objective not found")
                return self._json(200, objectives.save(body, objective.group(1)))
            if path == "/api/settings":
                return self._json(200, settings.save(body))
            if path == "/api/restart":
                when = body.get("when", "now")
                if when not in ("now", "idle", "cancel"):
                    raise ValueError("Restart when must be now, idle or cancel")
                if when in ("idle", "cancel"):
                    with _active_lock:
                        if _restart_pending:
                            raise ValueError("Nexo is restarting")
                        if not getattr(self.server, "restart_callback", None):
                            raise ValueError("Restart is unavailable for this embedded server; reopen Nexo")
                        _restart_httpd = self.server
                        _restart_drain = when == "idle"
                        if when == "cancel":
                            _restart_cancelled_code = runtime.health().get("disk_code")
                        self._json(202 if _restart_drain else 200, _restart_status())
                    if when == "idle":
                        _restart_tick(self.server)
                    return
                with _active_lock:
                    if _restart_pending:
                        raise ValueError("Nexo is restarting")
                    if any(t["alive"] for t in terminals.manager.list()):
                        raise ValueError("Close running terminals before restarting Nexo")
                    if _active:
                        raise ValueError("Wait for running tasks to finish before restarting Nexo")
                    callback = getattr(self.server, "restart_callback", None)
                    if not callback:
                        raise ValueError("Restart is unavailable for this embedded server; reopen Nexo")
                    _restart_pending = True
                self._json(202, {"restarting": True})
                threading.Thread(target=callback, name="nexo-restart", daemon=True).start()
                return
            if path == "/api/navigation":
                return self._json(200, navigation.save(body))
            if path in ("/api/workspace/save", "/api/workspace/vscode", "/api/terminals"):
                root = workspace.target(body.get("repo") or "", body.get("task_id") or "", body.get("work_id") or "")
                if path == "/api/terminals":
                    with _active_lock:
                        if _restart_drain or _restart_pending:
                            raise ValueError("Nexo is restarting; cancel the idle restart to open a terminal")
                        return self._json(201, terminals.manager.create(root, body.get("profile") or "shell",
                            body.get("task_id") or "", body.get("rows", 24), body.get("cols", 100)))
                if path.endswith("/vscode"):
                    return self._json(200, workspace.open_vscode(root, body.get("path") or ""))
                return self._json(200, workspace.save(root, body.get("path") or "", body.get("content"), body.get("version") or ""))
            terminal = TERMINAL_PATH.match(path)
            if terminal and terminal.group(2):
                session_id, action = terminal.groups()
                session = terminals.manager.get(session_id)
                if action == "close":
                    terminals.manager.close(session_id)
                elif action == "input":
                    session.write(body.get("data", ""))
                else:
                    session.resize(body.get("rows", 24), body.get("cols", 100))
                return self._json(200, {"id": session_id})
            if path == "/api/agents/refresh":
                return self._json(200, list(availability.refresh().values()))
            agent = AGENT_PATH.match(path)
            if agent:
                name = agent.group(1)
                if name not in agents.names():
                    raise ValueError(f"Unknown agent '{name}'")
                threading.Thread(target=availability.verify, args=(name,), daemon=True).start()
                return self._json(202, {"name": name, "verifying": True})
            if path == "/api/tasks":
                ids = _create_tasks(body)
                if not body.get("backlog"):
                    for task_id in ids:
                        _in_background(task_id, graph.execute, task_id)
                return self._json(201, {"id": ids[0], "ids": ids})
            backlog_action = re.fullmatch(r"/api/tasks/([0-9a-f]{4,32})/(ready|unready|priority)", path)
            if backlog_action:
                return self._json(200, _backlog_action(backlog_action.group(1), backlog_action.group(2), body))
            start_action = re.fullmatch(r"/api/tasks/([0-9a-f]{4,32})/start", path)
            if start_action:
                return self._json(202, _start_task(start_action.group(1), body))
            followup_action = re.fullmatch(r"/api/tasks/([0-9a-f]{4,32})/followups/([0-9a-f]{4,32})/(backlog|dismiss)", path)
            if followup_action:
                tid, fid, action = followup_action.groups()
                if action == "backlog":
                    return self._json(201, graph.create_followup_backlog(tid, fid))
                return self._json(200, graph.dismiss_followup(tid, fid))
            queue_project = re.fullmatch(r"/api/projects/([0-9a-f]{8})/queue", path)
            if queue_project:
                project = projects.get(queue_project.group(1))
                if not project:
                    return self._error(404, "Project not found")
                if "queue_enabled" in body and type(body["queue_enabled"]) is not bool:
                    raise ValueError("queue_enabled must be a boolean")
                if "max_parallel" in body and (type(body["max_parallel"]) is not int or not 1 <= body["max_parallel"] <= 4):
                    raise ValueError("max_parallel must be an integer between 1 and 4")
                with _active_lock:
                    store.queue_enabled(project["id"], body.get("queue_enabled"))
                    store.max_parallel(project["id"], body.get("max_parallel"))
                return self._json(200, _queue_project(project))
            if path == "/api/usage-policy":
                return self._json(200, usage.save_policy(body.get("reserve_percent", 20), body.get("conserve_percent", 70),
                                                         body.get("fallback", True), body.get("live_usage", False)))
            summary = WORK_REVIEW.match(path)
            if summary and summary.group(2) == "summary":
                return self._json(200, review.summarize(summary.group(1)))
            flow = WORK_FLOW.match(path)
            if flow and flow.group(2) == "rebase":
                return self._json(200, mergeflow.rebase(flow.group(1)))
            if flow and flow.group(2) == "retarget":
                return self._json(200, mergeflow.retarget(flow.group(1), body.get("base") or None))
            if flow and flow.group(2) == "ask":
                return self._json(200, mergeflow.ask_agent(flow.group(1), body.get("problem", ""), body.get("detail", "")))
            work_action = WORK_PATH.match(path)
            if work_action:
                action, work_id = work_action.group(2), work_action.group(1)
                if action == "nudge":
                    return self._json(200, work.nudge(work_id, body.get("note", "")))
                if action == "reassign":
                    return self._json(200, work.reassign(work_id, body.get("agent", ""), body.get("note", "")))
                if action == "supersede":
                    return self._json(200, work.close_superseded(work_id, body.get("task_id", "")))
                fn = {"merge": work.merge, "abandon": work.abandon, "reopen": work.reopen,
                      "pause": work.pause, "archive": work.archive}[action]
                return self._json(200, fn(work_action.group(1)))
            if path == "/api/custom-agents":
                result = agents.save_custom(body.get("name", ""), body.get("spec") or {})
                availability.refresh([result["name"]])
                return self._json(201, result)
            custom = CUSTOM_DELETE.match(path)
            if custom:
                agents.delete_custom(custom.group(1))
                return self._json(200, {"deleted": custom.group(1)})
            if path == "/api/mcp":
                return self._json(201, connections.save_mcp(body.get("name", ""), body.get("spec") or {}))
            if path == "/api/mcp/import":
                return self._json(201, connections.import_server(body.get("source", ""), body.get("name", "")))
            if path == "/api/secrets":
                value = body.get("value")
                return self._json(201, connections.set_secret(body.get("name", ""), body.get("env", ""),
                                                              value if value else None,
                                                              body.get("description", ""), body.get("scope")))
            removal = DELETE_PATH.match(path)
            if removal:
                (connections.delete_mcp if removal.group(1) == "mcp" else connections.delete_secret)(removal.group(2))
                return self._json(200, {"deleted": removal.group(2)})
            if path == "/api/context/facts":
                return self._json(201, context.add_fact(
                    body.get("project") or "global", body.get("kind", "decision"), body.get("text", ""),
                    pinned=bool(body.get("pinned")), replaces=body.get("replaces") or None))
            fact = FACT_PATH.match(path)
            if fact:
                context.update_fact(fact.group(1), pinned=body.get("pinned"), retire=bool(body.get("retire")))
                return self._json(200, {"id": fact.group(1)})
            if path == "/api/advise":
                task = body.get("task") or ""
                if len(task.strip()) < 8:
                    raise ValueError("Write a bit more before asking for advice")
                fn = advisor.ai if body.get("mode") == "ai" else advisor.local
                if body.get("mode") == "ai":
                    return self._json(200, advisor.ai(task, body.get("repo") or ".", body.get("title") or "",
                                                      body.get("current") or {}, think_harder=bool(body.get("think_harder"))))
                return self._json(200, fn(task, body.get("repo") or ".", body.get("title") or "",
                                          body.get("current") or {}))
            if path == "/api/plan":
                role = roles.load()["planner"]
                agent = body.get("agent") or role["agent"]
                _ensure_available([agent])
                result = planner.plan(
                    body.get("request", ""), Path(body.get("repo") or "."), agent,
                    body.get("model", role["model"]) or "", body.get("effort", role["effort"]) or "",
                )
                return self._json(200, result)
            if path == "/api/roles":
                return self._json(200, roles.save(body.get("role"), body.get("agent"),
                                                  body.get("model", ""), body.get("effort", ""),
                                                  mode=body.get("mode")))
            if path == "/api/chat/send":
                return self._json(200, chat.send(
                    body.get("thread_id") or None,
                    body.get("text") or "",
                    body.get("agent") or "auto",
                    body.get("model") or "",
                    body.get("effort") or "",
                ))
            chat_thread = CHAT_THREAD_PATH.match(path)
            if chat_thread and chat_thread.group(2) == "delete":
                if not chat.delete_thread(chat_thread.group(1)):
                    return self._error(404, "Thread not found")
                return self._json(200, {"deleted": chat_thread.group(1)})
            if path == "/api/bench":
                candidates = body.get("candidates") or []
                _ensure_available([c.get("agent") for c in candidates])
                run_id = bench.run(candidates, body.get("tasks") or None)
                return self._json(202, {"run_id": run_id})
            match = TASK_PATH.match(path)
            if match and match.group(2):
                action = match.group(2)
                if match.group(1) in _active:
                    raise ValueError("Task is already running")
                if action in ("train_add", "train_run"):
                    row = store.get(match.group(1))
                    if row is None:
                        raise ValueError("Task not found")
                    if action == "train_add":
                        merge_train.add(row["id"])
                    else:
                        _in_background(row["id"], merge_train.run, row["repo"], row["base"])
                    return self._json(202, {"id": row["id"], "action": action})
                if action == "approve" and runtime.health()["stale"]:
                    # Validate the waiting state here; fresh code checks merge blockers.
                    row = graph.check_decision(match.group(1), "queue_approve")
                    _in_background(row["id"], _merge_on_disk, row["id"])
                    return self._json(202, {"id": row["id"], "action": action})
                row = graph.check_decision(match.group(1), action)
                feedback = (body.get("feedback") or "").strip()
                if action == "queue_approve":
                    queue_approve(row["id"], cancel=bool(body.get("cancel")))
                    return self._json(200, {"id": row["id"], "action": action})
                if action == "resume_step":
                    _in_background(row["id"], graph.resume_step, row["id"])
                    return self._json(202, {"id": row["id"], "action": action})
                if action == "discard":
                    graph.discard_failed(row["id"])
                    return self._json(200, {"id": row["id"], "action": action})
                if action == "retry":
                    agent = body.get("agent") or row["agent"]
                    agents.get(agent)
                    _ensure_available([agent])
                    if row["status"] == "no_changes" and not feedback:
                        raise ValueError("Retry with instructions requires instructions")
                    _in_background(row["id"], graph.retry, row["id"], feedback, agent, body.get("model"))
                    return self._json(202, {"id": row["id"], "action": action})
                if action == "revise" and not feedback:
                    raise ValueError("Revise needs feedback for the worker")
                if action in ("rebase", "resolve"):
                    _in_background(row["id"], graph.recover, row["id"], action)
                else:
                    _in_background(row["id"], graph.resume, row["id"], action, feedback)
                return self._json(202, {"id": row["id"], "action": action})
        except ParallelLimitError as exc:
            return self._json(409, {"error": str(exc), "code": "parallel_limit",
                                    "running": exc.running, "limit": exc.limit})
        except (ValueError, gitops.GitError, OSError, EOFError) as exc:
            return self._error(400, str(exc))
        return self._error(404, "Not found")


def _installed_version() -> str:
    """Version of the code on disk. Differs from __version__ after an update until Nexo restarts."""
    try:
        text = (Path(__file__).with_name("__init__.py")).read_text(encoding="utf-8")
        return re.search(r'__version__\s*=\s*"([^"]+)"', text).group(1)
    except (OSError, AttributeError):
        return __version__


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server bind the same port silently,
    # leaving an old process answering requests. Refuse instead.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        # Keep one coherent UI/backend version while source files are updated.
        names = {"ui/index.html", *(file for file, _ in ASSETS.values())}
        ui_root = resources.files("nexo").joinpath("ui")
        for folder, ext in (("css", ".css"), ("js", ".js")):
            sub = ui_root.joinpath(folder)
            if hasattr(sub, "is_dir") and sub.is_dir():
                for entry in sub.iterdir():
                    if entry.is_file() and entry.name.endswith(ext):
                        names.add(f"ui/{folder}/{entry.name}")
        self.ui_files = {name: resources.files("nexo").joinpath(name).read_bytes() for name in names}
        super().__init__(*args, **kwargs)

    def shutdown(self):
        if getattr(self, "queue_stop", None) is not None:
            self.queue_stop.set()
        super().shutdown()

    def server_close(self):
        if getattr(self, "queue_stop", None) is not None:
            self.queue_stop.set()
        terminals.manager.close_all()
        super().server_close()


def serve(port: int = 8765, open_browser: bool = True) -> None:
    try:
        httpd = Server(("127.0.0.1", port), Handler)
    except OSError:
        sys.exit(f"Port {port} is already in use: another `nexo ui` is probably running. "
                 f"Open http://127.0.0.1:{port}/ or use --port.")
    url = f"http://127.0.0.1:{port}/"
    def restart():
        httpd.restart_requested = True
        httpd.shutdown()
    httpd.restart_callback = restart
    queue_stop = start_background(httpd)
    print(f"nexo dashboard on {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        queue_stop.set()
        httpd.server_close()
        if getattr(httpd, "restart_requested", False):
            from .app import launch
            launch("ui", port)
