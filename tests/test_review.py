import subprocess
from pathlib import Path

import pytest

from nexo import review, roles, work


def _commit(wt: Path, name: str, text: str) -> None:
    (wt / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=wt, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=A", "commit", "-q", "-m", f"edit {name}"], cwd=wt, check=True)


def test_file_diff_covers_committed_uncommitted_and_new_files(repo):
    item = work.start(repo, "claude", "Diffs")
    wt = Path(item["worktree"])
    _commit(wt, "README.md", "demo\ncommitted line\n")
    (wt / "README.md").write_text("demo\ncommitted line\nuncommitted line\n", encoding="utf-8")
    (wt / "new.py").write_text("print('hi')\n", encoding="utf-8")
    readme = review.file_diff(item["id"], "README.md")["diff"]
    assert "+committed line" in readme and "+uncommitted line" in readme      # both, against the branch point
    new = review.file_diff(item["id"], "new.py")
    assert "+print('hi')" in new["diff"] and not new["binary"]


def test_file_diff_refuses_files_outside_the_work(repo):
    item = work.start(repo, "codex", "Scope")
    with pytest.raises(ValueError, match="not part of this work"):
        review.file_diff(item["id"], "README.md")          # exists in the repo but not changed
    with pytest.raises(ValueError):
        review.file_diff(item["id"], "../../secrets.txt")


def test_summary_uses_advisor_role_and_is_cached_until_work_changes(repo):
    roles.save("advisor", "fake")
    item = work.start(repo, "claude", "Summarize me")
    wt = Path(item["worktree"])
    _commit(wt, "a.py", "x = 1\n")
    assert review.cached_summary(item["id"]) is None
    first = review.summarize(item["id"])
    assert "Looks fine." in first["summary"] and first["cached"] is False and first["model"] == "fake:default"
    assert review.summarize(item["id"])["cached"] is True
    (wt / "a.py").write_text("x = 2\n", encoding="utf-8")    # the work changed: new summary needed
    assert review.cached_summary(item["id"]) is None
