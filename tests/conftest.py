import subprocess
import sys
from pathlib import Path

import pytest

from orch import agents

FAKE = str(Path(__file__).with_name("fake_agent.py"))


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCH_HOME", str(tmp_path / "orch-home"))
    fake = agents.Agent(
        "fake",
        sys.executable,
        worker=lambda p, cwd, opts=None: ([sys.executable, FAKE, "worker"], p),
        reviewer=lambda p, cwd, opts=None: ([sys.executable, FAKE, "reviewer"], p),
    )
    monkeypatch.setitem(agents.AGENTS, "fake", fake)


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


