# Configuration

`harness init` installs neutral templates. Configuration belongs to you and is
separate from the installed Python package. Keep credentials and session transcripts
out of source control.

## Directories

| Data | Default | Override |
| --- | --- | --- |
| Configuration | `~/.config/harness` | `$XDG_CONFIG_HOME/harness` or `HARNESS_HOME` |
| Runtime state | `~/.local/state/harness` | `$XDG_STATE_HOME/harness` or `HARNESS_STATE_DIR` |
| Durable knowledge | `~/.local/share/harness` | `$XDG_DATA_HOME/harness` or `HARNESS_DATA_DIR` |
| Generated files | `~/.cache/harness` | `$XDG_CACHE_HOME/harness` or `HARNESS_BUILD_DIR` |

When `HARNESS_HOME` is explicitly set, state and generated files default to its
`state/` and `build/` subdirectories for legacy compatibility. Explicit state and
build overrides take precedence. Agent-native homes remain controlled by those CLIs.

## Executables and hooks

In `harness.yaml`, optionally override executable discovery:

```yaml
binaries:
  claude: /path/to/claude
  codex: /path/to/codex
  cursor: /path/to/cursor-agent
  opencode: /path/to/opencode
hooks:
  timeout: 5
  git_guardrails: false
  context_budget: false
```

The defaults keep optional workflow policies disabled. Shared instructions and
memory mechanisms do not require systemd or a background daemon.

## Providers

The `native` profile preserves each agent CLI's own login and defaults. To configure
an endpoint you control, adapt this `providers.yaml` example:

```yaml
providers:
  example:
    name: Example provider
    openai_base_url: https://api.example.com/v1
    protocol: responses
    env_key: EXAMPLE_API_KEY
profiles:
  native:
    provider: native
  example-model:
    cli: codex
    provider: example
    model: your-model-id
```

Set `EXAMPLE_API_KEY` in your environment or local `secrets.env` (mode `600`).
Use `harness chat example-model` directly, or select `harness use example-model`
and launch `harness chat codex` or `harness run codex`. `harness models example` queries the provider's
OpenAI-compatible `/models` endpoint and requires network access and credentials.

Claude providers require `anthropic_base_url`; Codex providers require a Responses
endpoint unless an explicit optional bridge is configured. An OpenAI-compatible
Chat Completions endpoint alone is insufficient for Codex. OpenCode requires
`protocol: chat-completions` with its compatible endpoint. Cursor uses its native
backend. See [compatibility](compatibility.md).

Generated provider and MCP configuration retains variable references, not secret
values. Only credentials needed by the selected runtime are loaded into its
process environment. Treat transcripts and configuration backups as private.

## MCP

Servers are disabled by default. Add only integrations you intend to expose to an
agent. A local stdio example in `mcp.yaml`:

```yaml
servers:
  example:
    type: stdio
    command: /path/to/mcp-server
    args: []
    scope: local
    cwd: /path/to/project
    env:
      EXAMPLE_API_KEY: ${EXAMPLE_API_KEY}
```

Use `scope: user` for an integration available across projects. HTTP servers use
`type: http` and `url`. Native authentication is separate: generating configuration
does not prove an authenticated MCP connection. Verify a real read through your
chosen agent after setup.

Build and preview the relevant installation before applying it. `harness items`
lists the available installation components.
