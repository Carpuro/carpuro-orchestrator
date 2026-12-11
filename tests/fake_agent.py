"""Stand-in agent CLI for tests. Reads the prompt from stdin.

worker: writes hello.txt (records whether feedback was present), unless the
        prompt contains NOOP.
reviewer: prints a verdict (CHANGES if the prompt contains PLEASE_REJECT).
"""

import os
import re
import sys
from pathlib import Path

role = sys.argv[1]
prompt = sys.stdin.read()

prompt_dir = os.environ.get("NEXO_FAKE_PROMPT_DIR")
if prompt_dir:
    out_dir = Path(prompt_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    idx = len(list(out_dir.glob(f"{role}-*.txt"))) + 1
    (out_dir / f"{role}-{idx}.txt").write_text(prompt, encoding="utf-8")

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
    elif "MULTI_ROUND_FILES" in prompt:
        if not revised:
            Path("round1.txt").write_text("round1-only\n", encoding="utf-8")
            Path("hello.txt").write_text("hello\n", encoding="utf-8")
        else:
            existing = Path("hello.txt").read_text(encoding="utf-8") if Path("hello.txt").exists() else ""
            Path("hello.txt").write_text(existing + "revised\n", encoding="utf-8")
    elif "NOOP" not in prompt and not ("EMPTY_ONCE" in prompt and not revised):
        revised = "previous attempt" in prompt
        named = re.findall(r"FILE=([^\s”\"]+)", prompt.split("Task:")[-1])  # the task, not the context
        target = named[0] if named else "hello.txt"
        Path(target).write_text("revised\n" if revised else "hello\n", encoding="utf-8")
    print("worker done")
    if os.environ.get("NEXO_FAKE_RELEASE"):
        import time
        print("Implementation summary complete; process is still running", flush=True)
        Path(os.environ["NEXO_FAKE_READY"]).write_text(str(os.getpid()))
        deadline = time.monotonic() + 40
        while not Path(os.environ["NEXO_FAKE_RELEASE"]).exists():
            if time.monotonic() > deadline:
                sys.exit(2)
            time.sleep(.02)
else:
    is_followup = "Changes since the last review round" in prompt
    if "FINDINGS_P2_P3_ONLY" in prompt:
        print("- [P2] Handle empty input edge case")
        print("- [P3] Polish button spacing")
        print("VERDICT: APPROVE_WITH_FOLLOWUPS")
    elif "FINDINGS_P2_CHANGES" in prompt:
        if is_followup:
            print("- [P2] [FIXED] Handle empty input edge case")
            print("VERDICT: APPROVE")
        else:
            print("- [P2] Handle empty input edge case")
            print("VERDICT: CHANGES")
    elif "FINDINGS_P1_THEN_FIX" in prompt:
        if is_followup:
            print("- [P1] [FIXED] Missing error check in hello.txt")
            print("VERDICT: APPROVE_WITH_FOLLOWUPS")
        else:
            print("- [P1] Missing error check in hello.txt")
            print("- [P2] Edge case for trailing whitespace")
            print("VERDICT: CHANGES")
    elif "FINDINGS_P0_ONCE" in prompt:
        if is_followup:
            print("- [P0] [FIXED] Potential data loss on write")
            print("VERDICT: APPROVE")
        else:
            print("- [P0] Potential data loss on write")
            print("VERDICT: CHANGES")
    elif "OWNER_SCOPE_CHECK" in prompt:
        if is_followup and "requested by the owner" in prompt and "Add stepper" in prompt:
            print("Owner-requested stepper is in scope.")
            print("VERDICT: APPROVE")
        elif is_followup:
            print("- [P1] Stepper is out of scope")
            print("VERDICT: CHANGES")
        else:
            print("Initial change looks good.")
            print("VERDICT: APPROVE")
    else:
        changes = "PLEASE_REJECT" in prompt or ("REVIEW_ONCE" in prompt and "\n+revised" not in prompt)
        print("Please revise hello.txt to address the first round." if changes else "Looks fine.")
        print("VERDICT: CHANGES" if changes else "VERDICT: APPROVE")
