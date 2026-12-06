import os
import sys

sys.path.insert(0, os.getcwd())
from intervals import merge_intervals  # noqa: E402

assert merge_intervals([]) == []
assert merge_intervals([(1, 3), (2, 6), (8, 10), (15, 18)]) == [(1, 6), (8, 10), (15, 18)]
assert merge_intervals([(1, 4), (4, 5)]) == [(1, 5)]
assert merge_intervals([(5, 7), (1, 2), (2, 4)]) == [(1, 4), (5, 7)]
assert merge_intervals([(1, 10), (2, 3)]) == [(1, 10)]
print("intervals: all hidden tests passed")
