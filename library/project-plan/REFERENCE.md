# Project Plan — Reference

## Why the gates exist

Every stage is a lossy transformation. Research summarizes a codebase; a PRD summarizes research; issues summarize a PRD. Each step is individually reasonable and the compounded loss is invisible — which is why drift is caught at review time, or not at all.

The gates make loss *detectable* by keeping each intermediate artifact on disk and forcing the next stage to read it rather than work from conversational memory. Conversational memory is the leak.

## Failure modes this pipeline targets

**The laundered objective.** The user asks for A. Research shows A is hard. The PRD proposes B, which is adjacent and easier. Issues implement B beautifully. Nobody notices A never got built. → Caught by stage 6's OBJ mapping check, but *only* because `00-objectives.md` quotes the user verbatim instead of paraphrasing.

**The already-solved requirement.** Weeks of work to build something the tool already does, or that one config key enables. → Caught by stage 1's "report what already exists" mandate. Ask "is this already built?" before "how would we build it?"

**The impossible requirement.** A goal that cannot be met for spec-level reasons — not vendor limitations. Building around it produces an expensive near-miss. → Caught by stage 1's "structurally impossible" mandate. State the constraint, then design *for* it rather than against it. Often the constraint is load-bearing and worth preserving.

**The confident hallucination.** An agent reports a function, flag, or file that doesn't exist. Everything downstream inherits the error. → Caught by the `file:line` requirement plus explicit permission to say "not found." Agents speculate when they think "I couldn't find it" is a failure.

**The individually-sensible issue set.** Fifteen well-formed issues that collectively answer a different question. → Caught by the traceability matrix. If you can't fill a row, that issue has no parent.

## Artifact layout

```
plans/<slug>/
├── 00-objectives.md      append-only; verbatim quote + OBJ-1..N + locked decisions
├── 01-research.md        findings w/ file:line + "changes the shape of the ask"
├── 02-prd-v1.md          REQ-1..N numbered
├── 03-grill.md           Q / A / reversals
├── 04-prd-v2.md          submitted as the tracker issue (GitHub or Linear)
├── 05-issues.md          traceability matrix + created issue ids
└── 06-verification.md    mechanical check results + targeted grill outcomes
```

## Writing `00-objectives.md`

```md
# Objectives

## Original request (verbatim, <date>)

> I want a small app where my team can book the shared meeting rooms.
> It should work on phones, and I don't want another login to remember...
> [full quote, including hedges and asides]

## Extracted objectives

- **OBJ-1** — Book, change, and cancel room reservations
- **OBJ-2** — Usable on mobile browsers
- **OBJ-3** — Sign in with the existing company single sign-on
- **OBJ-4** — Show today's availability at a glance
- **OBJ-5** — Calendar integration, explicitly later scope

## Locked decisions

| Decision | Choice | Reasoning |
|---|---|---|
| ... | ... | ... |

## Amendments

_(dated; never edit the quote above)_
```

Note how OBJ-5 preserves "later scope" — the user's own scoping is part of the objective. Dropping that qualifier turns a deferred item into either an unmet objective or an over-built one.

## Sizing the research stage

| Scope | Explore agents |
|---|---|
| Single known subsystem, paths given | 1 |
| Uncertain scope, one codebase | 2 |
| Several subsystems or an unfamiliar tool | 3 (max) |

More than three produces overlapping reports you then have to reconcile. Give each agent a disjoint area and a numbered question list; ask for concise answers with citations, not narrative.

Include web research when the project involves third-party tooling — the codebase can tell you what's wired up, not what the alternatives cost or whether a constraint is fundamental.

## Interaction budget

Stages 3, 5, and 6 need the user. The rest should not.

- **Stage 3 (grill)** — the big one. Genuine open questions only; anything answerable by reading code should be read, per `grill-me`'s own rule.
- **Stage 5 (to-issues)** — quizzing on granularity and dependencies is built into that skill.
- **Stage 6** — targeted only. A full per-issue interrogation trains the user to rubber-stamp, which defeats the check.

If a stage would ask more than ~5 questions, some of them are research.

## Resuming

The artifacts are the state. To resume, list `plans/<slug>/`, find the highest-numbered file, and continue from the next stage. Nothing needs to be held in context between sessions — which is the point.
