import json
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
    assert argv_rev == ["agy", "--mode", "plan", "--model", "gemini-4-hydrogen-medium", "-p", "Review diff"]
    assert stdin_rev is None


def test_antigravity_signed_in_check(monkeypatch):
    monkeypatch.setattr(
        availability,
        "_run",
        lambda argv, timeout=20: (0, "Gemini Models\tWeekly Limit Remaining\t98%\t2026-12-14T19:46:54Z"),
    )
    signed, detail = availability._signed_in("antigravity", "agy")
    assert signed is True and detail == "agy usage"
