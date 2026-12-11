import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from nexo import chat, config, context, coord, objectives, projects, store, work


def create_task(task_id="task", **extra):
    store.create(id=task_id, task="Feature", repo="demo", base="main", branch="feature",
                 worktree="demo/wt", agent="fake", **extra)


def test_concurrent_first_connect_migrates_once_per_database(tmp_path, monkeypatch):
    migrate = Mock(wraps=store._migrate)
    work_migrate = Mock(wraps=work._migrate)
    project_init = Mock(wraps=projects._init)
    objective_init = Mock(wraps=objectives._init)
    monkeypatch.setattr(store, "_migrate", migrate)
    monkeypatch.setattr(work, "_migrate", work_migrate)
    monkeypatch.setattr(projects, "_init", project_init)
    monkeypatch.setattr(objectives, "_init", objective_init)
    barrier = threading.Barrier(8)

    def reader(_):
        barrier.wait(timeout=10)
        with store.connect() as conn:
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(reader, range(8)))
    for spy in (migrate, work_migrate, project_init, objective_init):
        assert spy.call_count == 1
    original_path = config.db_path()
    monkeypatch.setattr(config, "db_path", lambda: tmp_path / "other.db")
    with store.connect():
        pass
    monkeypatch.setattr(config, "db_path", lambda: original_path)
    with store.connect():
        pass
    for spy in (migrate, work_migrate, project_init, objective_init):
        assert spy.call_count == 2


def test_failed_initialization_is_retried(monkeypatch):
    migrate = store._migrate
    attempts = Mock(side_effect=[RuntimeError("migration interrupted"), None])

    def flaky(conn):
        attempts()
        migrate(conn)

    monkeypatch.setattr(store, "_migrate", flaky)
    with pytest.raises(RuntimeError, match="migration interrupted"):
        with store.connect():
            pass
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert attempts.call_count == 2


def test_feature_reads_do_not_repeat_schema_setup(monkeypatch):
    with store.connect():
        pass
    connect = store.connect
    statements = []

    @contextmanager
    def read_only_connection():
        with connect() as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(store, "connect", read_only_connection)
    for _ in range(2):
        assert chat.list_threads() == []
        assert context.facts() == []
        assert coord._rows("SELECT * FROM claims") == []
        assert work._rows("SELECT * FROM work") == []
        assert objectives.all_objectives() == []
        assert projects.all_projects() == []
    assert not any(sql.lstrip().upper().startswith(("CREATE", "ALTER", "UPDATE", "INSERT", "DELETE", "BEGIN IMMEDIATE"))
                   for sql in statements)


@pytest.mark.parametrize("lifecycle", [None, "archive", "delete"])
def test_project_reads_do_not_wait_for_writer(lifecycle, monkeypatch):
    create_task(status="merged")
    project = projects.all_projects()[0]
    if lifecycle:
        projects.lifecycle(project["id"], lifecycle)
    expected = projects.all_projects()
    connect = store.connect

    @contextmanager
    def read_only_connection():
        with connect() as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn

    with connect() as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE tasks SET task='Uncommitted change'")
        monkeypatch.setattr(store, "connect", read_only_connection)
        assert projects.all_projects() == expected
        assert projects.for_repo("demo") == (None if lifecycle == "delete" else
                                             {**project, "archived": lifecycle == "archive"})


def test_reader_snapshot_does_not_block_writer():
    create_task()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store.connect() as reader:
            reader.execute("BEGIN")
            assert reader.execute("SELECT status FROM tasks").fetchone()[0] == "queued"
            # The writer must commit while the reader's transaction is still open.
            pool.submit(store.update, "task", status="working").result(timeout=5)
            assert reader.execute("SELECT status FROM tasks").fetchone()[0] == "queued"
    assert store.get("task")["status"] == "working"


def test_reader_and_contending_writers():
    create_task()
    started = threading.Event()

    def writer():
        started.set()
        store.update("task", status="working")

    with ThreadPoolExecutor(max_workers=2) as pool:
        with store.connect() as conn:
            conn.execute("UPDATE tasks SET status='checking' WHERE id='task'")
            pending = pool.submit(writer)
            assert started.wait(timeout=5)
            assert pool.submit(store.get, "task").result(timeout=5)["status"] == "queued"
        pending.result(timeout=5)
    assert store.get("task")["status"] == "working"
