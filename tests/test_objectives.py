import json
import sqlite3
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import pytest

from nexo import config, objectives, projects, store, work
from test_server import base_url, call


def task(repo, task_id="abc12345", status="queued"):
    store.create(id=task_id, task="Deliver feature", repo=str(repo), base="main", branch="feature",
                 worktree=str(repo / "wt"), agent="fake", status=status,
                 options=json.dumps({"check_cmd": "pytest -q"}))
    return task_id


def work_item(repo, item_id="def12345"):
    work._exec("INSERT INTO work (id, agent, repo, base, branch, worktree, intent, status, created_at, updated_at) "
               "VALUES (?, 'codex', ?, 'main', 'feature', ?, 'Feature work', 'active', ?, ?)",
               (item_id, str(repo), str(repo / "wt"), store._now(), store._now()))
    return item_id


def test_seed_from_tasks_and_work_is_idempotent(tmp_path):
    task(tmp_path / "one")
    work_item(tmp_path / "two")
    first = projects.all_projects()
    assert len(first) == 2
    assert projects.all_projects() == first
    assert projects.for_repo(str(tmp_path / "one"))["check_cmd"] == "pytest -q"
    assert projects.for_repo(str(tmp_path / "two"))["roles"] == {}


def test_project_discovery_includes_later_tasks_and_work(tmp_path):
    assert projects.all_projects() == []
    task(tmp_path / "one")
    first = projects.all_projects()
    work_item(tmp_path / "two")
    assert len(projects.all_projects()) == 2
    assert projects.get(first[0]["id"]) == first[0]


def test_concurrent_project_discovery_rechecks_under_write_lock(tmp_path, monkeypatch):
    task(tmp_path / "one")
    work_item(tmp_path / "two")
    candidates = projects._seed_candidates
    barrier = threading.Barrier(4)
    local = threading.local()

    def synchronized_candidates(conn):
        result = candidates(conn)
        if not getattr(local, "checked", False):
            local.checked = True
            # All callers discover the same missing repos before anyone seeds.
            barrier.wait(timeout=5)
        return result

    monkeypatch.setattr(projects, "_seed_candidates", synchronized_candidates)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: projects.all_projects(), range(4)))
    assert len(results[0]) == 2
    assert all(result == results[0] for result in results)


@pytest.mark.parametrize("state", ["backlog", "ready", "queued", "working", "awaiting_approval"])
def test_project_delete_refused_with_open_tasks(base_url, tmp_path, state):
    task(tmp_path, status=state)
    project = projects.all_projects()[0]
    status, result = call(f"{base_url}/api/projects/{project['id']}/delete", "POST", {"confirm_name": project["name"]})
    assert status == 400 and "open tasks" in result["error"] and "Archive" in result["error"]
    assert projects.get(project["id"])


def test_project_delete_refused_with_open_work_and_active_objectives(base_url, tmp_path):
    work_item(tmp_path)
    project = projects.all_projects()[0]
    obj = objectives.save({"project_id": project["id"], "title": "Still active"})
    url = f"{base_url}/api/projects/{project['id']}/delete"
    status, result = call(url, "POST", {"confirm_name": project["name"]})
    assert status == 400 and "open work" in result["error"] and "active objectives" in result["error"]
    work._exec("UPDATE work SET status='merged'")
    assert call(url, "POST", {"confirm_name": project["name"]})[0] == 400
    assert objectives.get(obj["id"])


def test_project_delete_keeps_history_and_files_without_reseeding(base_url, tmp_path):
    tid = task(tmp_path, status="merged")
    wid = work_item(tmp_path)
    work._exec("UPDATE work SET status='merged'")
    project = projects.all_projects()[0]
    obj = objectives.save({"project_id": project["id"], "title": "Finished", "status": "done",
                           "link_tasks": [tid], "link_work": [wid]})
    store.queue_enabled(project["id"], False)
    marker = tmp_path / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    url = f"{base_url}/api/projects/{project['id']}/delete"
    assert call(url, "POST", {"confirm_name": project["name"]}, token=None)[0] == 401
    assert call(url, "POST", {})[0] == 400
    assert call(url, "POST", {"confirm_name": project["name"]})[0] == 200
    assert not projects.all_projects(include_archived=True)
    assert not projects.get(project["id"]) and not objectives.get(obj["id"])
    assert store.get(tid)["status"] == "merged" and store.get(tid)["objective_id"] is None
    assert work.get(wid)["status"] == "merged" and work.get(wid)["objective_id"] is None
    with store.connect() as conn:
        assert not conn.execute("SELECT * FROM project_queue WHERE project_id=?", (project["id"],)).fetchone()
    assert marker.read_text(encoding="utf-8") == "keep"


def test_archived_project_not_reseeded_and_restorable(base_url, tmp_path, monkeypatch):
    from nexo import server
    tid = task(tmp_path, status="ready")
    project = projects.all_projects()[0]
    obj = objectives.save({"project_id": project["id"], "title": "Resume later", "link_tasks": [tid]})
    url = f"{base_url}/api/projects/{project['id']}"
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    started = []
    monkeypatch.setattr(server, "_in_background", lambda tid, *args: started.append(tid))
    assert call(url + "/archive", "POST", {})[0] == 200
    assert projects.all_projects() == []
    assert len(projects.all_projects(include_archived=True)) == 1
    assert call(base_url + "/api/projects")[1] == []
    assert call(base_url + "/api/projects?archived=1")[1][0]["archived"] is True
    assert objectives.get(obj["id"])["status"] == "active"
    assert server._queue_tick() == [] and server._queue_tick(obj["id"]) == [] and not started
    assert call(url + "/restore", "POST", {})[0] == 200
    assert projects.all_projects()[0]["id"] == project["id"]
    assert not projects.get(project["id"])["archived"]
    assert objectives.get(obj["id"])["tasks"][0]["id"] == tid


def test_project_queue_ready_count_includes_dependency_blocked_items(base_url, tmp_path):
    task(tmp_path, status="ready")
    task(tmp_path, "abc54321", "ready")
    store.update("abc54321", depends_on=json.dumps(["not-merged"]))
    task(tmp_path / "other", "aaa11111", "ready")
    project = projects.for_repo(str(tmp_path))
    store.queue_enabled(project["id"], False)
    result = call(f"{base_url}/api/projects/{project['id']}")[1]
    assert result["queue_enabled"] is False and result["queue_ready_count"] == 2
    assert result["queue_next"]["id"] == "abc12345"


def test_progress_edit_unlink_and_atomic_validation(tmp_path):
    tid = task(tmp_path)
    wid = work_item(tmp_path)
    project = projects.all_projects()[0]
    objective = objectives.save({"project_id": project["id"], "title": "Ship feature",
                                 "criteria": [{"text": "Owner accepts", "met": False}],
                                 "link_tasks": [tid], "link_work": [wid]})
    oid = objective["id"]
    assert objective["progress"] == {"done": 0, "total": 2, "ratio": 0, "criteria_met": 0, "criteria_total": 1}
    store.update(tid, status="merged")
    assert objectives.get(oid)["progress"]["ratio"] == 0.5
    store.update(tid, status="rejected")
    assert objectives.get(oid)["progress"]["done"] == 0
    store.update(tid, status="merged")
    work._exec("UPDATE work SET status='merged' WHERE id=?", (wid,))
    result = objectives.save({"criteria": [{"text": "Owner accepts", "met": True}], "status": "done"}, oid)
    assert result["progress"]["done"] == 2 and result["progress"]["criteria_met"] == 1
    assert objectives.save({"unlink_tasks": [tid], "unlink_work": [wid]}, oid)["progress"]["total"] == 0
    assert store.get(tid)["objective_id"] is None
    with pytest.raises(ValueError, match="Unknown tasks"):
        objectives.save({"title": "Must roll back", "link_tasks": [tid, "missing"]}, oid)
    assert objectives.get(oid)["title"] == "Ship feature"
    assert store.get(tid)["objective_id"] is None
    task(tmp_path / "foreign", "abcd6789")
    with pytest.raises(ValueError, match="repository"):
        objectives.save({"link_tasks": ["abcd6789"]}, oid)


def test_configure_seeded_project_and_reuse_check_via_api(base_url, repo, monkeypatch):
    from nexo import server
    monkeypatch.setattr(server, "_in_background", lambda *args: None)
    work_item(repo)
    project = call(base_url + "/api/projects")[1][0]
    assert project["check_cmd"] == ""
    url = base_url + "/api/projects/" + project["id"]
    assert call(url, "POST", {"check_cmd": "pytest -q"}, token=None)[0] == 401
    status, updated = call(url, "POST", {"name": "Configured project", "check_cmd": "pytest -q",
                                        "roles": {"worker": {"agent": "fake"}}})
    assert status == 200
    assert updated["id"] == project["id"] and updated["created_at"] == project["created_at"]
    assert updated["repos"] == project["repos"]
    assert updated["roles"] == {"worker": {"agent": "fake"}}
    assert call(url)[1] == updated
    assert len(call(base_url + "/api/projects")[1]) == 1
    assert call(url, "POST", {"check_cmd": None})[0] == 400
    assert call(url, "POST", {"name": " "})[0] == 400
    assert call(url, "POST", {"roles": []})[0] == 400
    assert call(url, "POST", {"repos": ["elsewhere"]})[0] == 400
    assert call(url)[1] == updated
    assert call(base_url + "/api/projects/deadbeef")[0] == 404
    assert call(base_url + "/api/projects/deadbeef", "POST", {"check_cmd": "test"})[0] == 404
    status, created = call(base_url + "/api/tasks", "POST", {"repo": str(repo), "task": "Feature", "agent": "fake"})
    assert status == 201
    assert store.options(store.get(created["id"]))["check_cmd"] == "pytest -q"


def test_repeated_objective_links_preserve_stalled_work(base_url, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from nexo import coord, gitops, settings
    tid, wid = task(tmp_path), work_item(tmp_path)
    project = projects.all_projects()[0]
    obj = objectives.save({"project_id": project["id"], "title": "Ship",
                           "link_tasks": [tid], "link_work": [wid]})
    old = "2026-12-07T09:00:00+00:00"
    now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(store, "_now", lambda: now.isoformat())
    with store.connect() as conn:
        for table, item_id in (("tasks", tid), ("work", wid)):
            conn.execute(f"UPDATE {table} SET created_at=?, updated_at=? WHERE id=?", (old, old, item_id))
    monkeypatch.setattr(gitops, "git", lambda *args, **kwargs: "")
    monkeypatch.setattr(coord, "_rows", lambda *args: [])
    monkeypatch.setattr(settings, "load", lambda: {"idle_minutes": 15, "stalled_minutes": 60, "orphaned_minutes": 1440})
    # activity() checks for the worktree's .git marker even with mocked Git output.
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").touch()
    assert work.activity(work.get(wid), now)["state"] == "stalled"
    url = base_url + "/api/objectives/" + obj["id"]
    status, edited = call(url, "POST", {"criteria": [{"text": "Accepted", "met": True}],
                                       "link_tasks": [tid], "link_work": [wid]})
    assert status == 200 and edited["progress"]["criteria_met"] == 1
    assert store.get(tid)["updated_at"] == old
    assert work.get(wid)["updated_at"] == old
    assert work.activity(work.get(wid), now)["state"] == "stalled"
    call(url, "POST", {"unlink_tasks": [tid], "unlink_work": [wid]})
    assert work.get(wid)["objective_id"] is None
    call(url, "POST", {"link_tasks": [tid], "link_work": [wid]})
    assert work.get(wid)["objective_id"] == obj["id"]
    assert work.get(wid)["updated_at"] == now.isoformat()


def test_legacy_migration_retains_rows(tmp_path):
    # Emulate databases from before objective_id existed in either registry.
    with sqlite3.connect(config.db_path()) as conn:
        conn.executescript(store.SCHEMA + work.SCHEMA)
    task(tmp_path)
    work_item(tmp_path)
    assert store.get("abc12345")["objective_id"] is None
    assert work.get("def12345")["objective_id"] is None
    projects.all_projects()
    assert store.get("abc12345")["task"] == "Deliver feature"


def test_concurrent_dashboard_requests_upgrade_legacy_work(tmp_path, monkeypatch):
    for i in range(10):
        monkeypatch.setenv("NEXO_HOME", str(tmp_path / f"state-{i}"))
        with store.connect() as conn:
            conn.executescript(work.SCHEMA)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(fn) for fn in (projects.all_projects, objectives.all_objectives,
                                                   lambda: work._rows("SELECT * FROM work"))]
            assert [f.result() for f in futures] == [[], [], []]


def test_project_objective_endpoints_and_task_prefill(base_url, repo, monkeypatch):
    from nexo import server
    monkeypatch.setattr(server, "_in_background", lambda *args: None)
    status, project = call(base_url + "/api/projects", "POST", {"name": "Demo", "repos": [str(repo)], "check_cmd": "pytest -q"})
    assert status == 201
    url = base_url + "/api/objectives"
    assert call(url, token=None)[0] == 401
    status, obj = call(url, "POST", {"project_id": project["id"], "title": "Ship", "target_date": "2027-01-01"})
    assert status == 201
    status, created = call(base_url + "/api/tasks", "POST", {"repo": str(repo), "task": "Feature", "agent": "fake", "objective_id": obj["id"]})
    assert status == 201
    tid = created["id"]
    assert store.options(store.get(tid))["check_cmd"] == "pytest -q"
    assert store.get(tid)["objective_id"] == obj["id"]
    store.update(tid, status="merged")
    detail_url = url + "/" + obj["id"]
    assert call(detail_url)[1]["progress"]["ratio"] == 1
    assert call(base_url + "/api/tasks/" + tid)[1]["objective"]["title"] == "Ship"
    assert call(detail_url, "POST", {"unlink_tasks": [tid], "status": "dropped"})[1]["progress"]["total"] == 0
    assert call(url + "/deadbeef")[0] == 404
    assert call(detail_url, "POST", {"status": "invalid"})[0] == 400
    assert call(url, "POST", {"project_id": project["id"], "title": "Bad", "criteria": ["invalid"]})[0] == 400
    assert len(call(base_url + "/api/projects")[1]) == 1
    assert len(call(url)[1]) == 1


def test_link_existing_task_via_api(base_url, tmp_path):
    tid = task(tmp_path)
    project = call(base_url + "/api/projects")[1][0]
    obj = call(base_url + "/api/objectives", "POST", {"project_id": project["id"], "title": "Existing work"})[1]
    url = base_url + "/api/objectives/" + obj["id"]
    assert call(url, "POST", {"link_tasks": [tid]})[1]["progress"]["total"] == 1
    store.update(tid, status="merged")
    assert call(url)[1]["progress"]["done"] == 1


def test_criterion_link_validated_and_auto_ticks_only_on_merge(base_url, repo, monkeypatch):
    from nexo import server
    monkeypatch.setattr(server, "_in_background", lambda *args: None)
    project = projects.create("Demo", [str(repo)])
    obj = objectives.save({"project_id": project["id"], "title": "Ship",
                           "criteria": [{"text": "Accepted", "met": False}, {"text": "Other", "met": False}]})
    body = {"repo": str(repo), "task": "Deliver accepted feature", "agent": "fake", "backlog": True,
            "objective_id": obj["id"], "criterion_index": 0}
    for invalid in (-1, 2, True, "0"):
        assert call(base_url + "/api/tasks", "POST", {**body, "criterion_index": invalid})[0] == 400
    status, created = call(base_url + "/api/tasks", "POST", body)
    assert status == 201
    tid = created["id"]
    assert store.options(store.get(tid))["criterion_index"] == 0
    for state in ("backlog", "ready", "awaiting_approval", "rejected"):
        store.update(tid, status=state)
        assert not objectives.get(obj["id"])["criteria"][0]["met"]
    store.update(tid, status="merged")
    result = call(base_url + "/api/objectives/" + obj["id"])[1]
    assert result["criteria"] == [{"text": "Accepted", "met": True}, {"text": "Other", "met": False}]
    assert result["tasks"][0]["criterion_index"] == 0
    with store.connect() as conn:
        persisted = json.loads(conn.execute("SELECT criteria FROM objectives WHERE id=?", (obj["id"],)).fetchone()[0])
    assert persisted[0]["met"] is True


def test_objective_gets_execute_no_writes(base_url, tmp_path, monkeypatch):
    tid = task(tmp_path)
    project = projects.all_projects()[0]
    obj = objectives.save({"project_id": project["id"], "title": "Read only",
                           "criteria": [{"text": "Accepted", "met": False}], "link_tasks": [tid]})
    # Emulate an old merged task without running the merge hook or startup backfill.
    with store.connect() as conn:
        conn.execute("UPDATE tasks SET status='merged', options=? WHERE id=?",
                     (json.dumps({"criterion_index": 0}), tid))
    connect = store.connect
    statements = []

    @contextmanager
    def read_only_connection():
        with connect() as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(store, "connect", read_only_connection)
    assert call(base_url + "/api/objectives")[0] == 200
    code, result = call(base_url + "/api/objectives/" + obj["id"])
    assert code == 200
    assert result["criteria"][0]["met"] is False
    assert not any(sql.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE", "CREATE", "ALTER"))
                   for sql in statements)


def test_merge_finish_persists_criterion_and_is_idempotent(tmp_path):
    from nexo import graph

    tid = task(tmp_path)
    obj = objectives.save({"project_id": projects.all_projects()[0]["id"], "title": "Ship",
                           "criteria": [{"text": "Accepted", "met": False}], "link_tasks": [tid]})
    store.update(tid, options=json.dumps({"criterion_index": 0}))
    graph._finish({"task_id": tid}, "merged")
    with store.connect() as conn:
        before = dict(conn.execute("SELECT * FROM objectives WHERE id=?", (obj["id"],)).fetchone())
    assert json.loads(before["criteria"])[0]["met"] is True
    objectives.tick_criterion(tid)
    with store.connect() as conn:
        assert dict(conn.execute("SELECT * FROM objectives WHERE id=?", (obj["id"],)).fetchone()) == before


def test_startup_backfills_merged_criteria_once(tmp_path, monkeypatch):
    tid = task(tmp_path)
    obj = objectives.save({"project_id": projects.all_projects()[0]["id"], "title": "Ship",
                           "criteria": [{"text": "Accepted", "met": False}], "link_tasks": [tid]})
    with store.connect() as conn:
        conn.execute("UPDATE tasks SET status='merged', options=? WHERE id=?",
                     (json.dumps({"criterion_index": 0}), tid))
    # Simulate a fresh process opening an existing database.
    monkeypatch.setattr(store, "_initialized", set())
    with store.connect() as conn:
        criteria = conn.execute("SELECT criteria FROM objectives WHERE id=?", (obj["id"],)).fetchone()[0]
        assert json.loads(criteria)[0]["met"] is True
        conn.execute("UPDATE objectives SET criteria=? WHERE id=?",
                     (json.dumps([{"text": "Accepted", "met": False}]), obj["id"]))
    assert objectives.get(obj["id"])["criteria"][0]["met"] is False


def test_objective_advisor_drafts_are_read_only_and_accept_to_backlog(base_url, repo, monkeypatch):
    from nexo import server
    calls = []
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    monkeypatch.setattr(server.roles, "load", lambda: {"advisor": {"agent": "fake", "model": "advisor-model", "effort": "low"},
                                                      "worker": {"agent": "fake"}})
    def draft(request, path, agent, model, effort, **kwargs):
        calls.append((request, path, agent, model, effort))
        return {"instructions": json.dumps([{"criterion_index": 0, "title": "Ship the feature", "size": "S",
                                             "spec": "Implement feature\nCONTEXT MANIFEST\n- feature.py",
                                             "acceptance": "Feature works"}])}
    monkeypatch.setattr(server.planner, "plan", draft)
    project = projects.create("Demo", [str(repo)])
    obj = objectives.save({"project_id": project["id"], "title": "Ship",
                           "criteria": [{"text": "Feature works", "met": False}]})
    url = base_url + "/api/objectives/" + obj["id"] + "/plan"
    for indices in ([], [True], [-1], [1], [0, 0], [{}]):
        assert call(url, "POST", {"criteria": indices})[0] == 400
    status, result = call(url, "POST", {"criteria": [0]})
    assert status == 200 and not store.all_tasks(-1)
    assert calls[0][2:] == ("fake", "advisor-model", "low")
    assert "Read-only" in calls[0][0]
    item = wait_plan(url + "/" + result["job"])["drafts"][0]
    assert item["estimate"] == "S" and item["title"] == "Ship the feature"
    item.update(repo=str(repo), agent="fake", objective_id=obj["id"], backlog=True, acceptance=[item["acceptance"]])
    status, created = call(base_url + "/api/tasks", "POST", item)
    assert status == 201
    assert store.get(created["id"])["status"] == "backlog"


def test_objective_run_next_scopes_and_reserves_one_task(base_url, tmp_path, monkeypatch):
    from nexo import server
    started = []
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    monkeypatch.setattr(server, "_in_background", lambda tid, *args: started.append(tid))
    monkeypatch.setattr(server, "_restart_pending", False)
    monkeypatch.setattr(server, "_active", set())
    project = projects.create("Demo", [str(tmp_path)])
    obj = objectives.save({"project_id": project["id"], "title": "Ship"})
    own = task(tmp_path, "aaa11111", "ready")
    other = task(tmp_path, "aaa22222", "ready")
    store.update(own, objective_id=obj["id"], priority=10)
    store.update(other, priority=0)
    store.queue_enabled(project["id"], False)
    url = base_url + "/api/objectives/" + obj["id"] + "/run_next"
    assert call(url, "POST", {})[1] == {"started": [own]}
    assert started == [own] and store.get(own)["status"] == "queued"
    assert store.get(other)["status"] == "ready"
    assert call(url, "POST", {})[1] == {"started": []}


@pytest.mark.parametrize("linked", [False, True])
def test_reassign_transfers_objective_and_preserves_progress(base_url, repo, linked, monkeypatch):
    from nexo import server
    started = []
    monkeypatch.setattr(server, "_in_background", lambda tid, *args: started.append(tid))
    wid = work.start(repo, "codex", "Feature work")["id"]
    project = projects.all_projects()[0]
    obj = objectives.save({"project_id": project["id"], "title": "Finish work",
                           "link_work": [wid] if linked else []})
    url = base_url + "/api/objectives/" + obj["id"]

    status, replacement = call(base_url + f"/api/work/{wid}/reassign", "POST",
                               {"agent": "fake", "note": "Finish the remaining work"})
    assert status == 200
    assert replacement["objective_id"] == (obj["id"] if linked else None)
    original = work.get(wid)
    assert original["status"] == "superseded" and original["objective_id"] is None
    assert started == [replacement["id"]]
    current = call(url)[1]
    assert current["work"] == []
    assert [t["id"] for t in current["tasks"]] == ([replacement["id"]] if linked else [])
    assert current["progress"]["total"] == int(linked)
    assert current["progress"]["done"] == 0

    store.update(replacement["id"], status="merged")
    progress = call(url)[1]["progress"]
    assert progress["total"] == int(linked)
    assert progress["done"] == int(linked)
    assert progress["ratio"] == int(linked)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_composer_project_defaults_and_objective_filter():
    from nexo.proc import HIDDEN
    interface = (Path(__file__).resolve().parents[1] / "src/nexo/ui/interface.js").read_text(encoding="utf-8")
    functions = "let projectData" + interface.split("let projectData", 1)[1].split("async function editObjective", 1)[0]
    script = r'''
const assert = require('node:assert/strict');
function Option(text, value) {this.text=text;this.value=value;}
const check={value:''}, select={value:'', options:[],replaceChildren(...x){this.options=x;this.value=x[0].value;},append(x){this.options.push(x);}};
function $(id){return id==='cCheck'?check:select;}
let repo='C:/code/demo'; function repoValue(){return repo;}
''' + functions + r'''
projectData=[{id:'p',repos:['C:\\code\\demo'],check_cmd:'pytest -q'},{id:'q',repos:['C:/code/other'],check_cmd:'npm test'}];
objectiveData=[{id:'a',project_id:'p',title:'Active',status:'active'},
 {id:'b',project_id:'q',title:'Other',status:'active'},{id:'c',project_id:'p',title:'Done',status:'done'}];
prefillProject(); assert.equal(check.value,'pytest -q'); assert.deepEqual(select.options.map(o=>o.value),['','a']);
select.value='a'; prefillProject(); assert.equal(select.value,'a');
repo='C:/code/other'; prefillProject(); assert.equal(check.value,'npm test'); assert.equal(select.value,'');
check.value='custom check'; repo='C:/code/demo'; prefillProject(); assert.equal(check.value,'custom check');
check.value=''; prefillProject(); assert.equal(check.value,'pytest -q');
'''
    result = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", **HIDDEN)
    assert result.returncode == 0, result.stderr


def wait_plan(url):
    import time
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status, result = call(url)
        assert status == 200
        if result["state"] != "running":
            return result
        time.sleep(0.01)
    pytest.fail("Planning job did not finish")


def draft_item(index):
    return {"criterion_index": index, "title": f"Task {index}", "size": "S",
            "spec": "Implement feature\nCONTEXT MANIFEST\n- feature.py", "acceptance": "Works"}


def test_batch_criteria_reads_repo_once(repo, monkeypatch):
    from types import SimpleNamespace
    from nexo import planner
    calls = []
    def run(runner, role, prompt, path, log, **kwargs):
        calls.append(prompt)
        assert role == "reviewer" and "JSON array" in prompt
        assert "using exactly these" not in prompt
        return SimpleNamespace(exit_code=0, output=json.dumps([draft_item(i) for i in range(3)]))
    monkeypatch.setattr(planner.agents, "run", run)
    monkeypatch.setattr(planner.context, "prompt_block", lambda repo: "")
    obj = {"title": "Ship", "why": "Useful", "criteria": [{"text": f"Criterion {i}"} for i in range(3)]}
    result = planner.plan_criteria(obj, [0, 1, 2], repo, "fake")
    assert len(calls) == 1
    assert [d["criterion_index"] for d in result["drafts"]] == [0, 1, 2]
    assert result["messages"] == []


def test_batch_drops_malformed_and_retries_only_missing(repo, monkeypatch):
    from nexo import planner
    requests = []
    def plan(request, *args, **kwargs):
        requests.append(request)
        items = ([draft_item(0), {**draft_item(1), "size": "XL"}, {"criterion_index": True}, None]
                 if len(requests) == 1 else [draft_item(1)])
        return {"instructions": json.dumps(items)}
    monkeypatch.setattr(planner, "plan", plan)
    obj = {"title": "Ship", "why": "Useful", "criteria": [{"text": "First"}, {"text": "Second"}]}
    result = planner.plan_criteria(obj, [0, 1], repo, "fake")
    assert [d["criterion_index"] for d in result["drafts"]] == [0, 1]
    assert len(requests) == 2
    assert json.loads(requests[1].split("Selected criteria:\n")[1]) == [{"criterion_index": 1, "text": "Second"}]
    assert any("Dropped" in message for message in result["messages"])


def test_plan_job_lifecycle_and_running_job_reused(base_url, repo, monkeypatch):
    import threading
    from nexo import server
    entered, release = threading.Event(), threading.Event()
    calls = []
    monkeypatch.setattr(server, "_plan_jobs", {})
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    monkeypatch.setattr(server.roles, "load", lambda: {"advisor": {"agent": "fake", "model": "test-model"}})
    def plan(*args):
        calls.append(args)
        entered.set()
        assert release.wait(5)
        return {"drafts": [draft_item(0)], "messages": []}
    monkeypatch.setattr(server.planner, "plan_criteria", plan)
    project = projects.create("Demo", [str(repo)])
    obj = objectives.save({"project_id": project["id"], "title": "Ship", "criteria": [{"text": "Works", "met": False}]})
    url = base_url + "/api/objectives/" + obj["id"] + "/plan"
    try:
        status, first = call(url, "POST", {"criteria": [0]})
        assert status == 200 and entered.wait(2)
        state = call(url + "/" + first["job"])[1]
        assert state["state"] == "running" and state["elapsed"] >= 0 and state["drafts"] == []
        assert state["planner"] == "fake test-model"
        assert call(url, "POST", {"criteria": [0]})[1] == first
        assert len(calls) == 1
        assert call(url + "/" + first["job"], token=None)[0] == 401
        assert call(base_url + "/api/objectives/deadbeef/plan/" + first["job"])[0] == 404
    finally:
        release.set()
    final = wait_plan(url + "/" + first["job"])
    assert final["state"] == "done" and len(final["drafts"]) == 1 and not final["error"]
    server._plan_jobs[first["job"]]["finished"] -= server.PLAN_JOB_TTL + 1
    assert call(url + "/" + first["job"])[0] == 404


def test_plan_job_error_is_visible(base_url, repo, monkeypatch):
    from nexo import server
    monkeypatch.setattr(server, "_plan_jobs", {})
    monkeypatch.setattr(server, "_ensure_available", lambda names: None)
    monkeypatch.setattr(server.roles, "load", lambda: {"advisor": {"agent": "fake"}})
    def fail(*args):
        raise ValueError("Advisor unavailable")
    monkeypatch.setattr(server.planner, "plan_criteria", fail)
    project = projects.create("Demo", [str(repo)])
    obj = objectives.save({"project_id": project["id"], "title": "Ship", "criteria": [{"text": "Works", "met": False}]})
    url = base_url + "/api/objectives/" + obj["id"] + "/plan"
    result = call(url, "POST", {"criteria": [0]})[1]
    final = wait_plan(url + "/" + result["job"])
    assert final["state"] == "error" and "Advisor unavailable" in final["error"]
