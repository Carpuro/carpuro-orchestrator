from nexo import usage

SAMPLE = (
    "Gemini Models\tWeekly Limit Remaining\t92%\t2026-12-14T19:46:54Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t71%\t2026-12-09T01:31:02Z\n"
    "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
    "Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
)


def test_parse_agy_usage_converts_remaining_to_used_and_skips_unused_pools():
    windows = usage.parse_agy_usage(SAMPLE)
    assert windows == [
        {"name": "Gemini weekly", "used": 8.0, "resets_at": "2026-12-14T19:46:54+00:00"},
        {"name": "Gemini 5-hour", "used": 29.0, "resets_at": "2026-12-09T01:31:02+00:00"},
    ]


def test_read_antigravity_is_cached(monkeypatch):
    calls = []

    class Done:
        stdout = SAMPLE

    monkeypatch.setattr(usage.shutil, "which", lambda name: "agy")
    monkeypatch.setattr(usage.subprocess, "run", lambda *a, **k: calls.append(a) or Done())
    usage._agy_cache.update(at=0.0, data=None)
    first = usage.read_antigravity()
    second = usage.read_antigravity()
    assert first == second and first["source"] == "agy usage" and len(calls) == 1
    usage._agy_cache.update(at=0.0, data=None)
