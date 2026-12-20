# Shared helpers for harness hook scripts. Works under Claude Code and Codex (same stdin/stdout contract).
# Source with:  . "$(dirname "$0")/../lib/common.sh"
# Explicit HARNESS_HOME keeps the original all-in-one layout compatible.
if [ -n "${HARNESS_HOME:-}" ]; then
  HARNESS_STATE_DIR="${HARNESS_STATE_DIR:-$HARNESS_HOME/state}"
  HARNESS_BUILD_DIR="${HARNESS_BUILD_DIR:-$HARNESS_HOME/build}"
else
  HARNESS_HOME="${XDG_CONFIG_HOME:-$HOME/.config}/harness"
  HARNESS_STATE_DIR="${HARNESS_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/harness}"
  HARNESS_BUILD_DIR="${HARNESS_BUILD_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/harness}"
fi
HARNESS_RESOURCE_DIR="${HARNESS_RESOURCE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
HARNESS_STATE="$HARNESS_STATE_DIR"
export HARNESS_HOME HARNESS_STATE_DIR HARNESS_BUILD_DIR HARNESS_RESOURCE_DIR

# Read the hook's stdin JSON once (empty if stdin is a TTY or absent).
hk_read_input() {
  if [ -t 0 ]; then HK_INPUT=""; else HK_INPUT="$(cat 2>/dev/null || true)"; fi
}
# hk_field <jq-path>  -> value or empty
hk_field() { printf '%s' "${HK_INPUT:-}" | jq -r "$1 // empty" 2>/dev/null; }

# hk_emit_context <event> <user-visible message> <context for the model>
hk_emit_context() {
  jq -cn --arg ev "$1" --arg msg "$2" --arg ctx "$3" \
    '{systemMessage:$msg, hookSpecificOutput:{hookEventName:$ev, additionalContext:$ctx}}'
}
