# Harness

One package for shared engineering instructions, reusable skills, provider selection,
and resumable conversations across Codex, Claude Code, Cursor, and OpenCode.
It is open source under the MIT License, free for anyone to use. The Python
distribution is **harness-cli**, and the command is **harness**.
Many optional skills in `library/` were written by other authors and keep their
own licenses, which govern your rights to them. As a courtesy to those authors, we ask
that they not be commercialized through this project; see [`THIRD_PARTY.md`](THIRD_PARTY.md).

This is an independent project. It is not affiliated with or endorsed by Anthropic,
OpenAI, Cursor, xAI, DeepSeek, or any other vendor it supports; product names are
trademarks of their owners. Use of each agent CLI and model provider is subject to
that vendor's own terms, which you are responsible for following.

## Install and launch

Requires Python 3.11+ and a separately installed agent CLI. Install with either
tool manager:

```sh
uv tool install 'git+https://github.com/ibrahiem9/harness.git@main'
# or: pipx install 'git+https://github.com/ibrahiem9/harness.git@main'
harness init
harness install codex --dry-run
harness install codex
harness launch --plan
```

`uv tool` and `pipx` write the `harness` launchers into the user bin directory
(`~/.local/bin`). Nothing adds that directory to `PATH` — package installation
never edits shell startup files — so add it once yourself:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

A missing entry is silent until the next shell says `command not found`.
`harness doctor` checks this seam, and `harness install` warns when the launcher
directory is absent from `PATH`.

Start a regular session, plan, or execute an approved specification:

```sh
harness launch                            # Claude Opus 5.5
harness launch --model gpt-6-astra
harness launch --plan                     # GPT Astra 6, xhigh
harness launch --plan --model opus
```

Regular and planning launches use the selected CLI's login. Claude planning uses
its native Plan mode. Codex planning uses a read-only sandbox and explicit
planning instructions; its CLI currently has no startup flag for native Plan
mode.

The existing chat interface supports resumable sessions and switching providers.
`harness run <cli> [native arguments]` remains available for direct launches:

```sh
harness chat claude
harness chat cursor
harness chat grok
harness chat deepseek
harness chat --resume SESSION_ID
harness chat codex --profile deepseek --model deepseek-flash
```

Native sessions use the selected CLI's own login. `grok` is the native Cursor
shortcut. DeepSeek uses Codex with its configured Responses endpoint and
`DEEPSEEK_API_KEY`; it does not require a ChatGPT subscription login. Export the
key or put it in `~/.config/harness/secrets.env` (owned by you, mode `600`). Secret
files are parsed as data and never sourced. Environment values take precedence.

Use **Ctrl-]** to open the switch prompt. `switch claude`, `switch codex`,
`switch deepseek`, and `model MODEL` retain the existing interaction. Changing a
CLI or provider creates a new conversation segment with a context handoff.
Failed destination startup preserves the source session. Automatic quota fallback
is limited to native Claude → native Codex.

Each session saves its selected profile. Resume uses that profile even after
`harness use` changes; sessions from older versions without a profile field remain native.
New chats use the active profile unless a shortcut or `--profile` overrides it.
An explicit `--profile` on resume requests a provider handoff. Native hidden state
and unsupported transcript content cannot be transferred between providers.

## Subscription issue execution

Use a saved brief and a local dependency graph to run sequential coding issues
in an isolated worktree. Each issue starts a fresh native Codex thread using
ChatGPT subscription authentication. Harness runs the required behavioral checks
before unblocking dependents and saves results for restart/review.
Worker selection is explicit through `--worker` and persists across restarts.
See the [adapter support matrix](docs/issues-adapters.md); unverified routes stay
blocked under the included-usage-only policy.

```sh
harness issues plan brief.md --output issues.json --model gpt-6.1-sol --authorize
harness issues run issues.json --model gpt-6.1-sol --authorize
harness issues status RUN_ID
harness issues resume RUN_ID
```

No API key, provider fallback or automatic credit purchases are used.
Verification commands run in an OS sandbox: `sandbox-exec` on macOS, and
`bwrap` (bubblewrap) on Linux, which needs unprivileged user namespaces. Default
Docker and many Kubernetes pods block those; there the run stops with
"OS command sandbox probe failed" rather than running checks unsandboxed.
See [issue execution](docs/issues.md) for authorization, limits, recovery,
verification constraints and [validation](docs/issues-validation.md).

## Configuration and integrations

`harness init` creates neutral configuration without replacing existing files.
You can run with packaged defaults before initialization. Local `config.yaml`
recursively overlays configuration; lists replace defaults. Install integrations
for `codex`, `claude`, `cursor`, `opencode`, or shared `agents` skills.

```yaml
# ~/.config/harness/config.yaml
skills:
  enabled: [planning, testing, lessons]
profiles:
  my-provider:
    cli: codex
    provider: deepseek
    model: deepseek-flash
delegation:
  profiles: [deepseek]
```

`profiles.NAME.cli` enables `harness chat NAME`. The CLI names and `grok` are
reserved. Profiles without `cli` still work with `harness chat codex --profile NAME`.
`harness run <cli> ...` executes directly using the same provider runtime;
`launch` is its compatibility alias. `harness use PROFILE` selects the default
for future launches. Optional shell wrappers are printed by `harness shell bash`
or `harness shell zsh`; package installation does not rewrite shell startup files.

Only **planning**, **testing**, and **lessons** are enabled by default. The explicit
package allowlist also contains the optional `tdd`, `research`, and `write-a-prd`
skills. Other skills can be placed in the configuration directory's `skills/`.
The checkout's Excalidraw submodule is separate and never included in distributions;
fetch it only when wanted and explicitly configure a reviewed local copy.

Installation records individual settings, list entries, marked blocks, and links.
Existing user settings and conflicting names are preserved. `--dry-run` performs
no writes. Reinstallation changes only owned content. `harness uninstall TARGET`
(or `rollback` for all targets) removes unchanged owned content while preserving
later edits, original backups, credentials, sessions, and knowledge.

## State and knowledge

| Data | Default location |
| --- | --- |
| Configuration and secrets | `$XDG_CONFIG_HOME/harness` (`~/.config/harness`) |
| Sessions and installation receipts | `$XDG_STATE_HOME/harness` (`~/.local/state/harness`) |
| Generated configuration | `$XDG_CACHE_HOME/harness` (`~/.cache/harness`) |
| Project memory and lessons | `$XDG_DATA_HOME/harness` (`~/.local/share/harness`) |

`HARNESS_HOME` retains the package's meaning: a configuration directory, with
state/build under it unless separately overridden. It is **not a checkout root**.
`HARNESS_CONFIG_DIR`, `HARNESS_STATE_DIR`, `HARNESS_BUILD_DIR`, and
`HARNESS_DATA_DIR` supply individual overrides; `HARNESS_USER_HOME` is useful for
disposable test homes. `CODEX_HOME` remains supported.

`harness memory-path --cwd PATH` returns the canonical Git root (or exact directory
outside Git), identified by a readable name and full-path hash. Same-named repos,
nested repositories, and separate worktrees have separate memory. No parent
project's memory is inferred. `harness lessons-path` returns the reusable lessons
store. Neither command creates knowledge. Memory synchronization is disabled by
default and requires explicit project/directory mappings.

See [migration](docs/migration.md) before upgrading either older layout,
[configuration](docs/configuration.md) for examples, and
[compatibility](docs/compatibility.md) for limits.

## Workers

Delegation instructions let the lead choose when and how to use separate workers.
The built-in `worker` and `explore` roles preserve repository instructions:

```sh
harness-subagent explore "Find the relevant code" --profile deepseek
harness-subagent worker "Implement and verify the scoped change" --cli codex --profile deepseek --sandbox workspace-write
```

A worker's profile is process-local. Codex defaults to `read-only`; other CLIs use
their native permission behavior. Workers receive the supplied task and repository
instructions, not the parent's conversation. Their output and exit status pass
through, and missing credentials fail explicitly.

## Development and release

```sh
uv venv --python 3.12
uv pip install -e . build
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m build
.venv/bin/python scripts/audit_release.py dist/*
.venv/bin/python scripts/smoke_wheel.py dist/*.whl
```

`src/harness_cli` is the runtime; `bin/` contains checkout convenience wrappers.
Distributions use explicit inclusion lists and exclude personal
knowledge, credentials, unselected libraries, and runtime state. Linux and macOS
CI run the same lifecycle and wheel checks. Live inference smoke tests remain
opt-in. See [the release procedure](docs/releasing.md).
