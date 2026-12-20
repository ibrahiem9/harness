#!/usr/bin/env bash
# Inject CURRENT.md so a fresh session can resume without reading a compacted transcript.
. "$(dirname "$0")/../lib/common.sh"
. "$(dirname "$0")/../lib/handoff.sh"
hk_read_input
CWD="$(handoff_cwd)"
CTX="$(handoff_inject "$CWD" || true)"
[ -n "$CTX" ] || exit 0
hk_emit_context SessionStart \
  "Resuming from session handoff $(handoff_dir "$CWD")/CURRENT.md" \
  "$CTX"
