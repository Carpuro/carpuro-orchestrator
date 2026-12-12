import json
import shutil
from pathlib import Path

from nexo import agents, availability, connections


def test_antigravity_is_builtin_with_logo_and_harness():
    assert "antigravity" in agents.BUILTIN
    assert "antigravity" in agents.names()
    assert agents.DISPLAY_NAMES["antigravity"] == "Antigravity"
    assert agents.LOGOS["antigravity"] == "antigravity-color"
    logo = Path(__file__).resolve().parents[1] / "src/nexo/ui/logos/antigravity-color.svg"
    assert logo.is_file() and "<svg" in logo.read_text(encoding="utf-8")
    info = agents.harness_info("antigravity")
    assert info["executable"] == "agy"
    assert "accept-edits" in info["restrictions"]
    assert connections.support()["antigravity"] is False


def test_antigravity_worker_and_reviewer_commands():
    agent = agents.get("antigravity")
    argv, stdin = agent.worker("Add /health", Path("."), {"model": "gemini-4-neon-high", "effort": "high"})
    assert argv == [
        "agy", "--mode", "accept-edits", "--model", "gemini-4-neon-high", "--effort", "high", "-p", "Add /health",
    ]
    assert stdin is None

    argv_auto, stdin_auto = agent.worker("Run tests", Path("."), {"permission": "auto"})
    assert argv_auto == ["agy", "--mode", "accept-edits", "--sandbox", "--settings", agents.AGY_ALLOW_COMMANDS,
                         "-p", "Run tests"]
    assert json.loads(agents.AGY_ALLOW_COMMANDS) == {"permissions": {"allow": ["command(*)"]}}
    assert stdin_auto is None

    argv_rev, stdin_rev = agent.reviewer("Review diff", Path("."), {"permission": "auto", "model": "gemini-4-hydrogen-medium"})
    assert argv_rev == [
        "agy", "--mode", "plan", "--sandbox", "--settings", agents.AGY_ALLOW_COMMANDS,
        "--model", "gemini-4-hydrogen-medium", "-p", "Review diff",
    ]
    assert argv_rev[1:4] == ["--mode", "plan", "--sandbox"]
    assert stdin_rev is None

    at_limit = "a" * agents.AGY_INLINE_LIMIT
    argv_limit, stdin_limit = agent.reviewer(at_limit, Path("."), {})
    assert argv_limit == [
        "agy", "--mode", "plan", "--sandbox", "--settings", agents.AGY_ALLOW_COMMANDS, "-p", at_limit,
    ]
    assert stdin_limit is None


def test_antigravity_long_prompt_uses_temp_file():
    agent = agents.get("antigravity")
    long_prompt = "Review this diff:\n" + ("x" * agents.AGY_INLINE_LIMIT)
    for builder, opts in (
        (agent.worker, {"model": "gemini-4-neon-high"}),
        (agent.reviewer, {"model": "gemini-4-hydrogen-medium"}),
    ):
        argv, stdin = builder(long_prompt, Path("."), opts)
        assert stdin is None
        assert "--add-dir" in argv
        tmpdir = Path(argv[argv.index("--add-dir") + 1])
        try:
            assert tmpdir.name.startswith("nexo-agy-")
            prompt_file = tmpdir / "prompt.md"
            assert prompt_file.read_text(encoding="utf-8") == long_prompt
            prompt_arg = argv[argv.index("-p") + 1]
            assert prompt_arg == f"Read the file {prompt_file} and follow the instructions in it exactly."
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


def test_antigravity_run_cleans_up_temp_prompt_dir(tmp_path, monkeypatch):
    long_prompt = "y" * (agents.AGY_INLINE_LIMIT + 1)
    seen = {}

    class FakePopen:
        pid = 0
        def __init__(self, argv, **kwargs):
            tmpdir = Path(argv[argv.index("--add-dir") + 1])
            seen["tmpdir"] = tmpdir
            seen["existed"] = tmpdir.is_dir()
            seen["content"] = (tmpdir / "prompt.md").read_text(encoding="utf-8")
            kwargs["stdout"].write("OK\n")

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(agents, "resolve", lambda argv: argv)
    monkeypatch.setattr(agents, "spawn", FakePopen)
    monkeypatch.setattr(agents, "finish_tree", lambda proc: None)

    result = agents.run(agents.get("antigravity"), "reviewer", long_prompt, tmp_path, tmp_path / "run.log")
    assert result.exit_code == 0
    assert result.output.strip().startswith("OK")
    assert "process 0 exited 0" in result.output
    assert seen["existed"] is True
    assert seen["content"] == long_prompt
    assert not seen["tmpdir"].exists()
    assert not str(seen["tmpdir"]).startswith(str(tmp_path))


def test_antigravity_signed_in_check(monkeypatch):
    monkeypatch.setattr(
        availability,
        "_run",
        lambda argv, timeout=20: (0, "Gemini Models\tWeekly Limit Remaining\t98%\t2026-12-14T19:46:54Z"),
    )
    signed, detail = availability._signed_in("antigravity", "agy")
    assert signed is True and detail == "agy usage"
