#!/usr/bin/env python3
"""State tracker for the `todo` skill.

Remembers which Slack-derived follow-up items have been completed or dismissed so
that repeat runs surface only what is new or still open, and records when each item
was first seen so the report can age it.

State lives at ~/todo/.state.json and is the only thing this script writes.

Usage:
  todo_state.py filter                 # stdin: JSON array of candidates -> stdout: open ones
  todo_state.py mark KEY STATUS [-n NOTE]
  todo_state.py list [--status STATUS]
  todo_state.py prune [--days N]

A candidate is an object with at least {"key": "<channel_id>:<message_ts>"}.
Any other fields are passed through untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

STATE_PATH = Path(os.environ.get("TODO_STATE", Path.home() / "todo" / ".state.json"))
STATUSES = ("open", "done", "dismissed")
CLOSED = ("done", "dismissed")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load() -> dict:
    if not STATE_PATH.exists():
        return {"version": 1, "items": {}}
    try:
        data = json.loads(STATE_PATH.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        # A corrupt state file must not silently wipe history or crash the run.
        backup = STATE_PATH.with_suffix(".json.corrupt")
        try:
            STATE_PATH.replace(backup)
            print(f"warning: unreadable state file moved to {backup} ({exc})", file=sys.stderr)
        except OSError:
            print(f"warning: unreadable state file at {STATE_PATH} ({exc})", file=sys.stderr)
        return {"version": 1, "items": {}}
    data.setdefault("items", {})
    return data


def save(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write: a half-written state file would lose every done/dismissed mark.
    fd, tmp = tempfile.mkstemp(dir=STATE_PATH.parent, prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, STATE_PATH)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def days_since(iso: str) -> int:
    try:
        seen = datetime.fromisoformat(iso)
    except ValueError:
        return 0
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - seen).days)


def cmd_filter(_args: argparse.Namespace) -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        print("[]")
        return 0
    try:
        candidates = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"error: stdin is not valid JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(candidates, list):
        print("error: expected a JSON array of candidates", file=sys.stderr)
        return 2

    state = load()
    items = state["items"]
    out, suppressed = [], 0

    for cand in candidates:
        if not isinstance(cand, dict) or "key" not in cand:
            print(f"error: candidate missing 'key': {cand!r}", file=sys.stderr)
            return 2
        key = str(cand["key"])
        rec = items.get(key)

        if rec and rec.get("status") in CLOSED:
            suppressed += 1
            continue

        if rec is None:
            rec = {"status": "open", "first_seen": now(), "runs_seen": 0}
            items[key] = rec
        rec["runs_seen"] = rec.get("runs_seen", 0) + 1
        rec["last_seen"] = now()
        if cand.get("title"):
            rec["title"] = cand["title"]

        enriched = dict(cand)
        enriched["first_seen"] = rec["first_seen"]
        enriched["days_open"] = days_since(rec["first_seen"])
        enriched["is_new"] = rec["runs_seen"] == 1
        out.append(enriched)

    save(state)
    print(json.dumps(out, indent=2))
    print(
        f"filtered: {len(out)} open, {suppressed} suppressed (done/dismissed)",
        file=sys.stderr,
    )
    return 0


def cmd_mark(args: argparse.Namespace) -> int:
    if args.status not in STATUSES:
        print(f"error: status must be one of {', '.join(STATUSES)}", file=sys.stderr)
        return 2
    state = load()
    rec = state["items"].setdefault(
        args.key, {"status": "open", "first_seen": now(), "runs_seen": 0}
    )
    rec["status"] = args.status
    rec["updated"] = now()
    if args.note:
        rec["note"] = args.note
    save(state)
    print(f"{args.key} -> {args.status}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    items = load()["items"]
    rows = [
        (k, v) for k, v in items.items() if not args.status or v.get("status") == args.status
    ]
    if not rows:
        print("(no tracked items)")
        return 0
    for key, rec in sorted(rows, key=lambda kv: kv[1].get("first_seen", "")):
        title = rec.get("title", "")
        age = days_since(rec.get("first_seen", ""))
        print(f"{rec.get('status', '?'):<9} {age:>3}d  {key}  {title}")
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    state = load()
    items = state["items"]
    doomed = [
        k
        for k, v in items.items()
        if v.get("status") in CLOSED and days_since(v.get("updated", v.get("first_seen", ""))) > args.days
    ]
    for k in doomed:
        del items[k]
    save(state)
    print(f"pruned {len(doomed)} closed item(s) older than {args.days} days")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("filter", help="drop done/dismissed candidates read from stdin").set_defaults(fn=cmd_filter)

    p_mark = sub.add_parser("mark", help="set an item's status")
    p_mark.add_argument("key")
    p_mark.add_argument("status", choices=STATUSES)
    p_mark.add_argument("-n", "--note")
    p_mark.set_defaults(fn=cmd_mark)

    p_list = sub.add_parser("list", help="show tracked items")
    p_list.add_argument("--status", choices=STATUSES)
    p_list.set_defaults(fn=cmd_list)

    p_prune = sub.add_parser("prune", help="forget old closed items")
    p_prune.add_argument("--days", type=int, default=90)
    p_prune.set_defaults(fn=cmd_prune)

    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
