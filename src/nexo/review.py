"""Review helpers for agent work: per-file diffs and short summaries.

- file_diff(): the change to one file against the branch point, including
  uncommitted edits and brand-new files. Only files the worker actually touched
  can be requested, so the endpoint cannot be used to read arbitrary files.
- summarize(): a few bullets on what the work changes, written by the advisor
  role (a fast model) and cached per state of the worktree, so asking again
  costs nothing until the worker changes something.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path

from . import agents, availability, config, gitops, roles, work

MAX_DIFF_CHARS = 120_000
SUMMARY_DIFF_CHARS = 30_000
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

SUMMARY_PROMPT = """\
Summarize this in-progress code change for the repository owner, who will decide
whether to merge it. Do not use tools; everything you need is below.

Worker: {agent}. Stated intent: {intent}
Commits:
{commits}
Files (+added/-removed lines):
{files}

Diff (may be truncated):
```diff
{diff}
```

Answer with 3 to 5 short bullets in plain English: what changed, anything risky
or unfinished, and whether it matches the stated intent. No preamble.
"""


def _merge_base(item: dict) -> str:
    return gitops.git("merge-base", item["base"], "HEAD", cwd=Path(item["worktree"])).strip()


def file_diff(work_id: str, path: str) -> dict:
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    return item_file_diff(item, path)


def changed_files(item: dict) -> list[dict]:
    """Net changes from the branch point to disk, including staged and new files."""
    wt = Path(item["worktree"])
    base = _merge_base(item)
    stats = {}
    parts = iter(gitops.git("diff", "--numstat", "-z", "--find-renames", base, cwd=wt).split("\0"))
    for part in parts:
        if not part:
            continue
        added, removed, path = part.split("\t", 2)
        if not path:
            next(parts)  # old rename path
            path = next(parts)
        stats[path] = {"added": int(added) if added.isdigit() else 0,
                       "removed": int(removed) if removed.isdigit() else 0}
    files = {}
    parts = iter(gitops.git("diff", "--name-status", "-z", "--find-renames", base, cwd=wt).split("\0"))
    for status in parts:
        if not status:
            continue
        path = next(parts)
        old_path = None
        if status.startswith("R"):
            old_path, path = path, next(parts)
        files[path] = {"file": path, "status": status[0], **stats.get(path, {"added": 0, "removed": 0})}
        if old_path:
            files[path]["old_path"] = old_path
    for path in gitops.git("ls-files", "--others", "--exclude-standard", "-z", cwd=wt).split("\0"):
        if path:
            try:
                target = wt / path
                if target.is_symlink() or not target.resolve().is_relative_to(wt.resolve()):
                    continue
                raw = target.read_bytes()
                added = len(raw.splitlines()) if b"\0" not in raw else 0
            except OSError:
                added = 0
            files[path] = {"file": path, "status": "A", "added": added, "removed": 0}
    return [files[path] for path in sorted(files)]


def item_file_diff(item: dict, path: str) -> dict:
    """Shared diff implementation for registry work and orchestrated tasks."""
    wt = Path(item["worktree"])
    if not wt.exists():
        raise ValueError("This worktree no longer exists (merged or abandoned)")
    if not (wt / path).resolve().is_relative_to(wt.resolve()):
        raise ValueError("That file is not part of this work")
    changed = next((f for f in changed_files(item) if f["file"] == path), None)
    if changed is None:
        raise ValueError("That file is not part of this work")
    base = _merge_base(item)
    paths = [changed["old_path"], path] if changed.get("old_path") else [path]
    diff = gitops.git("diff", base, "--", *paths, cwd=wt)
    if not diff.strip():
        # New, untracked file: show it as fully added.
        target = (wt / path)
        try:
            text = target.read_text(encoding="utf-8")
            if "\0" in text:
                return {"file": path, "diff": "", "binary": True}
            lines = text.splitlines()
            diff = f"new file {path}\n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + l for l in lines)
        except UnicodeDecodeError:
            return {"file": path, "diff": "", "binary": True}
        except OSError:
            diff = f"{path} was deleted"
    return {"file": path, "diff": diff[:MAX_DIFF_CHARS], "truncated": len(diff) > MAX_DIFF_CHARS, "binary": False}


def _state_key(item: dict) -> str:
    wt = Path(item["worktree"])
    head = gitops.git("rev-parse", "HEAD", cwd=wt).strip()
    dirty = gitops.git("status", "--porcelain", cwd=wt) + gitops.git("diff", cwd=wt)
    return hashlib.sha256((head + dirty).encode("utf-8", "replace")).hexdigest()[:16]


def _cache_path(item: dict, key: str) -> Path:
    folder = config.home() / "summaries"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{item['id']}-{key}.json"


def cached_summary(work_id: str) -> dict | None:
    item = work.get(work_id)
    if not item or not Path(item["worktree"]).exists():
        return None
    path = _cache_path(item, _state_key(item))
    try:
        return {**json.loads(path.read_text(encoding="utf-8")), "cached": True}
    except (FileNotFoundError, ValueError):
        return None


def summarize(work_id: str) -> dict:
    item = work.get(work_id)
    if not item:
        raise ValueError(f"No work item matching '{work_id}'")
    wt = Path(item["worktree"])
    if not wt.exists():
        raise ValueError("This worktree no longer exists (merged or abandoned)")
    hit = cached_summary(work_id)
    if hit:
        return hit
    key = _state_key(item)
    role = roles.load()["advisor"]
    agent = agents.get(role["agent"])
    act = work.activity({**item, "files": work.touched(item)})
    commits = "\n".join(f"- {c['subject']}" for c in act["commits"]) or "- (no commits yet)"
    files = "\n".join(f"- {f['file']} (+{f['added']}/-{f['removed']})" for f in act["numstat"]) or "- (no changes)"
    diff = gitops.git("diff", _merge_base(item), cwd=wt)
    prompt = SUMMARY_PROMPT.format(agent=item["agent"], intent=item["intent"], commits=commits, files=files,
                                   diff=diff[:SUMMARY_DIFF_CHARS] or "(no diff yet)")
    with tempfile.TemporaryDirectory(prefix="nexo-summary-") as tmp:
        result = agents.run(agent, "reviewer", prompt, Path(tmp), Path(tmp) / "summary.log", timeout=180,
                            opts={"model": role["model"], "effort": role["effort"]})
    availability.note_run(role["agent"], result.exit_code, result.output)
    text = ANSI.sub("", result.output).strip()
    if result.exit_code != 0 or not text:
        raise ValueError(f"Summary failed (exit {result.exit_code}): {text[-200:]}")
    data = {"summary": text, "model": f"{role['agent']}:{role['model'] or 'default'}", "key": key}
    _cache_path(item, key).write_text(json.dumps(data), encoding="utf-8")
    return {**data, "cached": False}
