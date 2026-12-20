# Shared helpers for session handoffs. Source after common.sh, or standalone.
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"
HARNESS_HANDOFF_PCT="${HARNESS_HANDOFF_PCT:-75}"
HARNESS_HANDOFF_MAX="${HARNESS_HANDOFF_MAX:-16384}"

handoff_slug() { printf '%s' "${1:-$PWD}" | sed 's#[^A-Za-z0-9]#-#g'; }

handoff_dir() {
  local d="$HARNESS_STATE_DIR/handoffs/$(handoff_slug "${1:-$PWD}")"
  printf '%s' "$d"
}

handoff_sid() {
  printf '%s' "${HK_INPUT:-}" | jq -r '.session_id // .conversation_id // empty' 2>/dev/null
}

handoff_cwd() {
  local c
  c="$(printf '%s' "${HK_INPUT:-}" | jq -r '.cwd // .workspace.current_dir // .workspace_roots[0] // empty' 2>/dev/null)"
  printf '%s' "${c:-${PWD:-$HOME}}"
}

handoff_pct() {
  printf '%s' "${HK_INPUT:-}" | jq -r '
    (.context_window.used_percentage // .context_usage_percent // empty)
    | if type == "number" or (type == "string" and . != "") then tonumber else empty end
  ' 2>/dev/null
}

handoff_touch_over() {
  local dir pct
  dir="$(handoff_dir "${1:-$(handoff_cwd)}")"
  pct="${2:-$(handoff_pct)}"
  [ -n "$pct" ] || return 1
  awk -v p="$pct" -v t="$HARNESS_HANDOFF_PCT" 'BEGIN { exit !(p+0 >= t+0) }' || return 1
  mkdir -p "$dir"
  printf '%s\n' "$pct" > "$dir/.over"
}

handoff_needs_write() {
  local dir="$1"
  [ -f "$dir/.over" ] || return 1
  [ -f "$dir/CURRENT.md" ] && return 1
  return 0
}

handoff_mark() { mkdir -p "$1"; : > "$1/$2"; }

handoff_flag() { [ -f "$1/$2" ]; }

handoff_write() {
  local cwd="${1:-$PWD}" body dir ts dest
  body="$2"
  dir="$(handoff_dir "$cwd")"
  (umask 077; mkdir -p "$dir")
  ts="$(date -u +%Y-%m-%dT%H%M%SZ)"
  dest="$dir/$ts.md"
  (umask 077; {
    printf '%s\n' "---"
    printf 'cwd: %s\n' "$cwd"
    printf 'written: %s\n' "$ts"
    printf '%s\n' "---"
    printf '\n%s\n' "$body"
  } > "$dest"
  cp "$dest" "$dir/CURRENT.md")
  printf '%s\n' "$dir/CURRENT.md"
}

handoff_snapshot_body() {
  local cwd="$1"
  {
    printf '%s\n' "# Session handoff (snapshot)"
    printf '\n## Goal\n\nNot captured — session hit the context budget or compaction fired before a written handoff.\n'
    printf '\n## Done this session\n\nUnknown. Inspect the workspace.\n'
    printf '\n## Remaining\n\nUnknown. Continue from git status and any open editor files.\n'
    printf '\n## Next action\n\nRead this file, then `git status` in `%s`.\n' "$cwd"
    printf '\n## Paths\n\n- cwd: `%s`\n' "$cwd"
    if command -v git >/dev/null && git -C "$cwd" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      printf '\n## git status\n\n```\n'
      git -C "$cwd" status -sb 2>/dev/null || true
      git -C "$cwd" diff --stat 2>/dev/null || true
      printf '```\n'
    fi
  }
}

handoff_template() {
  cat <<'EOF'
# Session handoff

## Goal

<one sentence>

## Done this session

-

## Remaining

-

## Next action

<one concrete first step>

## Paths

- files / PRs / tickets
EOF
}

handoff_inject() {
  local cwd="${1:-$PWD}" dir max body
  dir="$(handoff_dir "$cwd")"
  max="${HARNESS_HANDOFF_MAX}"
  [ -f "$dir/CURRENT.md" ] || return 1
  body="$(head -c "$max" "$dir/CURRENT.md")"
  printf 'Open session handoff at %s/CURRENT.md. Resume from it; then `harness handoff clear` once consumed.\n\n--- CURRENT.md ---\n%s' "$dir" "$body"
}
