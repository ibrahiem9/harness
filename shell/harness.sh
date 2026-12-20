# Source this file from Bash or Zsh after installing the harness command.
# Python parses credentials as data; shell startup never evaluates secret files.
harness_profile() { command harness use; }
claude() { command harness run claude "$@"; }
codex() { command harness run codex "$@"; }
cursor-agent() { command harness run cursor "$@"; }
opencode() { command harness run opencode "$@"; }
