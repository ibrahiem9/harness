#!/usr/bin/env bash
# Translate Cursor's workspace and context schema; reuse the existing hooks.
set -euo pipefail
. "$(dirname "$0")/lib/common.sh"
INPUT="$(cat)"
INPUT="$(printf '%s' "$INPUT" | jq --arg cwd "${CURSOR_PROJECT_DIR:-$PWD}" '.cwd = (.workspace_roots[0] // .cwd // $cwd)')"
{
  [ ! -f "$HARNESS_BUILD_DIR/AGENTS.md" ] || jq -n --rawfile context "$HARNESS_BUILD_DIR/AGENTS.md" '{hookSpecificOutput:{additionalContext:$context}}'
  for hook in memsync memory-pointer handoff-pointer chat-session; do
    printf '%s' "$INPUT" | bash "$HARNESS_RESOURCE_DIR/hooks/session-start/$hook.sh"
  done
} | jq -s '{additional_context: [.[].hookSpecificOutput.additionalContext // empty] | join("\n\n")}'
