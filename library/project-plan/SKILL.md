---
name: project-plan
description: Run a disciplined 6-stage project pipeline — research, PRD, grill, PRD v2, filed issues (GitHub or Linear), per-issue grill — where each stage is gated on the previous stage's artifact and every issue traces back to the user's original words. Use when the user wants to take a substantial project from idea through research to filed issues, says "project-plan", or asks to plan something end-to-end rather than start coding.
---

# Project Plan

A pipeline for projects big enough that the risk isn't bad execution — it's **drift**. Each stage transforms the last, and after five transformations the issues can be individually sensible while collectively answering a question nobody asked. The gates and the objectives file exist to prevent exactly that.

## Quick start

```
/project-plan <what the user wants to build>
```

Creates `./plans/<slug>/`, then walks stages 0 → 6, stopping for the user at 3, 5, and 6.

## The pipeline

| # | Stage | Skill | Input (gate) | Output |
|---|---|---|---|---|
| 0 | Capture objectives | — | the user's message | `00-objectives.md` |
| 1 | Research | `Explore` agents | `00-objectives.md` | `01-research.md` |
| 2 | PRD v1 | `to-prd` | `01-research.md` | `02-prd-v1.md` |
| 3 | Grill | `grill-me` | `02-prd-v1.md` | `03-grill.md` |
| 4 | PRD v2 | `to-prd` | `03-grill.md` | `04-prd-v2.md` → tracker issue |
| 5 | Issues | `to-issues` | `04-prd-v2.md` | `05-issues.md` + tracker issues |
| 6 | Per-issue grill | `grill-me` | `05-issues.md` + `00-objectives.md` | `06-verification.md` |

**Gate rule:** never start stage N without reading stage N−1's file. If it's missing, the stage didn't happen — go do it. Never reconstruct a missing artifact from memory.

## Stage 0 — Capture objectives (do not skip)

Write `00-objectives.md` **before any research**, containing:

1. The user's original request **quoted verbatim**. Not summarized. Not cleaned up. Their words, including the rambling and hedged parts — "idk if this is feasible" is signal about confidence, and it's gone the moment you paraphrase.
2. A numbered list `OBJ-1..N` of distinct goals extracted from that quote.
3. Any decisions the user has already locked, with the reasoning.
4. **The tracker** — GitHub (which repo) or Linear (which team). Ask at stage 0 if it isn't
   obvious; it costs one question here and saves re-filing later. Default to **Linear** when
   the work spans repos or any of it lands in a repo the user does not own — filing issues on
   someone else's repo presumes a decision that isn't yours. Default to **GitHub** when it is
   one repo the user owns. Record the choice here and pass it to stages 4 and 5.

This file is **append-only**. If the user changes their mind later, add a dated amendment; never edit the original quote. Stage 6 checks the issues against *this* file, and it only works if it hasn't been laundered through the same drift it's meant to detect.

## Stage 1 — Research

Launch parallel `Explore` agents (max 3, each with a distinct area). Demand of each:

- **Ground truth with `file:line`.** A claim without a citation is a guess.
- **"Not found" over speculation.** Explicitly instruct agents to say so.
- **Report what already exists.** The highest-value research finding is that something the user asked for is already built, or is one config key away. Check this before designing anything.
- **Report what is structurally impossible**, and why — spec-level constraints beat vendor comparisons.

Write `01-research.md` with findings, citations, and a short **"this changes the shape of the ask"** section. If research contradicts an objective's premise, say so plainly here rather than silently designing around it.

## Stages 2–4 — PRD

Run `to-prd` → `02-prd-v1.md`. Number every requirement (`REQ-1..N`) so issues can cite them.

Run `grill-me` against v1. Capture every question, the user's answer, and any reversal in `03-grill.md`.

Fold the grill into `04-prd-v2.md` and submit that as the tracker issue — **v2, not v1**. Note in the body which requirements changed and why. Use the tracker chosen at stage 0; on Linear this is the parent the stage-5 issues hang off via `parentId`.

## Stage 5 — Issues

Run `to-issues` against v2. Additionally write `05-issues.md` containing the **traceability matrix**:

```
| Issue | Title | REQ covered | OBJ served |
|-------|-------|-------------|------------|
| #12   | ...   | REQ-3, REQ-4| OBJ-1      |
```

## Stage 6 — Verify against the original ask

Mechanical check first — no user time:

- [ ] Every `OBJ-n` maps to ≥1 issue. **An unmapped objective is the failure this pipeline exists to catch.**
- [ ] Every issue maps to ≥1 `REQ-n`, and every `REQ-n` to ≥1 objective.
- [ ] No issue introduces scope absent from `00-objectives.md` and unjustified by `01-research.md`.
- [ ] Each issue is independently verifiable (re-read its acceptance criteria alone).

Then run `grill-me` **only on issues that failed a check or involve genuine judgment**. Grilling all N issues one question at a time exhausts the user and buries the real problems. Record outcomes in `06-verification.md`.

See [REFERENCE.md](REFERENCE.md) for failure modes and worked examples.
