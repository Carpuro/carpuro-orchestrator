import pytest

from nexo import availability


@pytest.mark.parametrize("text", [
    "error: failed to run prompt: The provided authorization grant is invalid",
    "error: failed to run prompt: provider managed:kimi-code has no credential configured",
    "Not logged in. Please run /login",
    "401 Unauthorized",
])
def test_auth_errors_are_recognized(text):
    assert availability.AUTH_ERROR.search(text)


def test_normal_output_is_not_an_auth_error():
    assert not availability.AUTH_ERROR.search("Created greet.py with greet(name).\nVERDICT: APPROVE")


@pytest.mark.parametrize("entry, expected", [
    ({}, "missing"),
    ({"installed": True}, "unverified"),
    ({"installed": True, "signed_in": True}, "signed_in"),
    ({"installed": True, "signed_in": True, "verified": True}, "ready"),
    ({"installed": True, "signed_in": False, "verified": True}, "signed_out"),
])
def test_state(entry, expected):
    assert availability.state(entry) == expected


def test_failed_run_with_auth_error_marks_agent_signed_out():
    availability._update("kimi", installed=True, signed_in=True, verified=True)
    assert availability.snapshot()["kimi"]["state"] == "ready"
    availability.note_run("kimi", 1, "kimi version 2.3.3\nerror: provider has no credential configured")
    snap = availability.snapshot()["kimi"]
    assert snap["state"] == "signed_out"
    assert "no credential" in snap["auth_detail"]


def test_refresh_keeps_failed_live_test_for_agents_without_status(monkeypatch):
    availability.note_run("kimi", 1, "error: provider has no credential configured")
    monkeypatch.setattr(availability.agents.shutil, "which", lambda exe: "C:/fake/" + exe)
    monkeypatch.setattr(availability, "_run", lambda *a, **k: (0, "2.3.3"))
    availability.refresh(["kimi"])
    assert availability.snapshot()["kimi"]["state"] == "signed_out"


def test_successful_run_does_not_change_state():
    availability._update("codex", installed=True, signed_in=True)
    availability.note_run("codex", 0, "401 mentioned in a file name, but exit was 0")
    assert availability.snapshot()["codex"]["state"] == "signed_in"
