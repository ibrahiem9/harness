"""Capabilities and executable discovery for supported agent CLIs.

Adapters describe the agent runtime, while provider profiles describe endpoints.
A profile is compatible only when that runtime supports its wire protocol.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil


@dataclass(frozen=True)
class Adapter:
    name: str
    binary: str
    protocols: tuple[str, ...]
    native_resume: bool = True
    transcripts: bool = True


ADAPTERS = {
    "claude": Adapter("claude", "claude", ("anthropic",)),
    "codex": Adapter("codex", "codex", ("responses",)),
    "cursor": Adapter("cursor", "cursor-agent", ()),
    "opencode": Adapter("opencode", "opencode", ("chat-completions",)),
}


def executable(name: str, config: dict | None = None) -> str:
    adapter = ADAPTERS[name]
    configured = (config or {}).get("binaries", {}).get(name)
    binary = os.path.expanduser(str(configured or adapter.binary))
    resolved = shutil.which(binary)
    if resolved:
        return resolved
    if configured and Path(binary).is_file() and os.access(binary, os.X_OK):
        return str(Path(binary).resolve())
    raise FileNotFoundError(f"{binary} is not executable; install {adapter.name} or set binaries.{name} in harness.yaml")


def compatible(cli: str, profile: dict) -> bool:
    try:
        validate_profile(cli, profile)
        return True
    except ValueError:
        return False


def validate_profile(cli: str, profile: dict) -> None:
    if cli not in ADAPTERS:
        raise ValueError(f"unknown CLI {cli!r}")
    if profile.get("native") or profile.get("provider") == "native":
        return
    if cli == "cursor":
        raise ValueError("Cursor uses its authenticated native backend; choose the native profile or another CLI")
    if cli == "claude" and not profile.get("anthropic_base_url"):
        raise ValueError("Claude requires an anthropic_base_url for this provider")
    if cli == "opencode":
        if not profile.get("openai_base_url"):
            raise ValueError("OpenCode requires an openai_base_url for this provider")
        if profile.get("protocol", "chat-completions") != "chat-completions":
            raise ValueError("The OpenCode provider adapter requires Chat Completions; configure protocol: chat-completions with a compatible endpoint")
    if cli == "codex":
        if profile.get("codex_via") == "litellm":
            return
        if not (profile.get("codex_base_url") or profile.get("openai_base_url")):
            raise ValueError("Codex requires a Responses API openai_base_url for this provider")
        if profile.get("codex_protocol", profile.get("protocol", "responses")) != "responses":
            raise ValueError("Codex requires the Responses API; configure a Responses endpoint or an explicit codex_via: litellm bridge")
