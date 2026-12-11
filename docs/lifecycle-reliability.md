# Merge, validation and worker lifecycle reliability

## Incident findings (2026-12-11)

The retained production logs were inspected read-only. No production task,
worktree, role, queue setting or running app was changed.

- `queueing.after_merge` synchronously recovered other tasks; recovery always
  ran checks. That made a successful merge wait for unrelated full suites, even
  inside the fresh merge CLI's 120-second wrapper.
- The old maintenance and repository locks only protected threads in one
  process. Owner recovery, the app queue and a fresh merge CLI could enter the
  same task independently. Recovery read a checkpoint before any exclusion,
  and could overwrite the checkpoint and worktree another invocation was using.
- `c9eca9d0/check-2.log` explicitly contains differing running/disk HEAD and
  source fingerprints during validation. Its later UI failures and the recovery
  API failures are separate evidence; they must be checked on stable source,
  rather than all being attributed to that race.
- `d66eb12c/check-2.log` reports 503 passing tests in 630.01 seconds.
  `ca3bbf87/check-2.log` reports three failures in 554.12 seconds. Repeating these
  suites is material, rather than a cosmetic progress-state problem.
- The two worker logs (`1434310c` and `d2143f94`) contain final summaries but no
  authoritative supervisor exit record. The supplied audit found their edits
  and round 1 intact after the merges. A merge alone has not been shown to replay
  those workers. The earlier retained restart events are a different path.
- There was also a supervision gap: writing an arbitrarily large prompt to a
  pipe happened before `wait(timeout)`. A CLI that stopped reading could block
  the supervisor outside its timeout. Final output is not proof of process exit.

Live SQLite/process inspection and coordination tools were inaccessible in the
worker sandbox. Their approval fallback also failed. Therefore the historical
reason those two production workers remained Working is still unconfirmed.

## Implemented protocol

Task lifecycle entrypoints acquire an OS file lock before opening checkpoints,
changing status or launching work. The lock is shared by the app and fresh CLI,
has no lease to expire under a live worker, and releases on exception or process
death. Repository locks use the common Git directory, including when addressed
through a worktree. Lock order is task, repository, short database transaction.
Repository locks are released before agent resolution or check execution.

Merge hooks only persist the newest requested base OID. Repeated notifications
for that OID coalesce. The queue starts idle maintenance through the ordinary
background lifecycle, so it is counted as active work. Live workers and checked
trees are excluded. A base advance during checks leaves a newer request pending.
Maintenance notification failure cannot change an already merged task to Error.

Validation identity includes task/worktree, HEAD and tree, target base OID,
command, timeout, check environment options, tracked edits and untracked inputs.
Successes and failures are reused only for the exact clean tested identity.
An unchanged patch ID is used only for review preservation, never as a test
cache key. A genuinely different integration state runs checks again. Source
mutation during a run fails validation and is not cached. Approval compares the
tested identity atomically with the base merge. Legacy checks without an
identity require one explicit update before merge.

Every validation records start/end, reason, identity, elapsed time and an
immutable run log; the established latest-round log remains available. Worker
process start/exit events distinguish a final CLI summary from actual exit.
Status moves to Committing at exit, before availability bookkeeping. Each normal
worker execution is finalized once; duplicate `execute` calls cannot replay a
completed task.

Agent stdin comes from a temporary file, so prompt delivery cannot block the
supervision timeout. Windows workers/checks start suspended, enter a kernel job
with kill-on-close, then resume. Their tools stop before worktree ownership is
released, including if the parent crashes. Other platforms use process groups.
Small process receipts record spawning/running/exited states and PID creation
identity. Missing or uncertain exit evidence produces an actionable interruption
instead of automatic worker replay. After inspecting an uncertain process tree,
an operator can archive the named `.process.json` receipt in the task's logs and
choose the appropriate owner recovery action. Do not archive a still-live receipt.

## Regression evidence and deployment limits

`tests/test_lifecycle_reliability.py` uses fake CLIs, real isolated Git repos and
barriers. It covers cross-process task/repository contention, exception/crash
release, unchanged success/failure reuse, new base/tree/command/options,
maintenance coalescing, mutation during checks, and a fresh merge CLI completing
while another suite remains blocked. It also keeps a summary-producing worker
alive across an unrelated merge and asserts identical PID identity, edits, HEAD
and round, followed by one exit and one finalization. The Windows parent-crash
case verifies that owned tools actually stop. Unknown process state never
automatically replays a worker.

The measured counter scenario runs one check for four identical owner requests,
then one additional check after three notifications for a new base. An identical
failed result remains failed. A command or timeout change runs another check.

This protocol applies to processes that have loaded the fix. An already running
old app cannot retroactively honor a new interprocess lock protocol; load the fix
when idle. This change does not attempt to preserve agent sessions across
arbitrary app restarts. No UI layout changed; all new explanations remain in the
existing task attention/Trail/Checks regions, following `design/layout-rules.md`.

The worker instructions prohibit committing. The orchestrator must create the
review commit and perform its final verification on that committed HEAD. Local
validation uses a frozen source tree with unchanged HEAD and fingerprints.
