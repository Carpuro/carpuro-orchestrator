"""Planner role: turn a rough request into precise instructions for a worker."""

from __future__ import annotations

import re
from pathlib import Path

from . import agents, availability, config, context, gitops, store

PLAN_TEMPLATE = """\
You are the planner in a multi-agent coding workflow. Another agent (the worker)
will implement the request below in this repository. Do NOT modify any files;
read the repository only as needed to be specific.

Request from the owner:
{request}

Rewrite it as clear instructions for the worker, in English, using exactly these
sections:
Goal: one or two sentences.
Context: relevant files, functions or conventions you found (paths).
Steps: a short numbered list.
Acceptance criteria: bullet list of verifiable outcomes (tests to add or run).
Out of scope: what the worker must not touch.

Output only the instructions, no preamble.
"""

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def plan(request: str, repo: Path, agent: str, model: str = "", effort: str = "", timeout: int = 300) -> dict:
    """Run the planner read-only in the repo and return the improved instructions."""
    if not request.strip():
        raise ValueError("Write a request first")
    runner = agents.get(agent)
    repo = gitops.repo_root(Path(repo))
    plan_id = store.new_id()
    log = config.home() / "plans" / f"{plan_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    prompt = PLAN_TEMPLATE.format(request=request.strip())
    block = context.prompt_block(str(repo))
    if block:
        prompt = f"{block}\n\n---\n\n{prompt}"
    result = agents.run(
        runner, "reviewer", prompt, repo, log,
        timeout=timeout, opts={"model": model, "effort": effort},
    )
    availability.note_run(agent, result.exit_code, result.output)
    text = ANSI.sub("", result.output).strip()
    if result.exit_code != 0 or not text:
        raise ValueError(f"Planner failed (exit {result.exit_code}): {text[-300:]}")
    return {"id": plan_id, "instructions": _trim_preamble(text), "planner": f"{agent}:{model or 'default'}"}


def _trim_preamble(text: str) -> str:
    """Start at the 'Goal:' section if the agent added chatter before it."""
    match = re.search(r"^\**\s*Goal\s*:?", text, re.IGNORECASE | re.MULTILINE)
    return text[match.start():].strip() if match else text
