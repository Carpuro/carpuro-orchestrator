"""Stand-in agent CLI for tests. Reads the prompt from stdin.

worker: writes hello.txt (records whether feedback was present), unless the
        prompt contains NOOP.
reviewer: prints a verdict (CHANGES if the prompt contains PLEASE_REJECT).
"""

import re
import sys
import subprocess
from pathlib import Path
from nexo.proc import HIDDEN

role = sys.argv[1]
prompt = sys.stdin.read()

if role == "worker":
    revised = "previous attempt" in prompt
    if "FAIL_ONCE" in prompt and not revised:
        print("Test worker error: deliberate failure")
        sys.exit(1)
    if "RESOLVE_REBASE" in prompt and "Rebase this task branch onto" in prompt:
        base = re.search(r"Rebase this task branch onto (\S+)", prompt).group(1)
        result = subprocess.run(["git", "rebase", base], capture_output=True, **HIDDEN)
        if result.returncode:
            files = subprocess.run(["git", "diff", "--name-only", "--diff-filter=U"], capture_output=True, text=True, check=True, **HIDDEN).stdout.splitlines()
            for file in files:
                Path(file).write_text("resolved: owner and worker\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], check=True, **HIDDEN)
            subprocess.run(["git", "-c", "core.editor=true", "rebase", "--continue"], check=True, **HIDDEN)
    elif "NOOP" not in prompt and not ("EMPTY_ONCE" in prompt and not revised):
        revised = "previous attempt" in prompt
        named = re.findall(r"FILE=([^\s”\"]+)", prompt.split("Task:")[-1])  # the task, not the context
        target = named[0] if named else "hello.txt"
        Path(target).write_text("revised\n" if revised else "hello\n", encoding="utf-8")
    print("worker done")
else:
    print("Looks fine.")
    print("VERDICT: CHANGES" if "PLEASE_REJECT" in prompt else "VERDICT: APPROVE")
