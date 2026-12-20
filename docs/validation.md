# Validation

Validated on macOS with Codex CLI 0.154.0, Python 3.12.14, and uv 0.12.14.

## Automated checks

`uv run --python 3.12 --script tests/test_harness.py` passes 21 tests covering:

- Clean and repeated installs, write-free dry runs, exact rollback, and preservation
  of later user edits and permissions, including integrations removed between
  installation and reinstallation.
- Existing files/symlinks and skill/profile name conflicts.
- Preservation of existing hooks, hook ordering, MCP servers, authentication,
  model choices, trust records, and instructions.
- List replacement in local overlays, removal of disabled owned skills/hooks,
  and omission of project-scoped MCP entries.
- Environment priority, owner-only secret file permissions, invalid profiles,
  missing credentials, and absence of secrets from rendered files/backups.
- Bash and Zsh arguments, exit status, parent environment isolation, and SIGINT/
  SIGTERM cancellation through the launcher.
- Relocated checkouts, paths containing spaces, canonical project identity,
  same-named repositories, and isolation of project memory.
- Target-aware doctor, neutral generated content, DeepSeek capabilities, and
  Claude/OpenCode rendering and config preservation.
- The launcher/PATH seam: doctor fails with the exact `export PATH=` line when
  package launchers exist off `PATH`, passes when the directory is on `PATH`,
  stays informational for checkout runs, dry runs and unset `PATH`, and never
  edits shell startup files. `harness install` warns without failing.
- Subagent execution without altering the repository's `AGENTS.md`.
- Worker profile overrides across Codex, Claude, and OpenCode, with unchanged
  parent selection, exact prompt forwarding, and preserved exit status.
- Invalid launcher options, unknown worker profiles, and missing credentials
  fail before invoking a model CLI or changing profile state.
- Configurable delegation advertisements, model overrides, disabling guidance,
  and invalid advertisement configuration without installation writes.

The delegation change was verified with disposable homes and fake CLIs; no new
live model call was made for this change. On macOS, the suite was run with
`/Library/Developer/CommandLineTools/usr/bin` prepended to `PATH` because the
default Xcode Git shim required license acceptance.

On 2026-09-17 the full suite (`unittest discover -s tests`) ran 179 tests with 43
failures, all confined to the chat/handoff PTY tests that need interactive
terminals and real CLI binaries. The failure set is identical to the pre-change
baseline, and the 21 tests in `tests/test_harness.py`, including the launcher and
PATH cases, pass. The Git shim note above still applies: `/usr/bin/git` exits 69
until the Xcode license is accepted, and the memory tests shell out to Git.

## Live DeepSeek test

`uv run --python 3.12 --script tests/smoke_deepseek.py` passed with the user's local
key. The test never displays the key and removes its disposable home/project.

1. Direct `POST https://api.deepseek.com/responses` produced streamed text deltas
   and a completed response using `deepseek-flash` with high reasoning effort.
2. The installed Codex CLI accepted the generated profile/catalog with
   `--strict-config`, ran a shell tool to read a fixture, and created a file with
   `apply_patch`. Both the tool events and resulting file were checked.
3. Resuming that thread completed a follow-up file edit while preserving the
   first turn's content.

The smoke test disables hooks and app discovery in its disposable configuration.
It does not claim live coverage of other providers, Claude/OpenCode model calls,
image understanding, or optional inherited skills. Image capability metadata is
based on DeepSeek's published catalog and Responses documentation.

## Local activation

A Codex installation was applied and repeated without drift. Existing
settings, hook order, authentication, and unrelated skills were checked before
and after installation. Fresh-install behavior uses the `native` profile.
Removing an integration is preserved through reinstall and rollback.
