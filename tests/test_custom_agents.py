import json
import sys
from pathlib import Path

import pytest

from nexo import agents, availability, connections, graph, store

FAKE = str(Path(__file__).with_name("fake_agent.py"))


@pytest.fixture(autouse=True)
def clean_registry():
    yield
    for name in [n for n in list(agents.AGENTS) if getattr(agents.AGENTS[n], "custom", False)]:
        agents.AGENTS.pop(name, None)


def test_validation():
    with pytest.raises(ValueError):
        agents.save_custom("Bad Name", {"worker": ["x"]})
    with pytest.raises(ValueError):
        agents.save_custom("claude", {"worker": ["x"]})              # built-in
    with pytest.raises(ValueError):
        agents.save_custom("tool", {"worker": []})
    with pytest.raises(ValueError):
        agents.save_custom("tool", {"worker": ["tool", "run"], "prompt_via": "arg"})  # arg mode needs {prompt}


def test_templates_arg_stdin_file_and_model():
    agents.save_custom("argy", {"worker": ["argy", "-p", "{prompt}"], "prompt_via": "arg", "model_args": ["--model", "{model}"]})
    argv, stdin = agents.get("argy").worker("do it", Path("."), {"model": "m1"})
    assert argv == ["argy", "--model", "m1", "-p", "do it"] and stdin is None

    agents.save_custom("stdy", {"worker": ["stdy", "--yolo"], "prompt_via": "stdin"})
    argv, stdin = agents.get("stdy").worker("line1\nline2", Path("."), {})
    assert argv == ["stdy", "--yolo"] and stdin == "line1\nline2"

    agents.save_custom("filey", {"worker": ["filey", "--task-file", "{prompt_file}"], "prompt_via": "arg"})
    argv, _ = agents.get("filey").worker("from a file", Path("."), {})
    assert Path(argv[2]).read_text(encoding="utf-8") == "from a file"


def test_custom_agent_runs_a_full_task(repo):
    agents.save_custom("pyagent", {"display": "Py Agent",
                                   "worker": [sys.executable, FAKE, "worker"], "reviewer": [sys.executable, FAKE, "reviewer"],
                                   "prompt_via": "stdin"})
    assert "pyagent" in agents.names() and agents.DISPLAY_NAMES["pyagent"] == "Py Agent"
    task_id = graph.start("Create hello.txt", repo, "pyagent", "pyagent")
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval" and row["verdict"] == "APPROVE"
    graph.resume(task_id, "approve")
    assert (repo / "hello.txt").exists()


def test_custom_agents_appear_in_availability_and_get_tokens_not_mcp(repo):
    agents.save_custom("tooly", {"worker": [sys.executable, "-c", "print(1)"], "prompt_via": "stdin",
                                 "login_hint": "Run tooly login"})
    availability.refresh(["tooly"])
    snap = availability.snapshot()
    assert snap["tooly"]["installed"] and snap["tooly"]["login_hint"] == "Run tooly login"
    assert connections.support()["tooly"] is False


def test_delete_custom():
    agents.save_custom("gone", {"worker": ["gone"], "prompt_via": "stdin"})
    agents.delete_custom("gone")
    assert "gone" not in agents.names()
    with pytest.raises(ValueError):
        agents.delete_custom("claude")


def test_harness_describes_templates_without_running_or_creating_prompt_files(monkeypatch):
    import tempfile

    assert "read-only" in agents.harness_info("codex")["restrictions"]
    agents.save_custom("sample", {"worker": ["sample", "{prompt_file}"], "prompt_via": "arg"})
    monkeypatch.setattr(tempfile, "mkstemp",
                        lambda *a, **k: pytest.fail("Harness inspection created a prompt file"))
    assert agents.harness_info("sample")["worker"] == ["sample", "{prompt_file}"]


def test_extended_presets_have_existing_icons_and_headless_commands():
    for name in ["aider", "continue", "auggie", "cline"]:
        spec = agents.PRESETS[name]
        assert spec["worker"] and spec["reviewer"] and spec["install"]
        assert (Path(__file__).resolve().parents[1] / "src/nexo/ui/logos" / (spec["logo"] + ".svg")).is_file()
    assert "--no-auto-commits" in agents.PRESETS["aider"]["worker"]


def test_catalog_and_presets_endpoints(repo):
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from nexo import server

    agents.save_custom("gemini", {**agents.PRESETS["gemini"]})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        def get(path):
            req = urllib.request.Request(base + path, headers={"X-Nexo-Token": server.TOKEN})
            with urllib.request.urlopen(req) as res:
                return json.loads(res.read())
        catalog = {c["name"]: c for c in get("/api/catalog")}
        assert catalog["gemini"]["display"] == "Gemini CLI" and catalog["gemini"]["logo"] == "/logos/gemini-color.svg"
        assert catalog["claude"]["builtin"] and not catalog["gemini"]["builtin"]
        presets = {p["key"]: p for p in get("/api/agent-presets")}
        assert presets["gemini"]["added"] and "installed" in presets["copilot"]
    finally:
        httpd.shutdown()
        httpd.server_close()
