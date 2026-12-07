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
    revised = "previous attempt" in prompt
    if "FAIL_ONCE" in prompt and not revised:
        print("Test worker error: deliberate failure")
        sys.exit(1)
    if "Resolve the markers, do not run git" in prompt:
        if "RESOLVE_REBASE" in prompt:
            section = prompt.split("Conflicting files:\n")[-1].split("\nResolve the markers")[0]
            for line in section.splitlines():
                if line.startswith("- "):
                    Path(line[2:]).write_text("resolved: owner and worker\n", encoding="utf-8")
    elif "NOOP" not in prompt and not ("EMPTY_ONCE" in prompt and not revised):
        revised = "previous attempt" in prompt
        named = re.findall(r"FILE=([^\s”\"]+)", prompt.split("Task:")[-1])  # the task, not the context
        target = named[0] if named else "hello.txt"
        Path(target).write_text("revised\n" if revised else "hello\n", encoding="utf-8")
    print("worker done")
else:
    changes = "PLEASE_REJECT" in prompt or ("REVIEW_ONCE" in prompt and "\n+revised" not in prompt)
    print("Please revise hello.txt to address the first round." if changes else "Looks fine.")
    print("VERDICT: CHANGES" if changes else "VERDICT: APPROVE")
