---
name: to-issues
description: Break a plan, spec, or PRD into independently-grabbable issues — GitHub or Linear — using tracer-bullet vertical slices. Use when user wants to convert a plan into issues, create implementation tickets, or break down work into issues.
---

# To Issues

Break a plan into independently-grabbable issues using vertical slices (tracer bullets).
Issues land in **GitHub or Linear** — see step 4b.

## Process

### 1. Gather context

Work from whatever is already in the conversation context. If the user passes a GitHub issue number or URL as an argument, fetch it with `gh issue view <number>` (with comments).

### 2. Explore the codebase (optional)

If you have not already explored the codebase, do so to understand the current state of the code.

### 3. Draft vertical slices

Break the plan into **tracer bullet** issues. Each issue is a thin vertical slice that cuts through ALL integration layers end-to-end, NOT a horizontal slice of one layer.

Slices may be 'HITL' or 'AFK'. HITL slices require human interaction, such as an architectural decision or a design review. AFK slices can be implemented and merged without human interaction. Prefer AFK over HITL where possible.

<vertical-slice-rules>
- Each slice delivers a narrow but COMPLETE path through every layer (schema, API, UI, tests)
- A completed slice is demoable or verifiable on its own
- Prefer many thin slices over few thick ones
</vertical-slice-rules>

### 4. Quiz the user

Present the proposed breakdown as a numbered list. For each slice, show:

- **Title**: short descriptive name
- **Type**: HITL / AFK
- **Blocked by**: which other slices (if any) must complete first
- **User stories covered**: which user stories this addresses (if the source material has them)

Ask the user:

- Does the granularity feel right? (too coarse / too fine)
- Are the dependency relationships correct?
- Should any slices be merged or split further?
- Are the correct slices marked as HITL and AFK?

Iterate until the user approves the breakdown.

### 4b. Choose the tracker

Ask **once**, before creating anything — unless the caller already specified it (a parent skill
may pass it through, or the user may have named a repo or a Linear team in their request):

- **GitHub** — issues on a specific repo. Right when the work is one repo you own, and the
  issues want to sit next to the code and the PRs.
- **Linear** — issues on a team (e.g. a `PROJ-` key prefix). Right when the work spans repos, when
  some of it lands in a repo you do **not** own, or when the project already has Linear issues
  to relate to.

Resolve a named prefix to a team with the Linear MCP `list_teams` tool rather than guessing; the
prefix and the team name are usually not the same string.

Do not create the same issue set in both. Pick one home and, if the other tracker has a
related item, cross-link it.

### 5. Create the issues

Create in **dependency order** (blockers first) so you can reference real identifiers.

#### 5a. GitHub

For each approved slice, `gh issue create` with the template below.

#### 5b. Linear

For each approved slice, the Linear MCP `save_issue` tool with `title`, `team`, and `description`
(the template below, minus the Parent and Blocked-by sections).

Linear has **first-class relations — use the fields, not prose**:

- `parentId` — the parent issue, instead of a `## Parent` section
- `blockedBy` / `blocks` — real dependency edges, instead of a `## Blocked by` section
- `relatedTo` — for the source PRD issue or a sibling tracker item
- `assignee` — accepts an email; confirm the right address, a wrong one silently unassigns
- `links` — attach the source PRD / design doc URL

Keeping dependencies as structured relations is the point of choosing Linear. Writing them as
text there loses the graph.

On GitHub the template's Parent and Blocked-by sections are prose because that is all GitHub
has. On Linear, drop both sections and set the fields instead.

<issue-template>
## Parent

#<parent-issue-number> (if the source was a GitHub issue, otherwise omit this section)

## What to build

A concise description of this vertical slice. Describe the end-to-end behavior, not layer-by-layer implementation.

## Acceptance criteria

- [ ] Criterion 1
- [ ] Criterion 2
- [ ] Criterion 3

## Blocked by

- Blocked by #<issue-number> (if any)

Or "None - can start immediately" if no blockers.

</issue-template>

Do NOT close or modify any parent issue.
