"""Shortcuts for native sessions."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


CLAUDE_ALIASES = {"opus": "claude-opus-5-5", "opus-5.5": "claude-opus-5-5",
                  "claude-opus-5-5": "claude-opus-5-5"}
CODEX_ALIASES = {"astra": "gpt-6-astra", "gpt-astra-6": "gpt-6-astra",
                 "gpt-6-astra": "gpt-6-astra"}
CODEX_PLAN_INSTRUCTIONS = (
    "This is a planning session. Inspect the relevant code and environment, "
    "ask for clarification when needed, and produce a concrete implementation plan. "
    "Do not modify files or carry out the implementation in this session."
)


def model_target(value: str) -> tuple[str, str, str, str | None]:
    value = value.strip()
    if value in CLAUDE_ALIASES:
        return "claude", CLAUDE_ALIASES[value], "native", None
    if value in CODEX_ALIASES:
        return "codex", CODEX_ALIASES[value], "native", None
    if value.startswith("claude-"):
        return "claude", value, "native", None
    if value.startswith("gpt-"):
        return "codex", value, "native", None
    from .core import cfg, profile_cli, resolve_profile
    h, providers, _, _ = cfg()
    matches = []
    for name, spec in providers["profiles"].items():
        if name != "native" and spec.get("model") == value:
            selected = resolve_profile(providers, name, {}, resolve=False)
            matches.append((profile_cli(name, providers), value, name,
                            selected.get("reasoning", h["codex"].get("reasoning", "high"))))
    if len(matches) > 1:
        raise ValueError(f"Model {value!r} matches multiple profiles: {', '.join(match[2] for match in matches)}")
    if matches:
        return matches[0]
    raise ValueError(f"Unknown model {value!r}; use opus, astra, a Claude/GPT model ID, "
                     "or a model ID in a configured provider profile")


def main(argv: list[str]) -> int:
    if argv[:1] and argv[0] in ("claude", "codex", "cursor", "opencode"):
        from .core import launch_args
        native = argv[2:] if argv[1:2] == ["--"] else argv[1:]
        command, env = launch_args(argv[0], native)
        os.execvpe(command[0], command, env)
        return 0
    parser = argparse.ArgumentParser(prog="harness launch",
                                     description="Regular sessions default to Claude Opus 5.5; planning sessions default to GPT-6 Astra with xhigh reasoning.")
    parser.add_argument("--plan", action="store_true",
                        help="start a planning session (Claude native Plan mode; Codex uses read-only access and planning instructions)")
    parser.add_argument("--model", help="model ID or supported alias")
    args = parser.parse_args(argv)
    cli, model, profile, reasoning = model_target(args.model or ("astra" if args.plan else "opus"))
    from .core import launch_args
    native = ["--model", model] if profile == "native" else []
    if cli == "codex" and profile == "native":
        native += ["-c", 'model_provider="openai"', "-c", 'forced_login_method="chatgpt"']
    if args.plan and cli == "claude":
        native += ["--permission-mode", "plan"]
    elif args.plan and cli == "codex":
        native += ["--sandbox", "read-only", "--ask-for-approval", "never",
                   "-c", "model_reasoning_effort=" + json.dumps(reasoning or "xhigh"),
                   "-c", "developer_instructions=" + json.dumps(CODEX_PLAN_INSTRUCTIONS)]
    elif args.plan and cli == "opencode":
        native += ["--agent", "plan"]
    command, env = launch_args(cli, native, profile=profile)
    os.execvpe(command[0], command, env)
    return 0
