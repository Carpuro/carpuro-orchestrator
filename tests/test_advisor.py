import json
import subprocess

import pytest

from nexo import advisor, availability, repofacts


@pytest.fixture(autouse=True)
def agents_ready():
    for name in ("claude", "codex"):
        availability._update(name, installed=True, signed_in=True, verified=True)
    availability._update("kimi", installed=True, signed_in=False)
    repofacts._cache.clear()


def items(result):
    return {i["field"]: i for i in result["items"]}


@pytest.mark.parametrize("text, kind", [
    ("arreglar el bug donde el login falla con correos en mayusculas", "bug"),
    ("Fix the crash when the cart is empty", "bug"),
    ("cuando el pago por SPEI llega dos veces, la app lo registra duplicado", "bug"),
    ("Orders are charged twice when the user double-clicks", "bug"),
    ("Write a README guide for setup and deployment", "docs"),
    ("Add pytest tests for the parser, improve coverage", "tests"),
    ("Refactor and clean up the payments module", "refactor"),
    ("Investiga por qué el build tarda tanto", "investigate"),
    ("Add a dark mode toggle to the settings page", "feature"),
])
def test_classify_english_and_spanish(text, kind):
    assert advisor.classify(text)[0] == kind


def test_complexity_scales():
    assert advisor.classify("Fix typo in header")[1] == "low"
    assert advisor.classify("Migrate the entire auth architecture to Supabase across multiple services")[1] == "high"


def test_python_repo_bug_gets_pytest_check_and_cross_review(repo):
    (repo / "tests").mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    result = advisor.local("Fix the bug where totals are negative", str(repo))
    got = items(result)
    assert result["task_type"] == "bug"
    assert "pytest" in got["check_cmd"]["value"]
    assert got["permission"]["value"] == "auto"
    worker = got["workers"]["value"][0]["agent"]
    assert got["reviewer"]["value"]["agent"] != worker  # cross-review
    assert all(w["agent"] != "kimi" for w in got["workers"]["value"])  # signed out


def test_node_repo_uses_its_test_script(repo):
    (repo / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run", "build": "astro build"}}), encoding="utf-8")
    got = items(advisor.local("Add a pricing section with three plans", str(repo)))
    assert got["check_cmd"]["value"] == "npm test"


def test_docs_task_needs_no_check(repo):
    got = items(advisor.local("Write documentation for the deploy process", str(repo)))
    assert got["check_cmd"]["value"] == "" and got["permission"]["value"] == "edit"


def test_warnings_for_secrets_push_dirty_and_signed_out_choice(repo):
    (repo / "README.md").write_text("changed\n", encoding="utf-8")  # tracked file modified -> dirty
    result = advisor.local("Add the API key from .env and deploy to production", str(repo),
                           current={"workers": [{"agent": "kimi"}], "permission": "auto"})
    text = " ".join(result["warnings"])
    assert "secrets" in text and "never pushes" in text and "uncommitted" in text
    assert "kimi is signed_out" in text and "Kimi has no permission modes" in text


def test_vague_task_suggests_planner_specific_does_not(repo):
    assert items(advisor.local("make login better", str(repo)))["use_planner"]["value"] is True
    specific = ("Add a /health endpoint that returns 200 with {'status': 'ok'} when the database responds. "
                "It should time out after 2 seconds and the test must cover the failure case as well, "
                "returning 503 when the database is down so the load balancer can react.")
    assert items(advisor.local(specific, str(repo)))["use_planner"]["value"] is False


def test_ai_output_is_validated_field_by_field(repo, monkeypatch):
    from dataclasses import replace

    from nexo import agents
    monkeypatch.setitem(agents.AGENTS, "codex", replace(agents.AGENTS["codex"], models=lambda: ["gpt-6.1-sol"]))
    draft = advisor.local("Fix the bug in totals", str(repo))
    snap = availability.snapshot()
    raw = {
        "task_type": "nonsense", "complexity": "medium", "title": "Fix negative totals",
        "workers": [{"agent": "kimi", "model": "", "effort": ""},            # signed out -> dropped
                    {"agent": "codex", "model": "made-up-model", "effort": "ultra"}],  # bad model/effort -> defaults
        "reviewer": {"agent": "claude", "model": "opus", "effort": "high"},
        "check_cmd": "rm -rf /\nshutdown",                                   # multi-line -> rejected
        "permission": "root", "max_rounds": 99, "timeout_min": 20, "auto_merge": "yes",
        "reasons": {"reviewer": "Opus reviews carefully"}, "warnings": ["w1"], "questions": ["q1", 5],
    }
    out = advisor._validate(raw, draft, snap)
    got = items(out)
    assert out["task_type"] == draft["task_type"] and out["complexity"] == "medium"
    assert got["title"]["value"] == "Fix negative totals" and got["title"]["ai"]
    assert got["workers"]["value"] == [{"agent": "codex", "model": "", "effort": ""}]
    assert got["reviewer"]["value"] == {"agent": "claude", "model": "opus", "effort": "high"}
    assert got["reviewer"]["reason"] == "Opus reviews carefully"
    assert got["check_cmd"] == items(draft)["check_cmd"]            # kept the local value
    assert got["permission"] == items(draft)["permission"]
    assert got["max_rounds"] == items(draft)["max_rounds"]
    assert got["timeout_min"]["value"] == 20
    assert got["auto_merge"] == items(draft)["auto_merge"]          # "yes" is not a bool
    assert out["questions"] == ["q1"] and "w1" in out["warnings"]


def test_first_json_skips_prose_and_fences():
    text = 'Sure! ```json\n{"a": {"b": 1}, "c": "x}"}\n``` done'
    assert advisor._first_json(text) == {"a": {"b": 1}, "c": "x}"}


def test_advise_endpoint_local(repo):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from nexo import server

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/api/advise", method="POST",
            data=json.dumps({"task": "Fix the crash on empty cart", "repo": str(repo)}).encode(),
            headers={"X-Nexo-Token": server.TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as res:
            body = json.loads(res.read())
        assert body["source"] == "local" and body["task_type"] == "bug"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_owner_reviewer_role_is_kept_even_if_same_agent_as_worker(repo):
    from nexo import roles

    roles.save("worker", "codex", "", "medium")
    roles.save("reviewer", "codex", "", "high")
    got = items(advisor.local("Fix the crash on empty cart", str(repo)))
    assert got["workers"]["value"][0]["agent"] == "codex"
    assert got["reviewer"]["value"] == {"agent": "codex", "model": "", "effort": "high"}
    assert "same agent as the worker" in got["reviewer"]["reason"]
