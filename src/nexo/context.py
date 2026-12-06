"""Context management: a knowledge graph of projects, memory, facts, tasks and agents,
and per-project *context packs* injected into agent prompts.

Follows current context-engineering practice:
- Layered memory: global rules -> project brief -> decisions/facts -> related
  memory -> recent outcomes (the CLAUDE.md / AGENTS.md hierarchy, extended).
- Context is a budget: each pack is trimmed to a token budget, lowest-priority
  layers first, and every item shows its source and size.
- Temporal facts: decisions are never overwritten; replacing one closes its
  validity window and links old -> new (as in Zep/Graphiti).
- Structured note-taking: every finished task writes an outcome fact.
- Tool-independent: existing files (Claude memory, AGENT_STATUS.md, repo
  AGENTS.md/CLAUDE.md) are read in place, never copied, and the same pack is
  given to Claude, Codex and Kimi.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from . import agents, gitops, store

GLOBAL_FILES = [Path.home() / ".claude" / "CLAUDE.md", Path.home() / "AGENTS.md"]
STATUS_FILE = Path.home() / "AGENT_STATUS.md"
MEMORY_GLOB = ".claude/projects/*/memory/*.md"
REPO_BRIEF_FILES = ("AGENTS.md", "CLAUDE.md", "README.md")
REPOS_ROOT = Path.home() / "GitHub"

DEFAULT_BUDGET_TOKENS = 1800
KINDS = ("decision", "fact", "preference", "outcome", "note")
LAYER_ORDER = ["global", "brief", "facts", "memory", "outcomes"]  # priority: first kept longest

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id            TEXT PRIMARY KEY,
    project       TEXT NOT NULL,          -- repo path, or 'global'
    kind          TEXT NOT NULL,
    text          TEXT NOT NULL,
    source        TEXT NOT NULL,          -- 'user', 'task:<id>'
    pinned        INTEGER NOT NULL DEFAULT 0,
    valid_from    TEXT NOT NULL,
    valid_to      TEXT,                   -- NULL = still true
    superseded_by TEXT
);
"""


def tokens(text: str) -> int:
    """Rough token estimate (about 4 characters per token)."""
    return max(1, len(text) // 4)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm(path: str | Path) -> str:
    return str(Path(path)).rstrip("\\/").lower()


# ---------------------------------------------------------------- facts store

def _conn():
    ctx = store.connect()
    conn = ctx.__enter__()
    conn.executescript(SCHEMA)
    return ctx, conn


def add_fact(project: str, kind: str, text: str, source: str = "user", pinned: bool = False,
             replaces: str | None = None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"Unknown kind '{kind}'")
    text = text.strip()
    if not text:
        raise ValueError("Fact text is empty")
    project = "global" if project == "global" else str(Path(project))
    fact_id = store.new_id()
    now = _now()
    ctx, conn = _conn()
    try:
        if replaces:
            old = conn.execute("SELECT * FROM facts WHERE id = ?", (replaces,)).fetchone()
            if old is None or old["valid_to"]:
                raise ValueError("The fact to replace does not exist or is already retired")
            conn.execute("UPDATE facts SET valid_to = ?, superseded_by = ? WHERE id = ?", (now, fact_id, replaces))
            pinned = pinned or bool(old["pinned"])
        conn.execute(
            "INSERT INTO facts (id, project, kind, text, source, pinned, valid_from) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (fact_id, project, kind, text, source, int(pinned), now),
        )
    finally:
        ctx.__exit__(None, None, None)
    return {"id": fact_id}


def update_fact(fact_id: str, *, pinned: bool | None = None, retire: bool = False) -> None:
    ctx, conn = _conn()
    try:
        if pinned is not None:
            conn.execute("UPDATE facts SET pinned = ? WHERE id = ?", (int(pinned), fact_id))
        if retire:
            conn.execute("UPDATE facts SET valid_to = ? WHERE id = ? AND valid_to IS NULL", (_now(), fact_id))
    finally:
        ctx.__exit__(None, None, None)


def facts(project: str | None = None, include_history: bool = False) -> list[dict]:
    ctx, conn = _conn()
    try:
        sql = "SELECT * FROM facts"
        where, args = [], []
        if project:
            where.append("(project = ? OR project = 'global')" if project != "global" else "project = 'global'")
            if project != "global":
                args.append(str(Path(project)))
        if not include_history:
            where.append("valid_to IS NULL")
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = conn.execute(sql + " ORDER BY pinned DESC, valid_from DESC", args).fetchall()
    finally:
        ctx.__exit__(None, None, None)
    return [dict(r) for r in rows]


def record_outcome(row) -> None:
    """Structured note-taking: a finished task leaves a short outcome fact."""
    if not row or (row["group_id"] or "").startswith("bench-"):
        return
    title = (row["title"] or row["task"].strip().splitlines()[0])[:90]
    bits = [f"{row['status']}", f"worker {row['agent']}"]
    if row["verdict"]:
        bits.append(f"review {row['verdict'].lower()}")
    if row["check_status"]:
        bits.append(f"checks {row['check_status']}")
    if row["rounds"]:
        bits.append(f"{row['rounds']} round(s)")
    add_fact(row["repo"], "outcome", f"Task “{title}”: {', '.join(bits)}.", source=f"task:{row['id']}")


# ---------------------------------------------------------------- sources

def _read(path: Path, limit: int = 20000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _frontmatter(text: str) -> tuple[dict, str]:
    meta = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                if ":" in line and not line.startswith(" "):
                    k, _, v = line.partition(":")
                    meta[k.strip()] = v.strip().strip('"')
            text = text[end + 4:]
    return meta, text.strip()


def memory_files() -> list[dict]:
    out = []
    for path in sorted(Path.home().glob(MEMORY_GLOB)):
        if path.name.upper() == "MEMORY.MD":
            continue
        meta, body = _frontmatter(_read(path))
        out.append({
            "path": str(path), "name": meta.get("name") or path.stem,
            "description": meta.get("description", ""), "body": body,
            "links": re.findall(r"\[\[([^\]]+)\]\]", body),
        })
    return out


def projects() -> list[dict]:
    """Repos under ~/GitHub plus any repo a task ran in."""
    paths = {_norm(p): p for p in gitops.discover_repos(REPOS_ROOT)}
    for repo in store.recent_repos(200):
        paths.setdefault(_norm(repo), repo)
    return [{"path": p, "name": Path(p).name} for p in sorted(paths.values(), key=str.lower)]


def _aliases(name: str) -> list[str]:
    base = name.lower()
    alts = {base, base.replace("-", " "), base.replace("_", " "), base.replace("-", "_")}
    return [a for a in alts if len(a) >= 4]


def _mentions(text: str, name: str) -> bool:
    low = text.lower()
    return any(re.search(rf"(?<![\w.-]){re.escape(a)}(?![\w-])", low) for a in _aliases(name))


def project_brief(repo: str) -> tuple[str, str]:
    """First matching AGENTS.md / CLAUDE.md / README.md at the repo root."""
    for name in REPO_BRIEF_FILES:
        path = Path(repo) / name
        if path.exists():
            return str(path), _read(path, 6000)
    return "", ""


# ---------------------------------------------------------------- context pack

def _section(title: str, body: str) -> str:
    return f"## {title}\n{body.strip()}\n"


def pack(repo: str, budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> dict:
    """Build the context pack for a project: layered items, trimmed to the budget."""
    repo = str(gitops.repo_root(Path(repo)))
    name = Path(repo).name
    items: list[dict] = []

    for path in GLOBAL_FILES:
        text = _read(path, 3000)
        if text:
            items.append({"layer": "global", "title": f"Global rules ({path.name})", "source": str(path),
                          "text": _compact(text, 1200)})

    brief_path, brief = project_brief(repo)
    if brief:
        items.append({"layer": "brief", "title": f"Project brief ({Path(brief_path).name})", "source": brief_path,
                      "text": _compact(brief, 2400)})

    current = [f for f in facts(repo) if f["kind"] != "outcome"]
    if current:
        lines = [f"- [{f['kind']}{' · pinned' if f['pinned'] else ''}] {f['text']}" for f in current]
        items.append({"layer": "facts", "title": f"Decisions and facts ({len(current)})", "source": "nexo facts",
                      "text": "\n".join(lines)})

    for mem in memory_files():
        if _mentions(mem["name"] + " " + mem["description"] + " " + mem["body"][:4000], name):
            items.append({"layer": "memory", "title": f"Memory: {mem['name']}", "source": mem["path"],
                          "text": _compact((mem["description"] + "\n" + mem["body"]).strip(), 1500)})

    outcomes = [f for f in facts(repo) if f["kind"] == "outcome"][:5]
    if outcomes:
        items.append({"layer": "outcomes", "title": f"Recent task outcomes ({len(outcomes)})", "source": "nexo tasks",
                      "text": "\n".join(f"- {f['text']}" for f in outcomes)})

    for it in items:
        it["tokens"] = tokens(it["text"])
    # Keep by layer priority, then in order; drop what no longer fits.
    used, included = 0, []
    for layer in LAYER_ORDER:
        for it in [i for i in items if i["layer"] == layer]:
            it["included"] = used + it["tokens"] <= budget_tokens
            if it["included"]:
                used += it["tokens"]
                included.append(it)
    text = "\n".join(_section(i["title"], i["text"]) for i in included)
    return {"repo": repo, "name": name, "budget": budget_tokens, "used": used, "items": items, "text": text}


def _compact(text: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n…"


def prompt_block(repo: str, budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> str:
    """The text added to worker and planner prompts (empty if there is nothing)."""
    try:
        p = pack(repo, budget_tokens)
    except Exception:
        return ""
    if not p["text"].strip():
        return ""
    return ("Project context from Nexo (background; the task below takes priority, "
            "and verify anything you rely on in the code):\n\n" + p["text"])


# ---------------------------------------------------------------- graph

def graph(task_limit: int = 60) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def node(nid, node_type, label, **data):
        nodes.setdefault(nid, {"id": nid, "type": node_type, "label": label, **data})

    def edge(a, b, rel):
        if a in nodes and b in nodes:
            edges.append({"source": a, "target": b, "rel": rel})

    node("layer:global", "layer", "Global rules")
    for path in GLOBAL_FILES:
        if path.exists():
            node(f"file:{path}", "rule", path.name, path=str(path))
            edge("layer:global", f"file:{path}", "contains")
    if STATUS_FILE.exists():
        node("file:status", "rule", "AGENT_STATUS.md", path=str(STATUS_FILE))
        edge("layer:global", "file:status", "contains")

    for name in agents.names():
        display = agents.DISPLAY_NAMES.get(name, name)
        node(f"agent:{name}", "agent", display)
        edge(f"agent:{name}", "file:status", "reports to")

    projs = projects()
    for p in projs:
        pid = f"project:{_norm(p['path'])}"
        brief_path, _ = project_brief(p["path"])
        node(pid, "project", p["name"], path=p["path"], brief=brief_path)

    mems = memory_files()
    by_name = {m["name"]: m for m in mems}
    for m in mems:
        node(f"memory:{m['name']}", "memory", m["name"], path=m["path"], description=m["description"])
    for m in mems:
        for link in m["links"]:
            if link in by_name:
                edge(f"memory:{m['name']}", f"memory:{link}", "links to")
        text = m["name"] + " " + m["description"] + " " + m["body"][:4000]
        for p in projs:
            if _mentions(text, p["name"]):
                edge(f"memory:{m['name']}", f"project:{_norm(p['path'])}", "about")

    for f in facts(include_history=True):
        if f["kind"] == "outcome":
            continue  # outcomes are summarized on their task nodes
        fid = f"fact:{f['id']}"
        node(fid, "fact", _short(f["text"]), kind=f["kind"], text=f["text"], pinned=bool(f["pinned"]),
             current=f["valid_to"] is None, valid_from=f["valid_from"], valid_to=f["valid_to"])
        target = "layer:global" if f["project"] == "global" else f"project:{_norm(f['project'])}"
        edge(fid, target, "applies to")
        if f["superseded_by"]:
            edges.append({"source": fid, "target": f"fact:{f['superseded_by']}", "rel": "replaced by"})

    for t in store.all_tasks(task_limit):
        if (t["group_id"] or "").startswith("bench-"):
            continue
        tid = f"task:{t['id']}"
        node(tid, "task", t["title"] or _short(t["task"]), status=t["status"], task_id=t["id"])
        edge(tid, f"project:{_norm(t['repo'])}", "in")
        edge(f"agent:{t['agent']}", tid, "worked on")
        if t["reviewer"]:
            edge(f"agent:{t['reviewer']}", tid, "reviewed")

    # Hide repos nothing points to, so the graph shows the projects that have context.
    linked = {e["target"] for e in edges} | {e["source"] for e in edges}
    for nid in [n for n, v in nodes.items() if v["type"] == "project" and n not in linked and not v.get("brief")]:
        nodes.pop(nid)
    edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]
    return {"nodes": list(nodes.values()), "edges": edges}


def _short(text: str, n: int = 48) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line if len(line) <= n else line[: n - 1] + "…"
