#!/usr/bin/env bash
# Claude Code + Cursor CLI status line. Also stamps the 75% handoff flag.
. "$(dirname "$0")/lib/common.sh"
. "$(dirname "$0")/lib/handoff.sh"
hk_read_input
CWD="$(handoff_cwd)"
PCT="$(handoff_pct)"
MODEL="$(hk_field '.model.display_name // .model.id // empty')"
if [ "${HARNESS_CONTEXT_BUDGET_ENABLED:-0}" = 1 ]; then
  handoff_touch_over "$CWD" "$PCT" || true
fi
MARK=""
if [ "${HARNESS_CONTEXT_BUDGET_ENABLED:-0}" = 1 ] && [ -n "$PCT" ] && awk -v p="$PCT" -v t="$HARNESS_HANDOFF_PCT" 'BEGIN { exit !(p+0 >= t+0) }'; then
  MARK=" HANDOFF"
fi
if [ -n "$PCT" ]; then
  printf '[%s] %s%% context%s\n' "${MODEL:-model}" "$PCT" "$MARK"
else
  printf '[%s]\n' "${MODEL:-model}"
fi
