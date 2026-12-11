"""Local, deterministic activity extraction; never invokes an agent.

Cursors are byte offsets in the selected current-round log. Clients send the
returned source as well as after to detect a new round or fallback log. For
plain output without timestamps, t is the log's modification time.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import config, connections, gitops

PAGE_BYTES = 64 * 1024
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
TEST = re.compile(r"\b(pytest|unittest|vitest|jest|ctest)\b|\b(npm|pnpm|yarn|cargo|go|dotnet)\s+(run\s+)?test\b", re.I)
READ = re.compile(r"\b(Read|read_file|read_file_content|view_file|view_file_outline|Get-Content|cat|rg|head|tail)\b", re.I)
EDIT = re.compile(r"\b(Edit|Write|MultiEdit|apply_patch|file update|write_to_file|replace_file_content|multi_replace_file_content)\b", re.I)
COMMAND = re.compile(r"\b(Bash|exec|run_command|execute_command|command)\b", re.I)
ERROR = re.compile(r"^(?:\[nexo\]\s*)?(?:error\b|fatal\b|traceback\b)|\b(?:permission denied|timed out|FAILED)\b", re.I)


def parse_line(line: str, t: str) -> list[dict]:
    """Recognize Codex text, Claude stream-json/tool lines and agy tool lines."""
    line = ANSI.sub("", line).strip()
    if not line:
        return []
    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        obj = None
    if isinstance(obj, dict):
        t = obj.get("timestamp") or t
        # Claude's assistant content and stream_event content_block_start.
        payload = obj.get("message", obj.get("event", obj))
        blocks = payload.get("content", [payload.get("content_block", payload)]) if isinstance(payload, dict) else []
        if isinstance(blocks, list):
            events = []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    text = block.get("name", "tool") + " " + json.dumps(block.get("input", {}), ensure_ascii=False)
                    events.extend(parse_line(text, t))
                elif block.get("text"):
                    events.append({"t": t, "kind": "message", "text": block["text"]})
            if events:
                return events
    # Only tool-shaped prefixes are treated as tools; prose stays a message.
    tool = re.sub(r"^(?:[●⏺▶>]+\s*|\[(?:agy|tool)\]\s*)", "", line, flags=re.I)
    prefix = tool.split(" ", 1)[0].split("(", 1)[0].rstrip(":")
    if ERROR.search(line):
        kind = "error"
    elif EDIT.fullmatch(prefix) or tool.lower().startswith("file update"):
        kind = "edit"
    elif TEST.search(tool) and (COMMAND.fullmatch(prefix) or re.match(r"^(?:python\S*\s+-m\s+)?(?:pytest|npm|pnpm|yarn|cargo|go|dotnet|vitest|jest)\b", tool)):
        kind = "test"
    elif READ.fullmatch(prefix):
        kind = "read"
    elif COMMAND.fullmatch(prefix) or re.match(r'''^(?:["']?\S*[\\/])?(?:powershell(?:\.exe)?|pwsh(?:\.exe)?|bash|sh|git)\b''', tool, re.I):
        kind = "test" if TEST.search(tool) else "read" if READ.search(tool) else "command"
    else:
        kind = "message"
    return [{"t": t, "kind": kind, "text": line}]


def page(row: dict, after: int = 0, source: str | None = None, *, running: bool = False) -> dict:
    round_ = row["rounds"] or 0
    folder = config.home() / "logs" / row["id"]
    paths = list(folder.glob(f"worker-{round_}.log")) + list(folder.glob(f"worker-{round_}-*.log"))
    result = {"round": round_, "source": None, "offset": 0, "reset": bool(after or source),
              "events": [], "files": [], "has_more": False, "running": running}
    values = connections.known_values()
    try:
        path = max(paths, key=lambda p: p.stat().st_mtime_ns) if paths else None
        if path:
            with path.open("rb") as log:
                stat = os.fstat(log.fileno())
                identity = f"{path.name}:{stat.st_ino}"
                reset = (source is not None and source != identity) or after > stat.st_size
                start = 0 if reset else after
                log.seek(start)
                t = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
                events = []
                while log.tell() - start < PAGE_BYTES:
                    position = log.tell()
                    raw = log.readline()
                    if not raw:
                        break
                    if not raw.endswith(b"\n") and running:
                        log.seek(position)  # retry incomplete lines, including UTF-8, next poll
                        break
                    line = connections.redact(raw.decode("utf-8", errors="replace"), values)
                    events.extend(parse_line(line, t))
                result.update(source=identity, offset=log.tell(), reset=reset, events=events,
                              has_more=start < log.tell() < stat.st_size)
    except OSError:
        pass  # log not created yet, or cleaned up while polling
    wt = Path(row["worktree"])
    if wt.is_dir():
        try:
            # -z preserves Unicode, spaces and newlines; rename records have two paths.
            records = iter(gitops.git("status", "--porcelain", "-z", "--untracked-files=all", cwd=wt).split("\0"))
            for record in records:
                if len(record) < 4:
                    continue
                status, name = record[:2], record[3:]
                if "R" in status or "C" in status:
                    next(records, None)
                result["files"].append({"status": status, "path": connections.redact(name, values)})
        except (OSError, gitops.GitError):
            pass
    return result
