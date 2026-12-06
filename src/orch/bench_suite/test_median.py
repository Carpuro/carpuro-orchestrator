import os
import sys

sys.path.insert(0, os.getcwd())
from stats import mean, median  # noqa: E402

assert median([3, 1, 2]) == 2
assert median([4, 1, 3, 2]) == 2.5
assert median([5]) == 5
assert mean([1, 2, 3, 4]) == 2.5
try:
    median([])
except ValueError:
    pass
else:
    raise AssertionError("median([]) must raise ValueError")
print("median: all hidden tests passed")
