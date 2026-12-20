---
name: todo
description: "Scan the last 7 days of Slack \u2014 DMs, group DMs, and channel messages that mention or address the user \u2014 and curate a prioritized follow-up list: requests others made of them, commitments they made, and questions still awaiting their reply. Tracks done/dismissed items across runs so daily use surfaces only what is new or still open. Use when the user says \"/todo\", \"what do I owe people\", \"what did I commit to\", \"what's on my plate\", \"follow-ups\", \"catch me up on Slack\", or asks what they need to follow up on."
---

# Todo

Turn a week of Slack into a short, honest list of what the user actually owes people.

**Precision over recall.** A list of 40 maybes gets ignored; 8 real items gets acted on.
Every item must trace to a specific message with a permalink.

## Prerequisites

Requires the `claude.ai Slack` MCP connector. If the Slack MCP tools are
absent, stop and tell the user to run `/mcp` and authenticate — do not improvise.

Known constants (re-derive if they ever fail):
- **The user's Slack ID and workspace**: resolve both before searching, don't assume.
  The Slack MCP's `slack_search_public_and_private` tool description states the acting
  user's ID; otherwise look them up by name with `slack_search_users`.
- Permalinks are `https://<workspace>.slack.com/archives/<CHANNEL_ID>/p<ts-without-dot>`.

## Workflow

1. **Set the window.** `env ${TODO_TZ:+TZ="$TODO_TZ"} date -d '7 days ago' +%F` and `+%s`
   (`TODO_TZ` is an optional IANA zone; unset means the machine's local time).
   Never guess the date. Pass the epoch to the `after` parameter (inclusive) rather
   than the `after:` query modifier — it is unambiguous.

2. **Sweep.** Run the search matrix in [SEARCHES.md](SEARCHES.md). Use
   `response_format: concise`, `include_context: false`, `max_context_length: 200`
   on every sweep — pasted stack traces and logs are common and will blow up context.
   Collect hits as *candidates*, not items.

3. **Verify each candidate before believing it.** This is the step that makes the
   list trustworthy, and the step it is tempting to skip. A search hit only proves
   someone said something — not that it is still open. For each candidate, read the
   surrounding thread (`slack_read_thread` with its `message_ts`, or
   `slack_read_channel` around it) and drop it if:
   - the user already answered it substantively;
   - someone else picked it up ("I've got this", "taking it");
   - the ask resolved itself ("nvm, figured it out", "all set", "thanks, working now");
   - it is a bot, alert, CI notification, or automated digest;
   - it is social ("lunch?"), FYI with no ask, or a thread they were merely CC'd into.

   Batch these reads — verify only candidates that survived the first pass, and
   read each distinct thread once.

4. **Classify** survivors into exactly one bucket:
   - **Owed to someone** — an explicit request of them, still unanswered.
   - **Committed** — *they* said they would do it ("I'll", "let me", "on it", "will do").
   - **Awaiting their decision** — approval, review, or a call only they can make.
   - **Unanswered question** — directed at them, never replied to.

5. **Filter through state** so repeat runs stay quiet:
   ```bash
   echo "$CANDIDATES_JSON" | python3 <this-skill-dir>/scripts/todo_state.py filter
   ```
   Input and output are JSON arrays; each object needs a `key` of
   `<channel_id>:<message_ts>`. The script drops anything already marked done or
   dismissed and annotates survivors with `first_seen` and `days_open`.

6. **Report** — see [OUTPUT.md](OUTPUT.md) for the exact format. Terminal first,
   then write `~/todo/YYYY-MM-DD.md` (local date, create the dir if missing).

7. **Offer to close the loop.** After presenting, remind the user they can say
   "done with 3" or "dismiss 5". Record it:
   ```bash
   python3 <this-skill-dir>/scripts/todo_state.py mark "C123:1700000000.000100" done
   ```

## Rules

- **Never invent an item.** Every entry quotes real text and carries a real permalink.
- **Never send, react, or post to Slack.** This skill is read-only. Writing to Slack
  is a separate, explicit request.
- **Say when the sweep was thin.** If searches returned little, report that plainly
  rather than padding the list to look productive.
- **Aging is signal.** Surface `days_open` — a 6-day-old unanswered ask outranks a
  fresh one.
- **Respect the blast radius of what you read.** DM content is private; quote only
  the fragment needed to make the item actionable, never a whole conversation.
