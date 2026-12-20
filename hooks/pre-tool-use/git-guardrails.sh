#!/usr/bin/env bash
# Adapted from Matt Pocock's git-guardrails-claude-code skill (MIT); see THIRD_PARTY.md.
# Hard-block destructive git commands. Exit 2 = block (Claude Code and Codex). Opt in with hooks.enabled: [git-guardrails] in local config.yaml.
. "$(dirname "$0")/../lib/common.sh"
hk_read_input
CMD="$(hk_field .tool_input.command)"
[ -z "$CMD" ] && CMD="$(hk_field '.tool_input.cmd')"
[ -z "$CMD" ] && exit 0
# Collapse whitespace and drop git's global options (-C dir, -c k=v, --git-dir, --work-tree)
# so `git -C repo push` and `git  push` match the same patterns as `git push`.
CMD="$(printf '%s' "$CMD" | tr -s '[:space:]' ' ' | sed -E 's/git(( (-C|-c) [^ ]+)|( --(git-dir|work-tree|namespace)(=[^ ]+| [^ ]+))|( --no-pager)|( -P))+ /git /g')"
for pat in 'git push' 'git reset --hard' 'git clean -f' 'git branch -D' 'git checkout \.' 'git restore \.' 'push --force' 'reset --hard'; do
  if printf '%s' "$CMD" | grep -qE "$pat"; then
    echo "BLOCKED: command matches dangerous pattern '$pat'. The user requires explicit confirmation for this; ask instead of running it." >&2
    exit 2
  fi
done
exit 0
