# Subscription issue execution validation

This report covers the subscription issue-execution feature, built in seven
slices (S1–S7 below). Fixture results and observed subscription behavior are
recorded separately. Thread and run identifiers from the live run are redacted.

## Automated coverage

The issue suites exercise portable graph validation, linked-worktree identity,
immutable authorization, private transactional persistence, credential screening,
sequential dispatch, exact brief snapshots, fresh issue threads, same-issue
repair, source isolation, declared scopes (including ignored files), bounded
context and output, real behavioral verification in an OS sandbox, false worker
success, stale results, timeout/cancellation, follow-up discovery and dependencies,
generation limits and deduplication, CLI controls, quota/auth refusal, pause races,
read-only status, duplicate controller locking and explicit interruption recovery.

Recovery fixtures inject failure at worktree intent/creation, launch intent,
implementation, before/after verification, and result publication. A saved active
attempt is never blindly replayed. Tests also reject FIFO files, symlinks and
late database hardlink/symlink replacement. Fixture worker claims alone cannot
advance a dependency.

Run the repository suite with `HARNESS_STATE_DIR` unset when your shell exports it:

```sh
env -u HARNESS_STATE_DIR python -m unittest discover -s tests -v
python -m build
python scripts/audit_release.py dist/*
python scripts/smoke_wheel.py dist/*.whl
```

The inherited state override otherwise redirects existing chat/handoff fixtures
outside their temporary Harness homes. This was reproduced on unchanged main;
clean-environment chat (35 tests) and handoff (9 tests) suites passed. The full
suite also covers managed execute, launch/run/chat, handoffs, authentication,
configuration ownership, project memory isolation and package lifecycle.

The full local suite ran **391 tests: 390 passed and one OpenCode plugin
runtime check was skipped**. Python 3.12.14 on macOS arm64 was used. The source/sdist/wheel audit
and isolated clean-wheel smoke passed; the installed wheel exposes the new
command entry points and imports the issue modules.

| Issue | Implemented boundary | Principal checks |
| --- | --- | --- |
| S1 | Portable graph + separate private issue store | schema, dependencies, revisions, identity, atomic state |
| S2 | Native subscription-only worker | effective auth/config, local tools, thread/model/mode, quota, cancellation |
| S3 | Sequential isolated controller | context snapshots, distinct threads, scopes, dependency visibility |
| S4 | Controller verification + result publication | real failing/passing tests, stale evidence, false completion |
| S5 | Native planning + bounded discoveries | intent, graph validation, dedupe, prerequisite insertion, scope decisions |
| S6 | CLI + explicit recovery | controls, locks, crash transitions, immutable resume authorization |
| S7 | Workflow integration + live evidence | behavioral fixture chain, clean wheel, bounded subscription smoke |

## Observed native behavior

Codex `0.166.0` was tested with its native OpenAI provider and its own login.
The default model at the time was `gpt-6.1-sol`. No credential material was
copied into context or this report, and the CLI's normal credential store was
used.

Two initial bounded planning runs (120 seconds maximum each) refused completion:
repository tools reported `code-mode host is disabled`. The planner honestly
recorded unresolved repository inspection and no dependent coding work started.
This exposed a real protocol/configuration interaction absent from the initial
fixtures. The adapter now retains the required internal executor host while
external integrations, delegation, paid provider paths and command network remain
disabled. New fixtures cover that setting. Ambient skill discovery additionally
requires explicit per-SKILL.md disablement and readback; an empty table or only
the host-discovery flag is insufficient on this version.

A later bounded run exposed a second native detail: an empty `environments`
list disables local execution as well as remote environments. The worker now
selects and validates only `local`. A real command probe checks execution before
inference. On macOS the narrowed filesystem policy also exposed Git's global
configuration and Apple toolchain-cache dependencies. The worker now uses the
real standard toolchain binaries, `/dev/null` global/system Git config and
read-only access to the toolchain; it retains the temporary-directory denial.
The native preflight executes `pwd`, Git inspection and Python repository reads
under the same effective permissions/environment.

The next live planner/worker completed implementation and all four greeting
checks passed, but the worker called pending controller verification an
unresolved problem. Harness conservatively blocked the queue. The result prompt
now explicitly reserves unresolved problems for defects or decisions that
controller checks cannot resolve; this does not relax the completion gate.

The final smoke **passed** in 105.96 seconds. The exact source fingerprint and
bounded protocol/test evidence are in [the machine-readable report](issues-live-validation.json).
Both dependent issues reached verified `done`; the run remained at the configured
`awaiting_final_review` gate.

| Stage | Native thread | Observed evidence |
| --- | --- | --- |
| Planning | `<thread-id-1>` | Saved brief produced schema-valid two-issue graph |
| Greeting | `<thread-id-2>` | `python3 -B -m unittest test_greeting`: exit 0, 3 behavioral tests |
| Loud greeting | `<thread-id-3>` | `python3 -B -m unittest test_greeting test_loud`: exit 0, 5 behavioral tests |

The dependent received the prerequisite result through its persisted context
manifest and imported the prior issue's code. Its first acceptance assessment was
incomplete despite passing checks, so it stayed on the same thread for one bounded
repair; the original assessment failure and subsequent accepted result remain in
the report. Fixture coverage separately demonstrates an actual failing test,
repair and dependency blocking. The source checkout remained unchanged.

Implementation SHA-256:
`d2198c70fcba97edc4f3adaaa73725c3ff3cbcc929ff99332bbd696510307ed2`.
This hashes the names and contents of the four `issues*.py` modules in sorted
order, identifying the implementation that was validated.
The final smoke ran the saved brief through native planning, then two dependent
coding issues. Limits are 120 seconds for planning, 120 per coding turn, 2 attempts
per issue, 2 issues total, 20 seconds per check and 300 seconds per explicit run.
The native process groups, disposable worktrees, private state and repository are
removed after extracting bounded evidence. Native session records remain in
Codex's normal store. No GitHub publication, provider fallback, credit redemption,
credit purchase or deployment is performed.

## Limits

A single local live run establishes only the recorded model/CLI/environment. It
does not validate other Codex versions or operating systems. Missing/unknown
subscription allowance pauses before inference. Unknown quota reset information
stays unknown; quota handling is exercised by deterministic fixtures rather than
intentionally consuming a real account to exhaustion. Native internal transport
retries cannot be independently counted. The native-session wall-clock limit is
supervised; short capability subprocesses and cleanup have separate bounded
timeouts. The controller also checks its invocation deadline between checks.
Linux permission-glob matching is supplied by Codex and may be evaluated when
processes are launched. Verification's runtime/file limitations are documented
in [the workflow](issues.md).

The source development environment and clean-wheel installation are checked
separately. The existing global `harness issues --help` was checked and rejects
the command; the development environment and built wheel include it. The user's existing global Harness installation is not replaced;
version `0.3.0` alone does not distinguish this development feature from main.

Protocol and filesystem policy references:
[official App Server documentation](https://learn.chatgpt.com/docs/app-server),
[official filesystem permission profiles](https://learn.chatgpt.com/docs/permissions#file-access-limited-to-workspace).
