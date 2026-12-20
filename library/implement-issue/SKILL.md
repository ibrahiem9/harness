---
name: implement-issue
description: Implement a filed GitHub or Linear issue end to end — read the issue as a contract, isolate in a worktree, locate the real code, build it with TDD, verify against the repo's own CI tools, and open a PR that quotes real output. Use when the user says "implement issue N", "work on #N", "pick up PROJ-123", "take this ticket", "/implement-issue", or hands over an issue URL and expects shipped code rather than a plan.
---

# Implement Issue

Turns a filed issue into a merged change. The upstream skills (`triage-issue`, `to-issues`,
`github-triage`, `project-plan`) produce the issue; this one consumes it.

## Quick start

```
/implement-issue 42            # issue in the current repo
/implement-issue <url>         # any repo, incl. Linear (PROJ-123)
```

## Workflow

### 1. Load the contract

`gh issue view <n> --comments` (Linear: the Linear MCP `get_issue` tool). If an **Agent Brief**
comment exists, *that* is the specification — the body and discussion are context only.
Never reconstruct a brief from memory; if it's missing, the issue isn't ready — say so and
ask whether to proceed from the body alone.

### 2. Respect the repo

Read the repo's own agent instructions before touching anything: auto-loaded `CLAUDE.md`,
plus `AGENTS.md`, `AGENT.md`, `.cursorrules`, `.github/copilot-instructions.md`, and any
contributors/agents section in `CONTRIBUTING.md`. Repo guidance beats global preference on
*how to work here*; note the override in one line.

### 3. Isolate

In a **shared checkout** (a clone several concurrent sessions share — one
working copy), use `EnterWorktree` with a name derived from the issue. Otherwise a branch is
fine. Never `git checkout` in a shared tree: it yanks the tree out from under another
session. To publish, push the **ref** (`git push -u origin <branch>`) — that needs no
checkout.

### 4. Locate the real code

Briefs deliberately carry no file paths. Dispatch an `Explore` agent for the entry points,
the code path, existing tests, and adjacent patterns that already do this correctly. Read
`git log` on the files it names.

### 5. Restate the acceptance criteria

Write the ACs out as a checklist before coding. If two readings of an AC lead to materially
different work, ask **one** question. Otherwise pick the reading a careful colleague would,
state the assumption, and keep going.

### 6. Implement

Follow the `tdd` skill: one vertical slice at a time, RED → GREEN → next. Never write all
the tests then all the code. Tests assert observable behavior through public interfaces, so
they survive the refactor that follows.

Stay inside the brief's scope. If you find a real adjacent problem, note it for a follow-up
issue — don't fold it in.

### 7. Verify for real

Green local tests are not a green pipeline, and a fixture you wrote yourself proves only
that it agrees with the parser you wrote yourself. See **[VERIFY.md](VERIFY.md)** — run the
repo's actual CI tools, and do at least one real end-to-end run of anything that touches the
outside world.

### 8. Review, then PR

`/code-review` your own diff first (and an infrastructure reviewer for IaC, if you have one). Then open the PR per
**[PR.md](PR.md)**: quote real command output, name what you left out, and never predict a
plan you haven't read.

### 9. Watch the merge

Many failures are apply-only — a green PR check never proves the apply will succeed. Watch
the post-merge job, and verify the outcome against the live system (the cloud, the cluster,
the endpoint), not against the repo.

## Report

Close out with: what shipped, the verification you actually ran (with output), anything in
scope you did **not** do and why, and follow-ups worth filing. "Done" means done and
verified — if a step was skipped, say which.
