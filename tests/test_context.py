from pathlib import Path

import pytest

from nexo import config, context, graph, store


@pytest.fixture
def memory(tmp_path, monkeypatch, repo):
    mem = tmp_path / "home" / ".claude" / "projects" / "x" / "memory"
    mem.mkdir(parents=True)
    (mem / "project_repo_notes.md").write_text(
        "---\nname: repo-notes\ndescription: notes about the repo project\n---\n"
        "The repo uses CRLF endings. See [[other-note]].\n", encoding="utf-8")
    (mem / "other.md").write_text("---\nname: other-note\ndescription: unrelated\n---\nNothing here.\n", encoding="utf-8")
    (mem / "MEMORY.md").write_text("- index\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(context, "MEMORY_GLOB", ".claude/projects/*/memory/*.md")
    rules = tmp_path / "home" / "AGENTS.md"
    rules.write_text("Global: never add Co-Authored-By lines.\n", encoding="utf-8")
    monkeypatch.setattr(context, "GLOBAL_FILES", [rules])
    return mem


def test_replacing_a_fact_keeps_history(repo):
    first = context.add_fact(str(repo), "decision", "Use SQLite for state")["id"]
    second = context.add_fact(str(repo), "decision", "Use Postgres for state", replaces=first)["id"]
    current = context.facts(str(repo))
    assert [f["text"] for f in current] == ["Use Postgres for state"]
    history = {f["id"]: f for f in context.facts(str(repo), include_history=True)}
    assert history[first]["valid_to"] and history[first]["superseded_by"] == second
    with pytest.raises(ValueError):
        context.add_fact(str(repo), "decision", "again", replaces=first)  # already retired


def test_global_facts_apply_to_every_project(repo):
    context.add_fact("global", "preference", "Answer in English")
    assert any(f["text"] == "Answer in English" for f in context.facts(str(repo)))


def test_pack_layers_sources_and_budget(repo, memory):
    context.add_fact(str(repo), "decision", "Keep payments idempotent", pinned=True)
    pack = context.pack(str(repo))
    layers = [i["layer"] for i in pack["items"]]
    assert layers[:2] == ["global", "brief"] and "facts" in layers and "memory" in layers
    titles = " ".join(i["title"] for i in pack["items"])
    assert "repo-notes" in titles and "other-note" not in titles      # only memory about this project
    assert "Keep payments idempotent" in pack["text"] and "CRLF" in pack["text"]
    tiny = context.pack(str(repo), budget_tokens=20)
    assert tiny["used"] <= 20 and not all(i["included"] for i in tiny["items"])


def test_outcome_is_recorded_and_pack_reaches_the_worker(repo, memory):
    context.add_fact(str(repo), "decision", "Prefer small diffs")
    task_id = graph.start("Create hello.txt", repo, "fake", None)
    sent = (config.logs_dir(task_id) / "context.md").read_text(encoding="utf-8")
    assert "Prefer small diffs" in sent
    graph.resume(task_id, "approve")
    outcomes = [f for f in context.facts(str(repo)) if f["kind"] == "outcome"]
    assert outcomes and "merged" in outcomes[0]["text"] and outcomes[0]["source"] == f"task:{task_id}"


def test_context_can_be_turned_off_per_task(repo, memory):
    context.add_fact(str(repo), "decision", "Prefer small diffs")
    task_id = graph.start("Create hello.txt", repo, "fake", None, options={"context": False})
    assert not (config.logs_dir(task_id) / "context.md").exists()


def test_graph_links_memory_projects_facts_and_tasks(repo, memory, monkeypatch):
    monkeypatch.setattr(context, "REPOS_ROOT", repo.parent)
    fact = context.add_fact(str(repo), "decision", "Use CRLF")["id"]
    task_id = graph.start("Create hello.txt", repo, "fake", "fake")
    g = context.graph()
    ids = {n["id"]: n for n in g["nodes"]}
    project = f"project:{str(repo).lower()}"
    assert project in ids and "memory:repo-notes" in ids and f"fact:{fact}" in ids
    rel = {(e["source"], e["target"], e["rel"]) for e in g["edges"]}
    assert ("memory:repo-notes", project, "about") in rel
    assert ("memory:repo-notes", "memory:other-note", "links to") in rel
    assert (f"fact:{fact}", project, "applies to") in rel
    assert (f"task:{task_id}", project, "in") in rel
    assert ("agent:fake", f"task:{task_id}", "worked on") not in rel  # unknown agents have no node
