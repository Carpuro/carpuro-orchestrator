from pathlib import Path

import pytest

from nexo import store, workspace
from test_server import base_url, call


def test_workspace_changes_endpoint_includes_committed_staged_deleted_and_untracked(base_url, repo):
    from urllib.parse import urlencode
    from nexo import gitops, work

    (repo / "deleted.txt").write_text("gone\n", encoding="utf-8")
    gitops.git("add", "-A", cwd=repo)
    gitops.git("commit", "-qm", "Base files", cwd=repo)
    item = work.start(repo, "codex", "Workspace review")
    wt = Path(item["worktree"])
    (wt / "added file.txt").write_text("one\ntwo\n", encoding="utf-8")
    (wt / "README.md").write_text("changed\n", encoding="utf-8")
    gitops.git("add", "-A", cwd=wt)
    gitops.git("commit", "-qm", "PR edits", cwd=wt)
    work.submit(item["id"], "Ready")
    (wt / "README.md").write_text("changed\nstaged\n", encoding="utf-8")
    gitops.git("add", "README.md", cwd=wt)
    (wt / "README.md").write_text("changed\nstaged\nunstaged\n", encoding="utf-8")
    (wt / "deleted.txt").unlink()
    (wt / "untracked file.txt").write_text("new\n", encoding="utf-8")
    # Advancing the base must not add unrelated files to this PR.
    (repo / "base-only.txt").write_text("unrelated\n", encoding="utf-8")
    gitops.git("add", "-A", cwd=repo)
    gitops.git("commit", "-qm", "Advance base", cwd=repo)
    url = base_url + "/api/workspace/changes?" + urlencode({"work_id": item["id"]})
    assert call(url, token=None)[0] == 401
    status, data = call(url)
    assert status == 200 and data["review"] is True
    assert data["files"] == [
        {"file": "README.md", "status": "M", "added": 3, "removed": 1},
        {"file": "added file.txt", "status": "A", "added": 2, "removed": 0},
        {"file": "deleted.txt", "status": "D", "added": 0, "removed": 1},
        {"file": "untracked file.txt", "status": "A", "added": 1, "removed": 0},
    ]
    assert "+unstaged" in call(url + "&path=README.md")[1]["diff"]
    assert "-gone" in call(url + "&path=deleted.txt")[1]["diff"]
    assert "+new" in call(url + "&path=untracked%20file.txt")[1]["diff"]
    assert call(url + "&path=../outside")[0] == 400
    assert call(url + "&path=base-only.txt")[0] == 400
    assert call(base_url + "/api/workspace/tree?" + urlencode({"work_id": item["id"]}))[0] == 200


def test_workspace_changes_empty_task_plain_repo_and_rename(base_url, repo):
    from urllib.parse import urlencode
    from nexo import gitops, graph

    task_id = graph.create("Review task", repo, "fake", None)
    task = store.get(task_id)
    wt = Path(task["worktree"])
    gitops.create_worktree(repo, wt, task["branch"], task["base"])
    url = base_url + "/api/workspace/changes?" + urlencode({"task_id": task_id})
    assert call(url)[1] == {"review": True, "files": []}
    gitops.git("mv", "README.md", "renamed file.md", cwd=wt)
    status, data = call(url)
    assert status == 200
    assert data["files"] == [{"file": "renamed file.md", "old_path": "README.md", "status": "R", "added": 0, "removed": 0}]
    assert "rename to renamed file.md" in call(url + "&path=renamed%20file.md")[1]["diff"]
    assert call(base_url + "/api/workspace/changes?" + urlencode({"repo": str(repo)}))[1] == {"review": False, "files": []}
    assert call(base_url + "/api/workspace/changes?work_id=missing")[0] == 400


def test_editor_preserves_crlf_and_detects_external_changes(repo):
    file = repo / "source.py"
    file.write_bytes(b"print('old')\r\n")
    original = workspace.read(repo, "source.py")
    saved = workspace.save(repo, "source.py", "print('new')\n", original["version"])
    assert file.read_bytes() == b"print('new')\r\n"
    file.write_bytes(b"another agent's work\r\n")
    with pytest.raises(ValueError, match="changed on disk"):
        workspace.save(repo, "source.py", "overwrite", saved["version"])
    assert file.read_bytes() == b"another agent's work\r\n"


@pytest.mark.parametrize("path", ["../outside", ".git/config", ".GIT/config", ".venv/lib.py", "README.md:stream", "C:/Windows/win.ini", "\\\\server\\share"])
def test_workspace_paths_cannot_escape_or_edit_git_internals(repo, path):
    with pytest.raises(ValueError):
        workspace.child(repo, path)


def test_tree_hides_internal_folders_and_rejects_binary(repo):
    (repo / ".venv").mkdir()
    (repo / "folder").mkdir()
    (repo / "image.bin").write_bytes(b"\0binary")
    listing = workspace.tree(repo)["entries"]
    assert listing[0]["name"] == "folder"
    assert not any(e["name"] in (".git", ".venv") for e in listing)
    with pytest.raises(ValueError, match="Binary"):
        workspace.read(repo, "image.bin")


def test_task_target_uses_worktree_and_never_silently_falls_back(repo, tmp_path):
    from nexo import graph

    task = graph.create("Task", repo, "fake", None)
    with pytest.raises(ValueError, match="no longer available"):
        workspace.target(task_id=task)
    tree = Path(store.get(task)["worktree"])
    tree.mkdir(parents=True)
    assert workspace.target(task_id=task) == tree.resolve()
    with pytest.raises(ValueError, match="Select"):
        workspace.target()


def test_workspace_api_authentication_save_and_conflict(base_url, repo):
    from urllib.parse import urlencode

    query = urlencode({"repo": str(repo), "path": "README.md"})
    assert call(base_url + "/api/workspace/file?" + query, token=None)[0] == 401
    status, data = call(base_url + "/api/workspace/file?" + query)
    assert status == 200 and data["content"].replace("\r\n", "\n") == "demo\n"
    body = {"repo": str(repo), "path": "README.md", "content": "edited\n", "version": data["version"]}
    assert call(base_url + "/api/workspace/save", "POST", body)[0] == 200
    assert call(base_url + "/api/workspace/save", "POST", body)[0] == 400
    assert (repo / "README.md").read_text() == "edited\n"
    assert call(base_url + "/api/workspace/file?" + urlencode({"repo": str(repo), "path": "../secret"}))[0] == 400


def test_vscode_launch_uses_selected_root_and_file(repo, monkeypatch):
    calls = []
    monkeypatch.setattr(workspace.shutil, "which", lambda _: "code.exe")
    monkeypatch.setattr(workspace.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    workspace.open_vscode(repo, "README.md")
    argv = calls[0][0][0]
    assert argv == ["code.exe", "--reuse-window", str(repo), str(repo / "README.md")]
    assert calls[0][1]["cwd"] == repo


def test_failed_atomic_save_keeps_original_file(repo, monkeypatch):
    original = workspace.read(repo, "README.md")

    def fail(*args):
        raise OSError("file is locked")

    monkeypatch.setattr(workspace.os, "replace", fail)
    with pytest.raises(OSError, match="locked"):
        workspace.save(repo, "README.md", "new content", original["version"])
    assert workspace.read(repo, "README.md") == original
    assert not list(repo.glob(".nexo-edit-*"))


def test_vscode_uses_native_binary_instead_of_batch_for_special_filenames(repo, tmp_path, monkeypatch):
    install = tmp_path / "VS Code"
    (install / "bin").mkdir(parents=True)
    binary = install / "Code.exe"
    binary.touch()
    file = repo / "file & name.py"
    file.write_text("print('hello')", encoding="utf-8")
    calls = []
    monkeypatch.setattr(workspace.shutil, "which", lambda _: str(install / "bin" / "code.cmd"))
    monkeypatch.setattr(workspace.subprocess, "Popen", lambda *a, **k: calls.append(a[0]))
    workspace.open_vscode(repo, file.name)
    assert calls[0][0] == str(binary)
    assert calls[0][-1] == str(file)
