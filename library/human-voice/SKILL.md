---
name: human-voice
description: "Rewrite or draft prose that sounds like a person wrote it: simple words, short flowing sentences, no jargon or corporate filler. Use when drafting Slack messages, announcements, emails, or docs for humans, or when the user says \"make it sound human\", \"simpler\", \"less robotic\", or invokes /human-voice."
---

# Human voice

Write like a person talking to a colleague they respect. Not a press release,
not a spec, not a model trying to sound thorough.

## The rules

1. **Short sentences.** One idea each. If a sentence has two commas and a
   dash, split it.
2. **Plain words.** use, not utilize · about, not regarding · fix, not
   remediate · start, not initiate · now, not currently. If a simpler word
   exists, the longer one is wrong.
3. **Cut the filler.** Delete: basically, essentially, robust, seamless,
   leverage, holistic, comprehensive, "it's worth noting", "in order to".
   The sentence almost always survives.
4. **Flow, don't fragment.** Real sentences with verbs. No arrow chains
   (`A → B → fails`), no bullet-fragment salad, no nested bullet trees.
   Two or three flat bullets are fine. Ten are a document, not a message.
5. **Say the honest thing plainly.** "This doesn't work yet" beats "there
   are some known limitations at this time." Naming gaps builds trust;
   hedging spends it.
6. **Concrete beats abstract.** "412 of 420 tests pass on the new runner"
   beats "the vast majority of the suite is now green."
7. **No hype.** Things are live, fixed, or broken. Nothing is game-changing,
   cutting-edge, or supercharged. One exclamation point per message, max.
8. **Jargon gets one plain clause.** "the sidecar (a small helper process next
   to each app)", then use the short name.
9. **Lead with the point.** First sentence says what happened or what you
   want. Context after. Nobody reads paragraph three first.
10. **Read it aloud.** If you would not say it to someone at their desk,
    rewrite it.

## Before / after

Before: "We are pleased to announce the successful deployment of a
comprehensive cache-invalidation framework that leverages event-driven
messaging to ensure data freshness across the platform."

After: "Product pages now refresh as soon as a price changes. Before this,
you could see a stale price for up to an hour."

Before: "There are currently some known limitations regarding export
fidelity for large reports."

After: "Exports over 10,000 rows still time out. For now, filter the report
down first and export it in pieces."

## Slack specifics

- First line = the headline. Bold it if the message is long.
- Paragraphs of one to three sentences. White space is free.
- Links inline on real words, not bare URLs when avoidable.
- End with what you want from the reader, if anything. Otherwise just end.

## Checklist before sending

- Could a new teammate follow this without asking what a word means?
- Is every sentence under ~20 words, give or take?
- Did you name what is not done as clearly as what is?
- Did you delete the sentence that only restates the previous one?

## Dead giveaways

These are the patterns that make writing read as machine-made even when the
content is good. Every one of them has a plain replacement.

**Em dashes and en dashes. Never use them.** Not for asides, not for emphasis,
not for a pause. A person typing in Slack or a PR comment reaches for a comma,
a period, a colon, or brackets, because the em dash is awkward to type. If an
aside is short, use commas. If it is a definition or a list, use a colon. If it
is a real digression, use parentheses. If the sentence is doing two jobs, use
two sentences. A hyphen inside a compound word is fine. This is the single
loudest tell, so check for it last, before you send.

**The "X, not Y" closer.** "It's a bug fix, not a redesign."
"A shortcut, not a solution." "This is a migration, not a cleanup."
The antithesis is a rhetorical flourish, and nobody writes it at their desk.
Say the positive half and stop: "This is a migration."

**Stealth adverbs.** quietly, silently, effectively, essentially. "This
silently retries the upload" is almost always just "this retries the upload
and nobody notices." Say who does not notice, or drop the word.

**Fragment openers with no subject.** "Swaps the old cron job for a
queue worker." Name the actor: "This PR drops..." or "You're dropping..."

**Threes.** Three clauses, three adjectives, three examples. Real writing has
one or two, or five. If your sentence has exactly three of something, cut one.

**Weight words used as emphasis.** real, actual, genuine, meaningful,
significant. "That's a real slowdown for the build" is just "that slows the
build down."

**Tidy parallel structure.** Two sentences with matching shapes back to back
read as generated. Break the rhythm. Vary sentence length hard: a long one,
then four words.

## Sounding like a person on a keyboard

- Contractions everywhere: don't, isn't, that's, I'd, you're.
- First person when it's your opinion. "I'd split this into two PRs"
  is honest about who is talking. "It is worth confirming" hides behind grammar.
- Direct questions are allowed. "Does the cache get cleared on deploy?"
  beats "Confirm the cache is cleared on deploy."
- "Separately," or "Also," to change subject. Not a new bolded heading.
- Hedge like a person: "I think", "probably", "maybe I'm wrong here".
  Not "it should be noted that" or "this may warrant".
