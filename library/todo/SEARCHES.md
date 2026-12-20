# Search matrix

All searches use `mcp__claude_ai_Slack__slack_search_public_and_private` with:

```
after: <epoch from env ${TODO_TZ:+TZ="$TODO_TZ"} date -d '7 days ago' +%s>
include_context: false
max_context_length: 200
response_format: "concise"
limit: 20
```

Switch to `response_format: "detailed"` only when you need the permalink and
`message_ts` for a candidate that already survived triage — detailed responses are
several times larger.

`UID` = the user's own Slack member ID. Resolve it before running any of these — the
`slack_search_public_and_private` tool description states the acting user's ID, or look
them up by name with `slack_search_users`. Every query below is useless against the
wrong ID.

## A. Directed at them

| # | `query` | `channel_types` | Catches |
|---|---------|-----------------|---------|
| A1 | `to:<@UID>` | *(default: all)* | Messages explicitly addressed to them |
| A2 | `<@UID>` | `public_channel,private_channel` | Channel @-mentions |
| A3 | `?` | `im,mpim` | Question-bearing DM + group-DM traffic |

A3 is the DM sweep. A bare `?` is verified to return recent question-bearing DMs,
which is most of what matters there. Follow it with the section D semantic queries
scoped to `im,mpim` to catch asks phrased without a question mark, when the
workspace has semantic search enabled.

## B. Commitments they made

`from:<@UID>` plus one phrase per search. Slack normalizes curly and straight
apostrophes, so `"I'll"` also matches `I’ll` — do not run both.

| # | `query` |
|---|---------|
| B1 | `from:<@UID> "I'll"` |
| B2 | `from:<@UID> "let me"` |
| B3 | `from:<@UID> "I will"` |
| B4 | `from:<@UID> "on it"` |
| B5 | `from:<@UID> "will do"` |
| B6 | `from:<@UID> "circle back"` |
| B7 | `from:<@UID> "follow up"` |
| B8 | `from:<@UID> "get back to you"` |
| B9 | `from:<@UID> "looking into"` |
| B10 | `from:<@UID> "take a look"` |

Run B1–B5 always. Add B6–B10 when the user asks for a thorough pass or the first
round came back thin.

**A commitment is only open if nothing followed it.** Check whether they later posted
the result in the same thread — that is the most common false positive in this
whole skill.

## C. Asks of them, by phrasing

Scope to `im,mpim,private_channel,public_channel`, excluding their own messages with
`-from:<@UID>`.

| # | `query` |
|---|---------|
| C1 | `-from:<@UID> to:<@UID> "can you"` |
| C2 | `-from:<@UID> to:<@UID> "could you"` |
| C3 | `-from:<@UID> "any update"` |
| C4 | `-from:<@UID> "any chance"` |
| C5 | `-from:<@UID> "when you get a chance"` |
| C6 | `-from:<@UID> "waiting on"` |
| C7 | `-from:<@UID> "need your"` |
| C8 | `-from:<@UID> "blocked"` |

## D. Semantic backstop

Natural-language queries catch asks that use none of the phrasings above. Run two
or three, scoped to `im,mpim` and then to channels:

- `"requests or questions directed at me that were never answered"`
- `"someone asking me to review, approve, or take a look at something"`
- `"something I promised to do but have not reported back on"`
- `"a decision or approval that is waiting on me"`

Semantic results are broader and noisier — they feed triage, they are never items
on their own.

## Deduplication

Key every hit as `<channel_id>:<message_ts>`. The same message will surface from
several searches; collapse before verification so each thread is read once.

## Cost control

The full matrix is roughly 20–25 searches. If that is too slow for a daily run,
A1–A3 + B1–B5 covers most real items in about 8 searches — say so in the output
when you take the short path, so the user knows the sweep was partial.
