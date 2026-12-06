import subprocess
import sys
from pathlib import Path

import pytest

from nexo import agents

FAKE = str(Path(__file__).with_name("fake_agent.py"))


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXO_HOME", str(tmp_path / "nexo-home"))
    monkeypatch.delenv("ORCH_HOME", raising=False)
    # Belt and braces: no test may touch the real home folder (state, memory, vault index).
    fake_home = tmp_path / "home"
    fake_home.mkdir(exist_ok=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    fake = agents.Agent(
        "fake",
        sys.executable,
        worker=lambda p, cwd, opts=None: ([sys.executable, FAKE, "worker"], p),
        reviewer=lambda p, cwd, opts=None: ([sys.executable, FAKE, "reviewer"], p),
    )
    monkeypatch.setitem(agents.AGENTS, "fake", fake)
    # Never read the real machine's rules, memory or repos from tests.
    from nexo import context
    monkeypatch.setattr(context, "GLOBAL_FILES", [])
    monkeypatch.setattr(context, "STATUS_FILE", tmp_path / "no-status.md")
    monkeypatch.setattr(context, "MEMORY_GLOB", "no-such-dir/*.md")
    monkeypatch.setattr(context, "REPOS_ROOT", tmp_path / "no-repos")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return path


