# Output format

Two destinations, same content: the terminal first, then `~/todo/YYYY-MM-DD.md`
(local date via `env ${TODO_TZ:+TZ="$TODO_TZ"} date +%F`; create `~/todo/` if missing).

Number items continuously across all sections so the user can say "done with 3".

## Shape

```markdown
# Follow-ups — <Weekday>, <Month DD, YYYY>
_Swept <YYYY-MM-DD> → <YYYY-MM-DD> · N open · M new since last run_

## Owed to someone
1. **Robin — nightly build failing** · 1d · [#dm](permalink)
   Sent a `403 Forbidden` trace from the `publish-docs` job; asked nothing
   explicitly but is clearly stuck.
   → Next: check whether the job's deploy token expired.

## Committed
2. **Sam — schedule the design review** · 1d · [#team-channel](permalink)
   You said "I'll send a few times tomorrow." No times sent yet.

## Awaiting your decision

## Unanswered questions
3. **Jordan — "is the fix in staging yet?"** · 1d · [group DM](permalink)
```

## Rules for each line

- **Bold title** = who + the thing, short enough to scan in one pass.
- **Age** = `days_open` from the state script. Mark anything ≥4 days `⚠`.
- **Link** = the real permalink from a detailed search result. Never fabricate one.
- **Body** = one or two lines of real quoted context. Enough to act without opening Slack.
- **→ Next** = the concrete next action, only where it is genuinely obvious. Omit
  rather than invent one.

## Ordering

Within each section, oldest first — age is the strongest signal that something is
slipping. Drop empty sections from the output entirely rather than printing
"(none)" four times.

## Footer

Close with the honest state of the sweep:

```
Swept: 23 searches · 61 hits · 44 dropped in triage · 8 already done/dismissed · 9 open
Say "done with N" or "dismiss N" to keep the list quiet on the next run.
```

If the short path was taken (A1–A3 + B1–B5 only), say so here explicitly so a thin
list is not mistaken for a quiet week.
