# Verifying an implementation

The rule: **run the repo's own checks, not your proxy for them.** Open
`.github/workflows/*.yml`, list every tool each job actually invokes, and run those exact
commands locally. A green local build proves nothing about the lint, scan, or link job you
didn't run — that's one red-CI round-trip per tool you skipped.

## The two self-deceptions

**Self-referential tests.** When the same context writes both the code and its fixtures, "all
N tests pass" proves internal consistency only. For anything that talks to the outside world
— scrapers, API clients, parsers, deploys — do **one real run** before calling it done. If a
live run comes back empty, fetch the real response yourself and grep it for your selectors:
zero hits means the fixture was invented, not that the source drifted.

**Native/platform assumptions.** A green build and green unit tests never prove a binary or
ML runtime works on the target CPU arch, kernel, or base image. Run one real invocation on
the actual platform.

## Reading CI signal

- A job with `continue-on-error: true` makes the **run** conclude `success` while the **job's
  check-run** still shows `failure` — a red row that gates nothing. Neither color tells you
  what the tool found; grep the job log for the actual count.
- The only checks that block are the ones the repo **ruleset** lists
  (`gh api repos/<o>/<r>/rulesets/<id>`). That, not the row colors, answers "am I blocked?"
- A metric query or log search returning nothing is not evidence that nothing happened.
  Widen the window and re-read before concluding.
- A job stuck `queued` with an idle runner pool is often a stale run holding its
  `concurrency` group, not capacity.

## By stack

**Terraform / IaC**
- `terraform validate` (after `init -backend=false`) — `fmt` and pre-commit hooks reparse
  layout and never typecheck. A `${...}` inside a prose `description` passes both and fails
  the plan.
- **Read** the plan; never predict it. Quote real add/change/destroy counts in the PR. An
  ECS task-definition edit is always a replace (1 add + 1 destroy = a revision bump).
- Expect apply-only failures a green plan can't catch: API-side string charsets, provider
  fields where omit ≠ zero (pass `null`), resources validated server-side at create. Watch
  the apply-on-merge.
- Replacing a resource while keeping its name can silently orphan dependents (an IAM role
  replace drops its policy attachments). Re-check live state after apply.

**Kubernetes / Helm**
- `helm template` and `kubectl apply --dry-run=server` before landing.
- A kustomize `configMapGenerator` `files:` list is not a glob — a new migration must be
  added to it or the in-cluster job silently skips it while directory-based tests stay green.
- Prefer explicit `-f`/`--set` over `helm upgrade --reuse-values` (it merges the previous
  release's full computed values and trips strict values schemas).
- Iterating images locally: tag each build uniquely. A re-imported mutable `:latest`/`:local`
  tag often keeps the old image and reruns the stale binary.

**Go / Node / Python**
- Run the CI's exact flags, not your habits — e.g. `-p 1` when packages share one database.
- Tests sharing global state must clear or scope it; per-row unique IDs aren't enough.
- Add a migration's up **and** down files everywhere the deploy enumerates them.

**Docs sites**
- `mkdocs build --strict` does not run markdownlint, gitleaks, or lychee. Run each binary.

## Before you push

- [ ] Every CI tool run locally, by its real command
- [ ] One real end-to-end run of anything touching an external system
- [ ] Plan / test output captured verbatim for the PR body
- [ ] Live state checked where the change is apply-only
