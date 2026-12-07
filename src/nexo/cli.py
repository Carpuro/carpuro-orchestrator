"""Command-line interface: nexo run | ls | show | approve | reject | revise | agents."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import agents, config, gitops, graph, store


def _require(task_id: str):
    row = store.get(task_id)
    if row is None:
        sys.exit(f"No task matching '{task_id}'")
    return row


def _summary(row) -> None:
    print(f"task     {row['id']}  [{row['status']}]")
    print(f"agent    {row['agent']}  reviewer {row['reviewer'] or '-'}  verdict {row['verdict'] or '-'}")
    print(f"repo     {row['repo']}  ({row['base']} <- {row['branch']})")
    if row["note"]:
        print(f"note     {row['note']}")


def cmd_run(args) -> None:
    task = Path(args.file).read_text(encoding="utf-8") if args.file else args.task
    if not task:
        sys.exit("Provide a task text or --file")
    reviewer = None if args.no_review else args.reviewer
    task_id = graph.start(task, Path(args.repo), args.agent, reviewer, args.base)
    row = _require(task_id)
    _summary(row)
    if row["status"] == "awaiting_approval":
        print(f"\nReview with:  nexo show {task_id}")
        print(f"Then:         nexo approve {task_id} | nexo reject {task_id} | nexo revise {task_id} \"feedback\"")


def cmd_ls(args) -> None:
    rows = store.all_tasks(args.limit)
    if not rows:
        print("No tasks yet.")
        return
    for r in rows:
        title = r["task"].strip().splitlines()[0][:50]
        print(f"{r['id']}  {r['status']:<20} {r['agent']:<7} {r['verdict'] or '-':<8} {title}")


def cmd_show(args) -> None:
    row = _require(args.id)
    _summary(row)
    print(f"\nTask:\n{row['task'].strip()}\n")
    wt = Path(row["worktree"])
    if wt.exists():
        print(gitops.diff_stat(wt, row["base"]))
        if args.diff:
            print(gitops.diff(wt, row["base"]))
    logs = sorted(config.logs_dir(row["id"]).glob("*.log"))
    for log in logs:
        print(f"log: {log}")
    reviews = [p for p in logs if p.name.startswith("review-")]
    if reviews:
        text = reviews[-1].read_text(encoding="utf-8", errors="replace")
        print(f"\nLatest review ({reviews[-1].name}):\n{text[-3000:]}")


def cmd_decide(args, action: str) -> None:
    try:
        row = graph.check_decision(args.id, action)
    except ValueError as exc:
        sys.exit(str(exc))
    graph.resume(row["id"], action, getattr(args, "feedback", ""))
    _summary(_require(row["id"]))


def cmd_agents(args) -> None:
    from . import availability

    snap = availability.refresh()
    for name in args.test or []:
        print(f"testing {name}…")
        snap[name] = availability.verify(name)
    for name, a in snap.items():
        line = f"{name:<7} {a['state']:<11} {a.get('version') or '-'}"
        if a["state"] in ("signed_out", "unverified"):
            line += f"   ({a['login_hint'] if a['state'] == 'signed_out' else 'run: nexo agents --test ' + name})"
        print(line)


def cmd_app(args) -> None:
    from . import app

    app.run(args.port)


def cmd_ui(args) -> None:
    from . import server

    server.serve(args.port, open_browser=not args.no_browser)


def _work_id(args) -> str:
    """The id given, or the work item whose worktree contains the current directory."""
    from . import work

    if getattr(args, "id", None):
        return args.id
    item = work.for_path(Path.cwd())
    if not item:
        sys.exit("Not inside a registered worktree: pass the work id (see `nexo work ls`)")
    return item["id"]


def _print_work(item: dict) -> None:
    print(f"{item['id']}  [{item['status']}]  {item['agent']}  {item['intent']}")
    print(f"   branch   {item['branch']}  (base {item['base']})")
    print(f"   worktree {item['worktree']}")
    files = item.get("files") or []
    if files:
        print(f"   files    {', '.join(files[:12])}{' …' if len(files) > 12 else ''}")
    for c in item.get("conflicts") or []:
        print(f"   ⚠ overlaps with {c['agent']} ({c['with']}: {c['intent'][:50]}) on {', '.join(c['files'][:6])}")


def cmd_work(args) -> None:
    from . import work

    try:
        if args.action == "start":
            item = work.start(Path(args.repo), args.agent, args.intent, args.base)
            print(f"Work {item['id']} started. Work ONLY in this folder:\n{item['worktree']}")
            print(f"Branch {item['branch']}. When done and committed: nexo work submit {item['id']}")
        elif args.action == "ls":
            rows = work.items(None if args.all_repos else str(gitops.repo_root(Path(args.repo))), include_closed=args.all)
            if not rows:
                print("No active work.")
            for item in rows:
                _print_work(item)
        elif args.action == "status":
            wid = _work_id(args)
            work.touch(wid)
            item = next((i for i in work.items(include_closed=True) if i["id"] == work.get(wid)["id"]), None)
            _print_work(item)
        elif args.action == "submit":
            item = work.submit(_work_id(args), args.note or "")
            print(f"Submitted {item['id']} for review. The owner merges it from Nexo (Tasks → Active work).")
        elif args.action == "merge":
            item = work.merge(args.id)
            print(f"Merged {item['id']} into {item['base']}.")
        elif args.action == "abandon":
            item = work.abandon(args.id)
            print(f"Abandoned {item['id']}: worktree and branch removed.")
    except (ValueError, gitops.GitError) as exc:
        sys.exit(str(exc))


def main(argv: list[str] | None = None) -> None:
    # Windows consoles default to cp1252; agent output often contains Unicode.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p =argparse.ArgumentParser(prog="nexo", description="Run coding agents in isolated worktrees.")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="start a task")
    run.add_argument("task", nargs="?", help="task text")
    run.add_argument("--file", help="read the task from a file")
    run.add_argument("--repo", default=".", help="target git repo (default: cwd)")
    run.add_argument("--agent", default="claude", choices=list(agents.AGENTS))
    run.add_argument("--reviewer", default="codex", choices=list(agents.AGENTS))
    run.add_argument("--no-review", action="store_true")
    run.add_argument("--base", help="base branch (default: repo's current branch)")
    run.set_defaults(func=cmd_run)

    ls = sub.add_parser("ls", help="list tasks")
    ls.add_argument("--limit", type=int, default=30)
    ls.set_defaults(func=cmd_ls)

    show = sub.add_parser("show", help="show a task, its diff stat and review")
    show.add_argument("id")
    show.add_argument("--diff", action="store_true", help="print the full diff")
    show.set_defaults(func=cmd_show)

    for action in ("approve", "reject"):
        sp = sub.add_parser(action, help=f"{action} a task awaiting approval")
        sp.add_argument("id")
        sp.set_defaults(func=lambda a, act=action: cmd_decide(a, act))

    rev = sub.add_parser("revise", help="send feedback and run the worker again")
    rev.add_argument("id")
    rev.add_argument("feedback")
    rev.set_defaults(func=lambda a: cmd_decide(a, "revise"))

    ag = sub.add_parser("agents", help="check agent availability (installed, signed in, verified)")
    ag.add_argument("--test", nargs="+", metavar="AGENT",
                    help="also send a tiny live prompt to these agents (spends a few tokens)")
    ag.set_defaults(func=cmd_agents)

    app = sub.add_parser("app", help="open the dashboard as a desktop app window")
    app.add_argument("--port", type=int, default=8765)
    app.set_defaults(func=cmd_app)

    ui = sub.add_parser("ui", help="open the local web dashboard")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-browser", action="store_true")
    ui.set_defaults(func=cmd_ui)

    wk = sub.add_parser("work", help="agent worktrees: start, list, status, submit, merge, abandon")
    wsub = wk.add_subparsers(dest="action", required=True)
    w_start = wsub.add_parser("start", help="create your own worktree and branch for a piece of work")
    w_start.add_argument("intent", help="what you are about to do")
    w_start.add_argument("--agent", required=True, help="who is working (claude, codex, kimi…)")
    w_start.add_argument("--repo", default=".")
    w_start.add_argument("--base", help="base branch (default: the repo's current branch)")
    w_ls = wsub.add_parser("ls", help="active work in this repo, with files touched and overlaps")
    w_ls.add_argument("--repo", default=".")
    w_ls.add_argument("--all", action="store_true", help="include merged and abandoned work")
    w_ls.add_argument("--all-repos", action="store_true")
    w_status = wsub.add_parser("status", help="your work item (id optional inside its worktree)")
    w_status.add_argument("id", nargs="?")
    w_submit = wsub.add_parser("submit", help="mark committed work ready for the owner's review")
    w_submit.add_argument("id", nargs="?")
    w_submit.add_argument("--note", help="short handoff: what changed, what is pending")
    for name, text in (("merge", "merge submitted work into its base branch"), ("abandon", "remove a worktree and its branch")):
        sp = wsub.add_parser(name, help=text)
        sp.add_argument("id")
    wk.set_defaults(func=cmd_work)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
