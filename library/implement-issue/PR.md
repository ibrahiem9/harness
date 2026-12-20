# Opening the PR

## Match the repo, not your habits

Read `git log --oneline -20` and the last few merged PRs before writing anything. Branch
naming, commit subject style, PR template, whether reviewers are auto-assigned, whether an AI
disclaimer is expected on agent-authored content — all of it comes from the repo.

In a shared checkout, push the **ref** and create the PR against it:

```bash
git push -u origin <branch>
gh pr create --head <branch> --title "..." --body-file <file>
```

Commit and push only when asked, and never straight
to the default branch.

## Body

```markdown
Closes #<n>

## What changed
<Two or three sentences. The behavior, not the diff.>

## Acceptance criteria
- [x] <AC 1 from the brief> — <how it was verified>
- [x] <AC 2> — <how it was verified>

## Verification
<Real, pasted output: test summary, `terraform plan` counts, the live request/response,
the log line proving the new code path ran. Not a description of what you would expect.>

## Out of scope
<Anything in the issue you deliberately did not do, and why. Adjacent problems found,
with the follow-up issue number if you filed one.>

## Blast radius
<What this touches in production. For IaC: the real plan counts and what the
add/destroy pair actually means. Omit for pure-code changes.>
```

## Rules for the body

- **Quote, don't predict.** Every number and status in the body must come from output you
  read. Predicting a plan and being wrong makes a reviewer check your work against fiction.
- If you correct a claim after posting, edit the body with an explicit `corrected:` note
  rather than silently rewriting it.
- State assumptions you made on ambiguous ACs, so the reviewer can overrule them cheaply.
- Don't claim a check passed because the row is green — see
  [VERIFY.md](VERIFY.md#reading-ci-signal).
- If a workflow file changed, note that some actions refuse to run until the change is on the
  default branch, so this PR's own run may not exercise it.

## After merge

- Watch the post-merge / apply job, not just the PR checks. Apply-only failures land here.
- Verify against the live system — query the cloud, the cluster, the endpoint. The repo state
  is not evidence that the deploy took.
- Update the issue: what shipped, the verification, and links to any follow-ups filed. For
  Linear, move the issue and note the PR.
- Record the work in your log or tracker if it was substantial.
