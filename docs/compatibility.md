# Compatibility

Harness delegates inference and tool execution to separately installed agent CLIs.
Provider support depends on the selected CLI's protocol and authentication support.
An extensible provider configuration does not guarantee every model works with every
agent runtime.

| CLI | Executable | Custom provider requirement |
| --- | --- | --- |
| Claude Code | `claude` | Anthropic-compatible endpoint |
| Codex | `codex` | Responses API, or an explicitly configured optional LiteLLM bridge |
| Cursor | `cursor-agent` | Native authenticated backend only |
| OpenCode | `opencode` | OpenAI-compatible Chat Completions endpoint |

Native profiles use each CLI's existing authentication. LiteLLM is optional, must be
installed and operated separately, and is not started as a system service by Harness.
Provider credentials do not substitute for authentication required by native chat.

## Sessions

`harness run`, `harness chat`, and workers use the same provider resolver.
Chat saves the profile per session, supports configured profile shortcuts, and
hands off context when either the CLI or provider changes. API profiles use their
own credentials without a native subscription login. Legacy sessions without a
profile field remain native.

Native resume preserves a CLI's own session. A cross-CLI switch serializes the
recoverable conversation into a handoff and starts a destination session with it.
Tool history is context, not a queue of commands to replay. Native hidden state,
compaction details, and unsupported transcript content may not transfer.

Transcripts depend on upstream CLI storage formats and can change between releases.
Keep the source session until the destination is verified. Failed destination startup
retains the previous resumable state. A fresh session with no completed conversation
starts the destination fresh.

Permission modes do not map identically across CLIs. Transfers whose source permission
mode cannot be recovered start the destination in plan mode. Existing explicit plan
mode is carried across a transfer.

Automatic native Claude-to-native Codex quota fallback only follows recognized quota exhaustion.
Authentication failures, cancellation, and uncertain tool outcomes must not trigger
a fallback. Test it against your installed CLI versions before unattended use.

## Platforms and extensions

Linux and macOS are CI targets; Python 3.11 and 3.13 are tested. WSL2 uses the Linux
workflow. Native Windows is unsupported because interactive sessions and bundled
helpers rely on POSIX facilities. Bash and Zsh shell integration are supported.

Additional skill packs, personas, account-specific connector bridges, cloud
credentials, and hosted services are intentionally separate from the package. You
can maintain them in your own configuration directory or private configuration repo.
