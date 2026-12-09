"""Planner role: turn a rough request into precise instructions for a worker."""

from __future__ import annotations

import json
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


def plan(request: str, repo: Path, agent: str, model: str = "", effort: str = "", timeout: int = 300,
         *, structured: bool = False) -> dict:
    """Run the planner read-only in the repo and return the improved instructions."""
    if not request.strip():
        raise ValueError("Write a request first")
    runner = agents.get(agent)
    repo = gitops.repo_root(Path(repo))
    plan_id = store.new_id()
    log = config.home() / "plans" / f"{plan_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    prompt = ("You are a read-only planning advisor. Do not modify files or run tasks.\n" + request.strip()
              if structured else PLAN_TEMPLATE.format(request=request.strip()))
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
    return {"id": plan_id, "instructions": text if structured else _trim_preamble(text),
            "planner": f"{agent}:{model or 'default'}"}


def plan_criteria(objective: dict, indices: list[int], repo: Path, agent: str,
                  model: str = "", effort: str = "") -> dict:
    """Draft the selected criteria together; retry only missing/invalid criteria."""
    messages = []
    drafts = {}
    context = (f"Read-only objective planning. Objective: {objective['title']}\nWhy: {objective['why']}\n"
               "Read the repository once, only the files needed to identify implementation scope. "
               "Do not edit files or run tasks. The owner must accept drafts before creating tasks.\n"
               "Return ONLY a JSON array with one object per selected criterion: "
               '[{"criterion_index": 0, "title": "Task title", "size": "S", '
               '"spec": "Precise implementation instructions with a CONTEXT MANIFEST of exact existing file paths", '
               '"acceptance": "Verifiable acceptance criteria"}]. '
               "Size must be S or M. Title, spec and acceptance must be nonempty strings. "
               "Use the original criterion_index values below; keep each task scoped to its criterion.\n")

    def draft(selected):
        request = context + "Selected criteria:\n" + json.dumps(
            [{"criterion_index": i, "text": objective["criteria"][i]["text"]} for i in selected])
        try:
            raw = plan(request, repo, agent, model, effort, structured=True)["instructions"].strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
            items = json.loads(raw)
            if not isinstance(items, list):
                raise ValueError("Expected a JSON array")
        except (ValueError, KeyError) as exc:
            messages.append(f"Could not read drafts for criteria {', '.join(str(i + 1) for i in selected)}: {exc}")
            return
        for item in items:
            if (not isinstance(item, dict) or type(item.get("criterion_index")) is not int
                    or item["criterion_index"] not in selected or item["criterion_index"] in drafts
                    or any(not isinstance(item.get(k), str) or not item[k].strip()
                           for k in ("title", "spec", "acceptance"))
                    or item.get("size") not in ("S", "M") or "CONTEXT MANIFEST" not in item["spec"]):
                messages.append("Dropped a malformed or duplicate advisor draft.")
                continue
            drafts[item["criterion_index"]] = {
                "criterion_index": item["criterion_index"], "title": item["title"].strip(),
                "task": item["spec"].strip(), "estimate": item["size"], "acceptance": item["acceptance"].strip()}

    draft(indices)
    for index in indices:
        if index not in drafts:
            messages.append(f"Retrying criterion {index + 1} individually.")
            draft([index])
            if index not in drafts:
                messages.append(f"No valid draft for criterion {index + 1}; try planning it again.")
    return {"drafts": [drafts[i] for i in indices if i in drafts], "messages": messages}


def _trim_preamble(text: str) -> str:
    """Start at the 'Goal:' section if the agent added chatter before it."""
    match = re.search(r"^\**\s*Goal\s*:?", text, re.IGNORECASE | re.MULTILINE)
    return text[match.start():].strip() if match else text
