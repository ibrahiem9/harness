# Subscription issue execution contract (schema 1)

This local, sequential mode never uses API keys, provider fallback, or automatic
credit purchases.

Project-owned JSON definitions reference a UTF-8 brief and optional context files
by relative repository paths. They contain 1–100 stable unique issue IDs, titles,
rationale, dependencies, authorized path scopes, acceptance criteria and nonempty
verification argv lists. Missing dependencies, cycles, incompatible schemas,
symlinks and cross-project paths fail before dispatch. Commands are argv, never
implicitly shell strings. Shell and agent launch commands are unavailable.
Only trusted project definitions should be authorized.

```json
{"schema":1,"brief":"brief.md","issues":[
  {"id":"core","title":"Implement greeting","rationale":"Required by brief",
   "dependencies":[],"scope":["hello.py","test_hello.py"],"context":[],
   "acceptance":["Greeting returns the requested name"],
   "verification":[["python3","-m","unittest","test_hello"]]}
]}
```

Private runtime state lives under Harness state `issues/PROJECT_ID/`, keyed by
the canonical Git common directory (linked worktrees share identity). Brief and
issue hashes, exact context manifests, launch intent, thread IDs, attempts,
verification, worktree provenance and results survive restarts. Existing
`execute` databases are untouched. Portable definitions have no runtime thread
IDs or credentials. GitHub URLs are references, never publication instructions.

The command family is `harness issues plan`, `run`, `status`, `resume`, `pause`,
`cancel`, plus explicit `reconcile` and `accept` controls. Run authorization saves
model, workspace permission mode, path scope, limits, follow-up policy and final
review policy. Resume reuses it without widening it. GitHub publication is not
implemented. Completion never commits, merges, pushes, deploys or removes work.

Issue states are ready, running, verifying, done, blocked, failed and cancelled.
A dependency is ready only after every prerequisite has current verified results.
Worker completion is implementation evidence; controller verification establishes
issue completion. Required checks must pass and cover the acceptance criteria;
missing executable checks are rejected. A final human review, when configured,
remains separate from verified issues. Attempts retain previous failures.

Each attempt records issue/brief revision, new thread identity, context manifest,
implementation summary, decisions, unresolved problems and follow-up proposals.
Results record changed paths/diff digest, actual commands, exit status, bounded
output, acceptance assessment and checked tree fingerprint. Changes invalidate
verification; revisions to portable definitions or the brief pause a saved run
instead of silently authorizing a different task. Start a new run for revised
scope. Interrupted launches or writes are never automatically replayed: inspect
worktree/evidence and explicitly reconcile uncertain outcomes.

## Commands

Run from the target repository, or put `--repo PATH` immediately after `issues`.
An explicit model is required; no model substitution occurs.

```sh
harness issues plan brief.md --output issues.json --model gpt-6.1-sol --authorize
harness issues run issues.json --model gpt-6.1-sol --authorize \
  --max-attempts 3 --max-issues 20 --worker-timeout 300 \
  --verification-timeout 60 --run-timeout 1800
harness issues status RUN_ID
harness issues pause RUN_ID
harness issues resume RUN_ID
harness issues cancel RUN_ID
harness issues accept RUN_ID
```

`--authorize` authorizes the exact saved local graph, brief, path scopes and argv
checks. It is required on the initial plan/run commands, not on resume. Planning
can write only its explicitly selected new output definition; existing outputs
are never replaced. Briefs and generated graphs need not be committed. Exact
brief/context/instruction contents are snapshotted from the source checkout;
code begins at the saved Git HEAD. Other uncommitted source changes are excluded.
Workers inspect the current isolated worktree on every issue. `context` entries
are existing relative filenames only, with no line-number suffixes or prose;
prerequisite results supply evidence for files that earlier issues create.
Include project decisions as explicit context files, for example
`docs/decisions.md`. Parent-workspace memory and prior conversations are excluded.

Default final review leaves all verified issues in `done` and the run in
`awaiting_final_review`. Review the worktree and saved status, then use `accept`.
`--no-final-review` authorizes completion after verification without that extra
review. Neither policy performs Git publication or changes your source checkout.

`--allow-followups` permits at most the saved `--max-issues` total issues, within
the union of originally authorized path scopes. Discoveries require evidence and
parent provenance, are deduplicated, and cannot form cycles. A necessary new
prerequisite blocks its dependent until verified. Missing authorization or scope
expansion records a blocking decision for affected dependents; other issues may
continue. To change immutable scope or limits, start a newly authorized run.
Generated definitions and provenance remain in private run state; original
portable definitions remain unchanged. GitHub publication is unavailable.

## Recovery

Status reads private state without calling a provider, modifying it, or inferring
that a crashed tool completed. A manual pause or cancellation survives restarts.
Resume respects the saved model, permission mode, final review, follow-up policy
and attempt limits. The wall-clock limit applies to each explicit run/resume
invocation; total attempts remain bounded across all invocations. Native internal
transport retries are not independently counted; the outer session timeout is
enforced. Required verification commands have their own timeouts (maximum 120
seconds). There is one project controller lock, shared across linked worktrees.

An interrupted launch, implementation, verification or result publication pauses
for inspection. Inspect the thread, recorded lifecycle, diff and verification;
confirm the former worker/tools have stopped before choosing a new attempt:

```sh
harness issues reconcile RUN_ID --issue core --outcome retry \
  --note "Inspected partial edits and thread; prior tools have stopped"
harness issues resume RUN_ID
```

Retry retains the old evidence and starts a replacement thread; ordinary bounded
repair after a failed check continues the same issue thread. A crash before Git
created a worktree can be reconciled with `--outcome reset-worktree` after checking
that the target is absent and unregistered. A created, registered worktree or an
external worktree edit can be inspected with `--outcome accept-tree`. This records
the inspected tree and invalidates affected old results; it never marks an issue
done. Changed brief/definition/context revisions require a new authorization.
Failed issues consume their saved attempt allowance; an exhausted allowance
cannot be increased by repeatedly resuming.

## Authentication and verification boundary

Adapter selection and the capability/evidence matrix are documented in
[issue worker adapters](issues-adapters.md). Use `harness issues adapters` to see
available routes without launching a worker. Codex remains the default; other
routes never silently fall back to it. Included usage only remains required.

Use native `codex login` with ChatGPT authentication; no API key is needed. Harness
queries the effective child account/configuration and requires explicit permission
for included subscription usage. Missing auth, unknown allowance and exhausted
quota pause without an automatic retry, provider/model switch, credit redemption,
purchase or upsell. Reset information is unknown unless reported by Codex. The
worker requires the installed generated App Server protocol capabilities; this
release was validated with Codex 0.166.0. The existing managed adapter's separate
version gate is unchanged.

External MCP servers, plugins, host skills, hooks, delegation, apps, browsing and
remote capabilities are disabled and the effective child configuration is checked.
Native repository execution uses the internal code-mode host. Restricted named
filesystem permissions permit worktree/minimal-runtime access, deny credential
paths and common-Git-directory writes, and disable command network access.
Permission/input requests pause; unattended operation never grants them.

Controller checks use the existing OS sandbox on an exact disposable worktree
snapshot, including dot configuration and ignored regular files. Check writes
are discarded. Shell/agent launch commands, credentials, symlinks, nonregular
files, files over 2 MB, projects over 60 MB/10,000 files, and runtimes outside the
system runtime allowlist are unsupported and fail explicitly. No network
installation occurs. Use available system commands and project tests within this
boundary. Output is bounded to 20,000 bytes; lifecycle evidence to 200 events;
starting context to 60,000 bytes. Common credential patterns and environment-known
secrets are refused before persistence; this is not a universal secret detector.

Verification records bind commands, outcomes and acceptance assessments to the
checked tree. Failed, interrupted, missing or stale checks never unblock a
dependent. Later changes to a completed issue's declared path scope invalidate
its evidence and pause for inspection. Keep scopes concrete and ensure checks
cover each acceptance criterion; worker prose alone is insufficient.

For an opt-in live disposable smoke with fixed limits, use
`python scripts/smoke_issues.py --live --model gpt-6.1-sol --report REPORT.json`.
See [validation evidence](issues-validation.md) for observed results and limits.
