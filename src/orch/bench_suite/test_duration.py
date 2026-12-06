import os
import sys

sys.path.insert(0, os.getcwd())
from durations import parse_duration  # noqa: E402

assert parse_duration("90s") == 90
assert parse_duration("1h30m") == 5400
assert parse_duration("2h") == 7200
assert parse_duration("1h 2m 3s") == 3723
assert parse_duration("45m") == 2700
for bad in ("", "abc", "10x", "-5m"):
    try:
        parse_duration(bad)
    except ValueError:
        continue
    raise AssertionError(f"parse_duration({bad!r}) must raise ValueError")
print("durations: all hidden tests passed")
