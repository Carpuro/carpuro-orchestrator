"""Tests for structured review severities, owner scope, delta reviews, and follow-ups."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from nexo import graph, projects, server, store, trail


def test_parse_review_verdicts_and_findings():
    text = (
        "- [P0] Potential data loss on crash\n"
        "- [P1] [NOT FIXED] Broken submit handler\n"
        "- [P1] [FIXED] Missing null check\n"
        "P2: Handle empty array edge case\n"
        "**P3** — Minor copy polish\n"
        "VERDICT: APPROVE_WITH_FOLLOWUPS\n"
    )
    verdict, findings = graph.parse_review(text)
    assert verdict == "APPROVE_WITH_FOLLOWUPS"
    assert findings == [
        {"severity": "P0", "text": "Potential data loss on crash", "status": "open"},
        {"severity": "P1", "text": "Broken submit handler", "status": "not_fixed"},
        {"severity": "P1", "text": "Missing null check", "status": "fixed"},
        {"severity": "P2", "text": "Handle empty array edge case", "status": "open"},
        {"severity": "P3", "text": "Minor copy polish", "status": "open"},
    ]


def test_p2_p3_only_skips_autofix_and_records_followups(repo):
    task_id = graph.start("Create hello.txt FINDINGS_P2_P3_ONLY", repo, "fake", "fake")
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval"
    assert row["rounds"] == 1
    assert row["verdict"] == "APPROVE_WITH_FOLLOWUPS"

    items = store.followups(task_id)
    assert [(i["severity"], i["text"], i["status"]) for i in items] == [
        ("P2", "Handle empty input edge case", "open"),
        ("P3", "Polish button spacing", "open"),
    ]


def test_project_setting_controls_which_severities_trigger_autofix(repo):
    # Default project setting is P0+P1: a P2-only review must NOT trigger an automatic fix round.
    proj = projects.create("Demo", [str(repo)])
    assert proj["review_auto_fix"] == ["P0", "P1"]

    t1 = graph.start("Create hello.txt FINDINGS_P2_CHANGES", repo, "fake", "fake")
    row1 = store.get(t1)
    assert row1["rounds"] == 1
    assert row1["verdict"] == "APPROVE_WITH_FOLLOWUPS"
    assert len(store.followups(t1)) == 1

    # Opt in to P2 auto-fix for this project: now P2 triggers round 2.
    updated = projects.update(proj["id"], {"review_auto_fix": ["P0", "P1", "P2"]})
    assert updated["review_auto_fix"] == ["P0", "P1", "P2"]

    t2 = graph.start("Create hello.txt FINDINGS_P2_CHANGES", repo, "fake", "fake")
    row2 = store.get(t2)
    assert row2["rounds"] == 2
    assert row2["verdict"] == "APPROVE"


def test_round2_gets_previous_findings_and_delta_only(repo, tmp_path, monkeypatch):
    prompt_dir = tmp_path / "prompts"
    monkeypatch.setenv("NEXO_FAKE_PROMPT_DIR", str(prompt_dir))

    task_id = graph.start("Create files MULTI_ROUND_FILES FINDINGS_P1_THEN_FIX", repo, "fake", "fake")
    row = store.get(task_id)
    assert row["status"] == "awaiting_approval"
    assert row["rounds"] == 2

    review_prompts = sorted(prompt_dir.glob("reviewer-*.txt"))
    assert len(review_prompts) == 2

    round1_prompt = review_prompts[0].read_text(encoding="utf-8")
    round2_prompt = review_prompts[1].read_text(encoding="utf-8")

    # Round 1 sees the full diff (both round1.txt and hello.txt).
    assert "round1.txt" in round1_prompt
    assert "hello.txt" in round1_prompt

    # Round 2 sees previous findings + ONLY the delta since round 1 (hello.txt, NOT round1.txt).
    assert "Previous findings to verify:" in round2_prompt
    assert "[P1] Missing error check in hello.txt" in round2_prompt
    assert "Changes since the last review round (delta only):" in round2_prompt
    assert "FIXED or NOT FIXED" in round2_prompt
    assert "Only report NEW findings if they are P0" in round2_prompt
    assert "+revised" in round2_prompt
    assert "round1.txt" not in round2_prompt

    # Round 1's P2 finding was preserved as a follow-up suggestion on the task.
    followups = store.followups(task_id)
    assert any(f["severity"] == "P2" and "trailing whitespace" in f["text"] for f in followups)


def test_owner_revise_feedback_included_as_scope_in_all_subsequent_reviews(repo, tmp_path, monkeypatch):
    prompt_dir = tmp_path / "prompts"
    monkeypatch.setenv("NEXO_FAKE_PROMPT_DIR", str(prompt_dir))

    task_id = graph.start("Create hello.txt MULTI_ROUND_FILES OWNER_SCOPE_CHECK", repo, "fake", "fake")
    assert store.get(task_id)["status"] == "awaiting_approval"

    graph.resume(task_id, "revise", "Add stepper to the wizard")
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert store.get(task_id)["verdict"] == "APPROVE"

    graph.resume(task_id, "revise", "Also add keyboard shortcuts")
    assert store.get(task_id)["status"] == "awaiting_approval"
    assert store.get(task_id)["verdict"] == "APPROVE"

    review_prompts = sorted(prompt_dir.glob("reviewer-*.txt"))
    assert len(review_prompts) == 3

    p2 = review_prompts[1].read_text(encoding="utf-8")
    assert "requested by the owner" in p2
    assert "Add stepper to the wizard" in p2

    p3 = review_prompts[2].read_text(encoding="utf-8")
    assert "requested by the owner" in p3
    assert "Add stepper to the wizard" in p3
    assert "Also add keyboard shortcuts" in p3


def test_auto_merge_accepts_approve_with_followups(repo):
    task_id = graph.start(
        "Create hello.txt FINDINGS_P2_P3_ONLY",
        repo,
        "fake",
        "fake",
        options={"auto_merge": True},
    )
    row = store.get(task_id)
    assert row["status"] == "merged"
    assert row["verdict"] == "APPROVE_WITH_FOLLOWUPS"
    assert (repo / "hello.txt").exists()
    assert len(store.followups(task_id)) == 2


def test_followups_backlog_and_dismiss_via_api_and_project_settings(repo):
    proj = projects.create("FollowupsProj", [str(repo)])
    task_id = graph.start("Create hello.txt FINDINGS_P2_P3_ONLY", repo, "fake", "fake")
    items = store.followups(task_id)
    assert len(items) == 2
    p2, p3 = items[0], items[1]

    httpd = server.Server(("127.0.0.1", 0), server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def req(method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"X-Nexo-Token": server.TOKEN}
        if data is not None:
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
        with urllib.request.urlopen(r) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    try:
        # Task detail includes followups.
        status, detail = req("GET", f"/api/tasks/{task_id}")
        assert status == 200
        assert len(detail["followups"]) == 2

        # Owner creates backlog item from P2.
        status, created = req("POST", f"/api/tasks/{task_id}/followups/{p2['id']}/backlog", {})
        assert status == 201
        backlog_id = created["task_id"]
        backlog_row = store.get(backlog_id)
        assert backlog_row is not None
        assert backlog_row["status"] == "backlog"
        assert backlog_row["title"].startswith("[P2]")
        assert "Handle empty input edge case" in backlog_row["task"]

        # Owner dismisses P3.
        status, dismissed = req("POST", f"/api/tasks/{task_id}/followups/{p3['id']}/dismiss", {})
        assert status == 200
        assert dismissed["followup"]["status"] == "dismissed"

        # Trail records both actions.
        events = trail.events(task_id)
        followup_events = [e for e in events if e["kind"] == "followup"]
        assert len(followup_events) == 2

        # Project settings endpoint updates review_auto_fix.
        status, proj_res = req("POST", f"/api/projects/{proj['id']}", {"review_auto_fix": ["P0"]})
        assert status == 200
        assert proj_res["review_auto_fix"] == ["P0"]
    finally:
        httpd.shutdown()
        httpd.server_close()
