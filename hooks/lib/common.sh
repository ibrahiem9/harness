# Shared helpers for harness hook scripts. Works under Claude Code and Codex (same stdin/stdout contract).
# Source with:  . "$(dirname "$0")/../lib/common.sh"
HARNESS_HOME="${HARNESS_HOME:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)}"
HARNESS_STATE="${HARNESS_DATA_DIR:-$HOME/.local/share/harness}/state"
mkdir -p "$HARNESS_STATE"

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
