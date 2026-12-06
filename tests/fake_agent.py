"""Stand-in agent CLI for tests. Reads the prompt from stdin.

worker: writes hello.txt (records whether feedback was present), unless the
        prompt contains NOOP.
reviewer: prints a verdict (CHANGES if the prompt contains PLEASE_REJECT).
"""

import re
import sys
from pathlib import Path

role = sys.argv[1]
prompt = sys.stdin.read()

if role == "worker":
    if "NOOP" not in prompt:
        revised = "previous attempt" in prompt
        named = re.findall(r"FILE=([^\s”\"]+)", prompt.split("Task:")[-1])  # the task, not the context
        target = named[0] if named else "hello.txt"
        Path(target).write_text("revised\n" if revised else "hello\n", encoding="utf-8")
    print("worker done")
else:
    print("Looks fine.")
    print("VERDICT: CHANGES" if "PLEASE_REJECT" in prompt else "VERDICT: APPROVE")
