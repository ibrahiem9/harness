#!/usr/bin/env bash
# Optional context-budget policy; disabled unless configured.
[ "${HARNESS_CONTEXT_BUDGET_ENABLED:-0}" = 1 ] || exit 0
. "$(dirname "$0")/lib/common.sh"
. "$(dirname "$0")/lib/handoff.sh"
hk_read_input
EVENT="$(hk_field .hook_event_name)"
[ -n "$EVENT" ] || EVENT="$(hk_field .event)"
if [ -z "$EVENT" ]; then
  if [ -n "$(hk_field .context_usage_percent)" ]; then EVENT=preCompact
  elif [ -n "$(hk_field .status)" ]; then EVENT=stop
  elif [ -n "$(hk_field .tool_name)" ]; then EVENT=postToolUse
  fi
fi
CWD="$(handoff_cwd)"
DIR="$(handoff_dir "$CWD")"
handoff_touch_over "$CWD" || true

NAG="Context is at ≥${HARNESS_HANDOFF_PCT}%. Do not compact. Write a session handoff now (\`harness handoff write\` with Goal / Done / Remaining / Next action / Paths on stdin), then STOP and ask the user to start a fresh session in this directory. Do not keep working in this session."

emit_nag() {
  jq -cn --arg msg "$NAG" --arg ev "$EVENT" \
    '{followup_message:$msg, decision:"block", reason:$msg, systemMessage:$msg,
      additional_context:$msg, hookSpecificOutput:{hookEventName:$ev, additionalContext:$msg}}'
}

case "$EVENT" in
  PreCompact|preCompact)
    if [ ! -f "$DIR/CURRENT.md" ]; then
      handoff_write "$CWD" "$(handoff_snapshot_body "$CWD")" >/dev/null
    fi
    if [ "$EVENT" = PreCompact ]; then
      jq -cn --arg r "Compaction is disabled. Handoff is at $(handoff_dir "$CWD")/CURRENT.md. Start a fresh session; do not compact." \
        '{decision:"block", reason:$r, systemMessage:$r}'
      exit 2
    fi
    jq -cn --arg m "Cursor cannot block compaction. Handoff is at $(handoff_dir "$CWD")/CURRENT.md — start a fresh session instead of continuing this compacted one." \
      '{user_message:$m}'
    ;;
  Stop|stop)
    [ "$(hk_field .status)" = aborted ] && exit 0
    if handoff_needs_write "$DIR" && ! handoff_flag "$DIR" .stop-nagged; then
      handoff_mark "$DIR" .stop-nagged
      emit_nag
    fi
    ;;
  PostToolUse|postToolUse)
    if handoff_needs_write "$DIR" && ! handoff_flag "$DIR" .nagged; then
      handoff_mark "$DIR" .nagged
      emit_nag
    fi
    ;;
esac
exit 0
