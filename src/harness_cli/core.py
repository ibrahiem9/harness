#!/usr/bin/env -S uv run --script --quiet
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6", "tomlkit>=0.12"]
# ///
"""harness — one source of truth for a model- and CLI-agnostic coding-agent setup.

  harness build [--check]                render per-CLI configs into build/ (and merge owned keys)
  harness install <target> [item ...]    install symlinks / merges for claude|codex|opencode|cursor|agents
  harness use [<profile>]                select the active model backend (prints current if omitted)
  harness doctor [--cwd PATH]            drift, symlink, secrets and size checks
  harness models <provider>              list model ids from the provider's OpenAI-compatible /models
  harness model-id <cli>                 print the model argument the wrapper should pass for <cli>
  harness items                          list installable items per target
  harness chat [options]                 Claude terminal with automatic Codex quota handoff

Rules: standard-path readers get symlinks; differing syntaxes get generated files; files the CLI
also writes get key-level merges only. Existing user settings are backed up before changes.
"""
from __future__ import annotations

import argparse
import shlex
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import tempfile
import urllib.request
from pathlib import Path

import tomlkit
import yaml

from .paths import CONFIG as HARNESS, BUILD, STATE, RESOURCES, TEMPLATES, SECRETS, environment
from .adapters import ADAPTERS, compatible, executable, validate_profile

HOME = Path(os.environ.get("HARNESS_USER_HOME", Path.home())).expanduser()
BACKUPS = STATE / "backups"
CLAUDE = HOME / ".claude"
CODEX = Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
OPENCODE = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "opencode"
CURSOR = HOME / ".cursor"
AGENTS_DIR = HOME / ".agents"
CODEX_BIN = shutil.which("codex") or "codex"

# ----------------------------------------------------------------------------- helpers

def load_yaml(p: Path) -> dict:
    value = yaml.safe_load(p.read_text()) if p.exists() else {}
    if value is not None and not isinstance(value, dict):
        raise ValueError(f"{p}: expected a YAML mapping")
    return value or {}


def merge(base: dict, overlay: dict) -> dict:
    result = dict(base)
    for key, value in overlay.items():
        result[key] = merge(result[key], value) if isinstance(result.get(key), dict) and isinstance(value, dict) else value
    return result


def config_file(name: str) -> Path:
    path = HARNESS / name
    return path if path.exists() else TEMPLATES / name


def cfg():
    local = load_yaml(HARNESS / "config.yaml")
    h = merge(load_yaml(config_file("harness.yaml")), local)
    version = h.get("schema_version", 1)
    if type(version) is not int or version != 1:
        raise ValueError(f"unsupported schema_version {version!r} in {HARNESS / 'harness.yaml'}; this release supports schema_version: 1")
    defaults = {
        "claude": {},
        "codex": {"project_doc_max_bytes": 32768, "project_doc_fallback_filenames": [], "reasoning": "high"},
        "hooks": {"timeout": 5, "context_budget": False, "git_guardrails": False},
        "agents_md": {"max_bytes": 24000},
        "memory": {"mode": "copy", "max_inject_bytes": 8192},
    }
    for key, value in defaults.items():
        h[key] = {**value, **h.get(key, {})}
    providers = merge(load_yaml(config_file("providers.yaml")), {k: local[k] for k in ("providers", "profiles") if k in local})
    providers.setdefault("providers", {})
    providers.setdefault("profiles", {})
    providers["profiles"].setdefault("native", {"provider": "native"})
    if not isinstance(providers["profiles"]["native"], dict) or providers["profiles"]["native"].get("provider") != "native":
        raise ValueError("profiles.native must use provider: native; choose another name for an API profile")
    for kind in ("profiles", "providers"):
        for name, spec in providers[kind].items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
                raise ValueError(f"invalid {kind} name: {name!r}")
            if not isinstance(spec, dict):
                raise ValueError(f"{kind}.{name}: expected a mapping")
            if kind == "profiles":
                if name in {*ADAPTERS, "grok"}:
                    raise ValueError(f"profile name {name!r} is reserved for a CLI shortcut")
                if "cli" in spec and spec["cli"] not in ADAPTERS:
                    raise ValueError(f"profiles.{name}.cli must be one of {', '.join(ADAPTERS)}")
    mcp = merge(load_yaml(config_file("mcp.yaml")), local.get("mcp", {}))
    mcp.setdefault("servers", {})
    for name, server in mcp["servers"].items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", str(name)):
            raise ValueError(f"invalid MCP server name: {name!r}")
        if server.get("scope", "user") not in ("user", "local", "project"):
            raise ValueError(f"MCP server {name}: scope must be user or local")
        if server.get("scope") == "local" and not server.get("cwd"):
            raise ValueError(f"MCP server {name}: local scope requires cwd")
        variables = server.get("env", {})
        if not isinstance(variables, dict) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key)) or not isinstance(value, str) for key, value in variables.items()):
            raise ValueError(f"MCP server {name}: env must map environment variable names to strings")
        forwarded = server.get("env_vars", [])
        if not isinstance(forwarded, list) or any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) for key in forwarded):
            raise ValueError(f"MCP server {name}: env_vars must list environment variable names")
    return h, providers, mcp, load_yaml(config_file("instructions/environment.yaml"))


def load_secrets() -> dict[str, str]:
    """Read dotenv data without shell evaluation; environment values win."""
    out: dict[str, str] = {}
    if SECRETS.exists():
        info = SECRETS.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError(f"{SECRETS} must be owned by you with mode 600; run chmod 600 on it")
        for number, line in enumerate(SECRETS.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            k, sep, v = line.removeprefix("export ").lstrip().partition("=")
            k, v = k.strip(), v.strip()
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                raise ValueError(f"{SECRETS}:{number}: expected NAME=value")
            if "\x00" in v:
                raise ValueError(f"{SECRETS}:{number}: environment values cannot contain a NUL byte")
            if v[:1] in ('"', "'"):
                if len(v) < 2 or v[-1] != v[0]:
                    raise ValueError(f"{SECRETS}:{number}: unmatched quote")
                v = v[1:-1]
            out[k] = os.environ.get(k, v)
    return out


_VAR = re.compile(r"\$\{([A-Z0-9_]+)\}")


def subst(s, secrets: dict[str, str], strict=False):
    """Resolve ${VAR} from secrets.env (then process env). strict -> raise if unresolved."""
    if not isinstance(s, str):
        return s

    def rep(m):
        k = m.group(1)
        v = secrets.get(k, os.environ.get(k))
        if v is None:
            if strict:
                raise KeyError(k)
            return m.group(0)
        return v

    return _VAR.sub(rep, s)


def subst_tree(o, secrets, strict=False):
    if isinstance(o, dict):
        return {k: subst_tree(v, secrets, strict) for k, v in o.items()}
    if isinstance(o, list):
        return [subst_tree(v, secrets, strict) for v in o]
    return subst(o, secrets, strict)


class Out:
    """Collects rendered files; writes only what changed. --check reports drift instead."""

    def __init__(self, check: bool):
        self.check = check
        self.changed: list[str] = []
        self.files: dict[Path, str] = {}

    def put(self, rel: str, content: str):
        self.files[BUILD / rel] = content

    def flush(self) -> int:
        for p, content in self.files.items():
            old = p.read_text() if p.exists() else None
            if old == content:
                continue
            self.changed.append(str(p.relative_to(BUILD)))
            if not self.check:
                atomic_write(p, content)
        return len(self.changed)


def atomic_write(path: Path, content: str) -> None:
    """Create private output atomically without writing through existing symlinks."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".harness-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def strip_frontmatter(text: str) -> tuple[dict, str]:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            raw = text[4:end]
            try:
                fm = yaml.safe_load(raw) or {}
            except yaml.YAMLError:
                # tolerate non-strict frontmatter (unquoted ': ' in values); flag via fm["_yaml_error"]
                fm = {"_yaml_error": True}
                for line in raw.splitlines():
                    m = re.match(r"^([A-Za-z_-]+):\s*(.*)$", line)
                    if m:
                        fm[m.group(1)] = m.group(2).strip().strip('"').strip("'")
            return fm, text[end + 4 :].lstrip("\n")
    return {}, text


def active_profile() -> str:
    env = os.environ.get("HARNESS_PROFILE")
    if env:
        return env
    p = STATE / "active"
    return p.read_text().strip() if p.exists() else "native"


def resolve_profile(providers: dict, name: str, secrets: dict, *, resolve: bool = True) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ValueError("profile names must contain letters, digits, dots, underscores or hyphens")
    prof = providers["profiles"].get(name)
    if prof is None:
        raise ValueError(f"unknown profile '{name}'. known: {', '.join(providers['profiles'])}")
    if prof["provider"] == "native":
        return {"profile": name, "provider": "native", "native": True}
    if prof.get("provider") not in providers.get("providers", {}):
        raise ValueError(f"profile {name!r} references an unknown provider")
    prov = providers["providers"][prof["provider"]]
    r = {**prov, **prof, "profile": name, "provider": prof["provider"], "native": False, "display": prov.get("name", prof["provider"])}
    if not r.get("model") or not r.get("env_key"):
        raise ValueError(f"profile '{name}' requires model and env_key")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(r["env_key"])):
        raise ValueError(f"profile '{name}' env_key must be an environment variable name")
    if not any(r.get(key) for key in ("openai_base_url", "codex_base_url", "anthropic_base_url")):
        raise ValueError(f"profile '{name}' requires an API endpoint")
    return subst_tree(r, secrets) if resolve else r


def profile_cli(name: str, providers: dict | None = None) -> str:
    providers = providers if providers is not None else cfg()[1]
    profile = providers["profiles"].get(name)
    if profile is None:
        raise ValueError(f"unknown profile {name!r}")
    cli = profile.get("cli")
    if cli not in ADAPTERS:
        raise ValueError(f"profile {name!r} has no CLI; set profiles.{name}.cli or use chat <cli> --profile {name}")
    return cli


# ----------------------------------------------------------------------------- renderers

def render_agents_md(h, envcfg, providers=None) -> str:
    ins = HARNESS / "instructions"
    def read(name):
        path = config_file("instructions/" + name)
        return path.read_text() if path.exists() else ""
    cl = read("CLAUDE.md").splitlines()
    start = next((i for i, line in enumerate(cl) if line.startswith("## ")), 0)
    claude_md = "\n".join(line for line in cl[start:] if not line.strip().startswith("@"))
    posture = "\n".join(f"- {p}" if not p.startswith("#") else p for p in envcfg.get("posture", []))
    lessons_path = HARNESS / "lessons.md"
    sections = [line[3:] for line in lessons_path.read_text().splitlines() if line.startswith("## ")] if lessons_path.exists() else []
    lessons = ""
    if sections:
        lessons = f"## Lessons\n\nRead relevant entries in {lessons_path}:\n\n" + "\n".join(f"- {name}" for name in sections)
    legacy_instructions = any((ins / name).exists() for name in ("CLAUDE.md", "agents-header.md", "soul.md", "agent.md"))
    core = read("core.md") if (ins / "core.md").exists() or not legacy_instructions else ""
    parts = [core] if core else [read("agents-header.md"), claude_md, read("soul.md"), read("agent.md")]
    if posture:
        parts.append("## Environment posture\n\n" + posture)
    parts.append(lessons)
    workers = h.get("delegation", {}).get("profiles", [])
    if not isinstance(workers, list) or any(not isinstance(name, str) for name in workers):
        raise ValueError("delegation.profiles must be a list of profile names")
    if workers:
        providers = providers if providers is not None else cfg()[1]
        resolved = [resolve_profile(providers, name, {}, resolve=False) for name in workers]
        parts.append(read("delegation.md"))
        parts.append("Configured worker profiles:\n\n" + "\n".join(
            f"- `{p['profile']}`: {p.get('model', 'native CLI model')}" for p in resolved))
    personal = h.get("instructions", "")
    if not isinstance(personal, str):
        raise ValueError("instructions must be a string")
    if personal.strip():
        parts.append("## Local instructions\n\n" + personal.strip())
    return "\n\n".join(part.strip() for part in parts if part.strip()) + "\n"


def render_env(p: dict, h) -> str:
    values = {
        "HARNESS_PROFILE": p["profile"], "HARNESS_PROVIDER": p["provider"],
        "HARNESS_MODEL": p["model"], "HARNESS_SMALL_MODEL": p.get("small", p["model"]),
    }
    if p.get("anthropic_base_url"):
        values.update({"ANTHROPIC_BASE_URL": p["anthropic_base_url"], "ANTHROPIC_MODEL": p["model"],
                       "ANTHROPIC_DEFAULT_OPUS_MODEL": p["model"], "ANTHROPIC_DEFAULT_SONNET_MODEL": p["model"],
                       "ANTHROPIC_DEFAULT_HAIKU_MODEL": p.get("small", p["model"]), "CLAUDE_CODE_SUBAGENT_MODEL": p["model"]})
    if p.get("openai_base_url"):
        values["OPENAI_BASE_URL"] = p["openai_base_url"]
    lines = [f"# generated by harness build — profile {p['profile']}"]
    lines.extend(f"{key}={shlex.quote(str(value))}" for key, value in values.items())
    if p.get("anthropic_base_url"):
        lines.append(f'ANTHROPIC_AUTH_TOKEN="${{{p["env_key"]}}}"')
    if p.get("openai_base_url"):
        lines.append(f'OPENAI_API_KEY="${{{p["env_key"]}}}"')
    return "\n".join(lines) + "\n"


def render_codex_profile(p: dict, h) -> str:
    doc = tomlkit.document()
    doc.add(tomlkit.comment(f"generated by harness build — codex overlay for profile {p['profile']}"))
    doc["model"] = p["model"]
    provider_id = "harness_" + p["provider"]
    doc["model_provider"] = provider_id
    doc["model_reasoning_effort"] = p.get("reasoning", h["codex"].get("reasoning", "high"))
    mp = tomlkit.table()
    t = tomlkit.table()
    if p.get("codex_via") == "litellm" and p["provider"] != "litellm":
        # Codex >= 0.146 speaks only the Responses API; chat-only providers go through the local LiteLLM bridge.
        doc.add(tomlkit.comment("routed via LiteLLM (provider is chat-completions only); start your configured LiteLLM bridge first"))
        t["name"] = f"{p['display']} via LiteLLM"
        t["base_url"] = p.get("codex_bridge_url", p.get("bridge_url", "http://127.0.0.1:4000/v1"))
        t["env_key"] = p.get("codex_bridge_env_key", "LITELLM_MASTER_KEY")
    else:
        t["name"] = p["display"]
        t["base_url"] = p.get("codex_base_url", p.get("openai_base_url"))
        t["env_key"] = p["env_key"]
    t["wire_api"] = "responses"
    t["requires_openai_auth"] = False
    mp[provider_id] = t
    doc["model_providers"] = mp
    if p["provider"] == "deepseek":
        doc["model_catalog_json"] = str(BUILD / "codex" / f"{p['profile']}.models.json")
        doc["web_search"] = "disabled"
        doc["model_reasoning_summary"] = "none"
        doc["features"] = {"code_mode": {"enabled": False}, "enable_request_compression": False}
    for key, value in p.get("codex", {}).items():
        doc[key] = merge(dict(doc[key]), value) if isinstance(doc.get(key), dict) and isinstance(value, dict) else value
    return tomlkit.dumps(doc)


def model_catalog(p: dict, h: dict, providers: dict, envcfg: dict) -> dict:
    """Codex capabilities for the bundled DeepSeek Responses profile."""
    model = {
        "slug": p["model"], "display_name": p.get("display", p["model"]),
        "description": "DeepSeek model with image input and native Responses tool calls.",
        "default_reasoning_level": p.get("reasoning", "high"),
        "supported_reasoning_levels": [{"effort": x, "description": x.capitalize() + " reasoning"} for x in ("low", "high", "max")],
        "shell_type": "shell_command", "visibility": "list", "supported_in_api": True,
        "priority": 1, "experimental_supported_tools": [],
        "base_instructions": render_agents_md(h, envcfg, providers), "input_modalities": ["text", "image"],
        "supports_image_detail_original": True, "context_window": 1048576, "max_context_window": 1048576,
        "effective_context_window_percent": 95, "default_reasoning_summary": "none",
        "support_verbosity": False, "apply_patch_tool_type": "freeform",
        "supports_parallel_tool_calls": True, "supports_search_tool": False,
        "truncation_policy": {"mode": "tokens", "limit": 10000},
        "prefer_websockets": False, "use_responses_lite": False, "tool_mode": None,
    }
    return {"models": [merge(model, p.get("catalog", {}))]}


def hook_command(rel: str, h: dict | None = None) -> str:
    options = (h or {}).get("hooks", {})
    assignments = [f"HARNESS_HOME={HARNESS}", f"HARNESS_STATE_DIR={STATE}", f"HARNESS_BUILD_DIR={BUILD}",
                   f"HARNESS_RESOURCE_DIR={RESOURCES}", f"HARNESS_PYTHON={sys.executable}",
                   f"HARNESS_CONTEXT_BUDGET_ENABLED={int(bool(options.get('context_budget', False)))}"]
    return shlex.join(["env", *assignments, "bash", str(RESOURCES / "hooks" / rel)])


def session_hooks(h):
    enabled = h.get("hooks", {}).get("enabled")
    if enabled is not None and not isinstance(enabled, list):
        raise ValueError("hooks.enabled must be a list")
    if enabled == []:
        return []
    session = ["session-start/handoff-pointer.sh", "session-start/chat-session.sh"]
    if enabled is None or "memory-pointer" in enabled:
        session.insert(0, "session-start/memory-pointer.sh")
    if h.get("memory", {}).get("sync", False):
        session.insert(0, "session-start/memsync.sh")
    return session


def hook_groups(h, for_claude: bool) -> dict:
    timeout = h.get("hooks", {}).get("timeout", 5)
    def cmd(rel):
        return {"type": "command", "command": hook_command(rel, h), "timeout": timeout}
    session = session_hooks(h)
    out = {"SessionStart": [{"hooks": [cmd(name)]} for name in session]} if session else {}
    if h.get("hooks", {}).get("enabled") == []:
        return out
    if for_claude and h.get("hooks", {}).get("context_budget", False):
        budget = cmd("context-budget.sh")
        out.update({event: [{"hooks": [budget]}] for event in ("PostToolUse", "Stop", "PreCompact")})
    if h.get("hooks", {}).get("git_guardrails") or "git-guardrails" in h.get("hooks", {}).get("enabled", []):
        out["PreToolUse"] = [{"matcher": "Bash" if for_claude else "", "hooks": [cmd("pre-tool-use/git-guardrails.sh")]}]
    return out


def statusline_spec(h: dict | None = None) -> dict:
    return {"type": "command", "command": hook_command("statusline.sh", h)}


def cursor_hooks(h) -> dict:
    if h.get("hooks", {}).get("enabled") == []:
        return {"version": 1, "hooks": {}}
    hooks = {
        "sessionStart": [{"command": hook_command("cursor-session-start.sh", h), "timeout": 30}],
        "workspaceOpen": [{"command": shlex.join(["env", f"HARNESS_HOME={HARNESS}", "harness", "cursor-plugins"]), "timeout": 10}],
    }
    if h.get("hooks", {}).get("context_budget", False):
        budget = hook_command("context-budget.sh", h)
        hooks.update({"postToolUse": [{"command": budget, "timeout": 5}],
                      "stop": [{"command": budget, "timeout": 5, "loop_limit": 1}],
                      "preCompact": [{"command": budget, "timeout": 10}]})
    if h.get("hooks", {}).get("git_guardrails"):
        hooks["preToolUse"] = [{"matcher": "Shell", "command": hook_command("pre-tool-use/git-guardrails.sh", h)}]
    return {"version": 1, "hooks": hooks}


def owned_hook(hook: dict) -> bool:
    commands = [hook.get("command", "")] + [item.get("command", "") for item in hook.get("hooks", [])]
    return any(str(RESOURCES) + "/" in cmd or str(HARNESS) + "/hooks/" in cmd
               or ("harness" in cmd and "cursor-plugins" in cmd) for cmd in commands)


def merge_hook_events(existing: dict, desired: dict) -> dict:
    result = dict(existing)
    for event in set(existing) | set(desired):
        result[event] = [hook for hook in existing.get(event, []) if not owned_hook(hook)] + desired.get(event, [])
    return result


def cursor_plugins(mcp, roots) -> list[str]:
    paths = []
    for name, server in mcp["servers"].items():
        if server.get("scope", "user") != "local":
            continue
        scope = Path(server["cwd"]).expanduser().resolve()
        if any(Path(root).resolve().is_relative_to(scope) for root in roots):
            paths.append(str(BUILD / "cursor/plugins" / name))
    return paths


def merge_cursor_file(path: Path, desired: dict, dry: bool) -> str:
    """Replace only harness-owned entries; preserve user hooks and MCP servers."""
    old = json.loads(path.read_text()) if path.exists() else {}
    new = json.loads(json.dumps(old))
    if "hooks" in desired:
        if "version" in desired:
            new["version"] = desired["version"]
        hooks = new.setdefault("hooks", {})
        new["hooks"] = merge_hook_events(hooks, desired["hooks"])
    else:
        servers = new.setdefault("mcpServers", {})
        # Scope changes must remove an owned server from the global config.
        for name in load_yaml(HARNESS / "mcp.yaml").get("servers", {}):
            servers.pop(name, None)
        servers.update(desired["mcpServers"])
    if new == old:
        return f"ok      {path} (harness entries unchanged)"
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            BACKUPS.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(path, BACKUPS / f"cursor-{path.name}.{time.time_ns()}")
        atomic_write(path, json.dumps(new, indent=2) + "\n")
    return f"merged  {path} (harness entries only)"


def render_codex_rules(allow: list[str]) -> str:
    lines = ["# generated by harness build from explicit codex.allow entries in harness.yaml"]
    for rule in allow:
        m = re.fullmatch(r"Bash\((.+?)(:\*)?\)", rule)
        if not m:
            continue
        pattern = json.dumps(m.group(1).split())
        lines.append(f'prefix_rule(pattern={pattern}, decision="allow")')
    return "\n".join(lines) + "\n"


def render_personas() -> dict[str, str]:
    out = {}
    for f in sorted((HARNESS / "agents").glob("*.md")):
        fm, body = strip_frontmatter(f.read_text())
        out[f.stem] = f"# Subagent role: {fm.get('name', f.stem)}\n\n{fm.get('description', '')}\n\n{body}"
    return out


def mcp_for(mcp: dict, scope: str, secrets: dict, style: str) -> dict:
    """Render persistent MCP configuration containing references, never credentials."""
    out = {}
    for name, s in mcp["servers"].items():
        if s.get("scope", "user") != scope and scope != "all":
            continue
        env = s.get("env", {})
        if style == "opencode":
            env_r = {k: _VAR.sub(lambda m: f"{{env:{m.group(1)}}}", v) for k, v in env.items()}
            if s["type"] == "http":
                out[name] = {"type": "remote", "url": s["url"], "enabled": True}
            else:
                out[name] = {"type": "local", "command": [s["command"], *s.get("args", [])], "enabled": True, **({"environment": env_r} if env_r else {})}
        else:
            env_r = dict(env)
            if style == "cursor":
                env_r = {key: _VAR.sub(lambda match: "${env:" + match[1] + "}", value) for key, value in env.items()}
            if s["type"] == "http":
                out[name] = {"type": "http", "url": s["url"]} if style == "claude" else {"url": s["url"]}
            else:
                d = {"command": s["command"], "args": list(s.get("args", []))}
                if style == "codex":
                    private_keys = [key for key, value in env.items() if _VAR.search(value)]
                    env_r = {key: value for key, value in env.items() if key not in private_keys}
                    forwarded = list(dict.fromkeys([*s.get("env_vars", []), *private_keys]))
                    if forwarded:
                        d["env_vars"] = forwarded
                if env_r:
                    d["env"] = env_r
                if style == "claude":
                    d = {"type": "stdio", **d}
                out[name] = d
    return out


def codex_local_mcp_args(mcp: dict, secrets: dict, cwd: Path) -> list[str]:
    """Return Codex `-c` arguments for MCPs explicitly scoped to this directory.

    Codex has a user-level MCP config, but no equivalent to Claude's per-directory
    `mcp add -s local`. The shell wrapper supplies these transient overrides only
    when its current directory is inside the configured local scope.
    """
    args = []
    cwd = cwd.resolve()
    for name, server in mcp["servers"].items():
        if server.get("scope", "user") != "local":
            continue
        root = Path(os.path.expanduser(server["cwd"])).resolve()
        if cwd != root and root not in cwd.parents:
            continue
        spec = mcp_for({"servers": {name: server}}, "all", secrets, "codex")
        if name not in spec:
            continue
        inline = tomlkit.inline_table()
        rendered_spec = dict(spec[name])
        for key, value in rendered_spec.items():
            inline[key] = value
        rendered = inline.as_string()
        args.extend(["--config", f"mcp_servers.{toml_key(name)}={rendered}"])
    return args


def toml_key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else json.dumps(name)


def codex_local_mcp_environment(mcp: dict, secrets: dict, cwd: Path) -> dict[str, str]:
    """Forward scoped secret env values without exposing them in process arguments."""
    result = {}
    for name, server in mcp.get("servers", {}).items():
        if server.get("scope", "user") != "local" or not cwd.resolve().is_relative_to(Path(server["cwd"]).expanduser().resolve()):
            continue
        for key, value in server.get("env", {}).items():
            if not isinstance(value, str) or not _VAR.search(value):
                continue
            try:
                resolved = subst(value, secrets, strict=True)
            except KeyError as exc:
                raise ValueError(f"local MCP server {name}: missing environment variable {exc.args[0]}") from None
            if key in result and result[key] != resolved:
                raise ValueError(f"local MCP servers require conflicting values for {key}; use unique environment variable names")
            result[key] = resolved
    return result


def scoped_mcp(mcp: dict, cwd: Path) -> dict:
    return {name: server for name, server in mcp.get("servers", {}).items()
            if server.get("scope", "user") == "user" or
            server.get("scope") == "local" and cwd.resolve().is_relative_to(Path(server["cwd"]).expanduser().resolve())}


def mcp_environment(mcp: dict, secrets: dict, cwd: Path, cli: str) -> dict[str, str]:
    """Supply only variables referenced by MCP servers in the selected workspace."""
    result = {}
    def add(name, value):
        if name in result and result[name] != value:
            raise ValueError(f"MCP servers require conflicting values for {name}; use unique environment variable names")
        result[name] = value
    for name, server in scoped_mcp(mcp, cwd).items():
        try:
            for key, value in server.get("env", {}).items():
                if not _VAR.search(value):
                    continue
                if cli == "codex":
                    add(key, subst(value, secrets, strict=True))
                else:
                    for variable in _VAR.findall(value):
                        add(variable, subst("${" + variable + "}", secrets, strict=True))
            for variable in server.get("env_vars", []):
                add(variable, subst("${" + variable + "}", secrets, strict=True))
        except KeyError as exc:
            raise ValueError(f"MCP server {name}: missing environment variable {exc.args[0]}") from None
    return result


def render_opencode(h, prov: dict, mcp: dict, secrets: dict) -> tuple[str, str, dict[str, str]]:
    providers = {}
    for pname, p in prov["profiles"].items():
        if p["provider"] == "native":
            continue
        pv = {**prov["providers"][p["provider"]], **p}
        if not compatible("opencode", pv):
            continue
        base = _VAR.sub(lambda m: f"{{env:{m.group(1)}}}", pv["openai_base_url"])
        model = _VAR.sub(lambda m: f"{{env:{m.group(1)}}}", p["model"])
        entry = providers.setdefault(
            p["provider"],
            {"npm": "@ai-sdk/openai-compatible", "name": pv.get("name", p["provider"]), "options": {"baseURL": base, "apiKey": f"{{env:{pv['env_key']}}}"}, "models": {}},
        )
        entry["models"][model] = {"name": model}
        if p.get("small") and p["small"] != p["model"]:
            entry["models"][p["small"]] = {"name": p["small"]}
    conf = {
        "$schema": "https://opencode.ai/config.json",
        "instructions": [str(BUILD / "AGENTS.md")],
        "provider": providers,
        "mcp": mcp_for(mcp, "user", secrets, "opencode"),
    }
    h_timeout = h["hooks"].get("timeout", 5)
    plugin = f"""// generated by harness build — runs the same hook scripts Claude Code and Codex run (SessionStart contract).
import type {{ Plugin }} from "@opencode-ai/plugin"
const HOOKS = {json.dumps(str(RESOURCES / "hooks"))}
const HARNESS_ENV = {json.dumps({"HARNESS_HOME": str(HARNESS), "HARNESS_STATE_DIR": str(STATE), "HARNESS_BUILD_DIR": str(BUILD), "HARNESS_RESOURCE_DIR": str(RESOURCES), "HARNESS_PYTHON": sys.executable})}
const SESSION_START = {json.dumps(session_hooks(h))}
export const HarnessHooks: Plugin = async ({{ $, directory, client }}) => {{
  const LOG = process.env.HARNESS_PLUGIN_LOG
  const log = async (m: string) => {{ if (LOG) {{ try {{ await Bun.write(LOG, (await Bun.file(LOG).exists() ? await Bun.file(LOG).text() : "") + new Date().toISOString() + " " + m + "\\n") }} catch {{}} }} }}
  const run = async (rel: string, payload: object) => {{
    await log(`run ${{rel}}`)
    const proc = Bun.spawn(["bash", `${{HOOKS}}/${{rel}}`], {{ stdin: Buffer.from(JSON.stringify(payload)), stdout: "pipe", stderr: "ignore", cwd: directory, env: {{ ...process.env, ...HARNESS_ENV }} }})
    const killer = setTimeout(() => {{ try {{ proc.kill() }} catch {{}} }}, {h_timeout}000)
    try {{
      const out = (await new Response(proc.stdout).text()).trim()
      await proc.exited
      await log(`done ${{rel}} bytes=${{out.length}}`)
      if (!out) return null
      try {{ return JSON.parse(out) }} catch {{ return null }}
    }} finally {{ clearTimeout(killer) }}
  }}
  const done = new Set<string>()
  const contexts = new Map<string, string[]>()
  const sessionStart = async (sid: string) => {{
    if (done.has(sid)) return contexts.get(sid) ?? []
    done.add(sid)
    await log(`sessionStart ${{sid}} cwd=${{directory}}`)
    const ctx: string[] = []
    for (const s of SESSION_START) {{
      const res: any = await run(s, {{ hook_event_name: "SessionStart", cwd: directory, session_id: sid }})
      const add = res?.hookSpecificOutput?.additionalContext
      if (add) ctx.push(add)
      await log(`res ${{s}} ctx=${{!!add}} msg=${{!!res?.systemMessage}}`)
      if (res?.systemMessage) {{
        // headless `opencode run` has no TUI: never let the toast block the turn
        try {{ await Promise.race([client.tui.showToast({{ body: {{ message: res.systemMessage, variant: "info" }} }}), new Promise((r) => setTimeout(r, 1000))]) }} catch {{}}
      }}
    }}
    contexts.set(sid, ctx)
    return ctx
  }}
  return {{
    event: async ({{ event }}) => {{
      if (event.type !== "session.created" || process.env.HARNESS_CHAT_CLI !== "opencode" || !process.env.HARNESS_CHAT_RUN) return
      const info = event.properties.info
      if (info.parentID) return
      await run("session-start/chat-session.sh", {{ session_id: info.id, cwd: info.directory }})
    }},
    "experimental.chat.system.transform": async (input: any, output: any) => {{
      const sid = input?.sessionID
      if (!sid) return
      const ctx = await sessionStart(sid)
      await log(`transform push ${{ctx.length}}`)
      if (ctx.length) output.system.push("## Session-start hooks (harness)\\n\\n" + ctx.join("\\n\\n"))
    }},
  }}
}}
"""
    agents = {}
    for f in sorted((HARNESS / "agents").glob("*.md")):
        fm, body = strip_frontmatter(f.read_text())
        tools = [t.strip() for t in str(fm.get("tools", "")).split(",") if t.strip()]
        ro = tools and not any(t.lower() in ("edit", "write") for t in tools)
        front = {"description": fm.get("description", f.stem), "mode": "subagent"}
        if ro:
            front["tools"] = {"write": False, "edit": False}
        agents[f.stem] = "---\n" + yaml.safe_dump(front, sort_keys=False) + "---\n\n" + body
    return json.dumps(conf, indent=2) + "\n", plugin, agents


def render_litellm(prov: dict) -> str:
    ml = []
    for pname, p in prov["profiles"].items():
        if p["provider"] in ("native", "litellm"):
            continue
        pv = {**prov["providers"][p["provider"]], **p}
        if not pv.get("openai_base_url"):
            continue
        ml.append({"model_name": p["model"], "litellm_params": {"model": f"openai/{p['model']}", "api_base": pv["openai_base_url"], "api_key": f"os.environ/{pv['env_key']}"}})
    return yaml.safe_dump({"model_list": ml, "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"}}, sort_keys=False)


# ----------------------------------------------------------------------------- build

def build(check: bool) -> int:
    h, prov, mcp, envcfg = cfg()
    # Generated files carry references only; credentials are read at launch.
    secrets = {}
    out = Out(check)

    agents_md = render_agents_md(h, envcfg, prov)
    out.put("AGENTS.md", agents_md)
    if len(agents_md.encode()) > h["agents_md"]["max_bytes"]:
        print(f"warn: AGENTS.md is {len(agents_md.encode())} bytes > {h['agents_md']['max_bytes']}", file=sys.stderr)

    for name in prov["profiles"]:
        p = resolve_profile(prov, name, secrets, resolve=False)
        if p["native"]:
            continue
        out.put(f"env/{name}.env", render_env(p, h))
        if compatible("codex", p):
            out.put(f"codex/{name}.config.toml", render_codex_profile(p, h))
            if p["provider"] == "deepseek":
                out.put(f"codex/{name}.models.json", json.dumps(model_catalog(p, h, prov, envcfg), indent=2) + "\n")
    out.put("claude/CLAUDE.md", agents_md)

    out.put("cursor/harness.mdc", "---\ndescription: Shared harness instructions\nalwaysApply: true\n---\n\n" + agents_md)
    out.put("cursor/hooks.json", json.dumps(cursor_hooks(h), indent=2) + "\n")
    out.put("cursor/mcp.json", json.dumps({"mcpServers": mcp_for(mcp, "user", secrets, "cursor")}, indent=2) + "\n")
    for name, server in mcp["servers"].items():
        if server.get("scope", "user") == "local":
            out.put(f"cursor/plugins/{name}/.cursor-plugin/plugin.json", json.dumps({"name": f"harness-{name}", "version": "1.0.0", "mcpServers": "./.mcp.json"}) + "\n")
            out.put(f"cursor/plugins/{name}/.mcp.json", json.dumps({"mcpServers": mcp_for({"servers": {name: server}}, "all", secrets, "cursor")}, indent=2) + "\n")

    out.put("codex/hooks.json", json.dumps({"hooks": hook_groups(h, for_claude=False)}, indent=2) + "\n")
    out.put("codex/harness.rules", render_codex_rules(h.get("codex", {}).get("allow", [])))
    for name, text in render_personas().items():
        out.put(f"codex/personas/{name}.md", text)
    out.put("claude/hooks.json", json.dumps(hook_groups(h, for_claude=True), indent=2) + "\n")
    out.put("claude/mcp.json", json.dumps(mcp_for(mcp, "all", secrets, "claude"), indent=2) + "\n")
    oc, plugin, agents = render_opencode(h, prov, mcp, secrets)
    out.put("opencode/opencode.json", oc)
    out.put("opencode/plugins/harness-hooks.ts", plugin)
    for name, text in agents.items():
        out.put(f"opencode/agents/{name}.md", text)
    out.put("litellm.yaml", render_litellm(prov))
    out.put("MANIFEST.json", json.dumps({"files": sorted(str(p.relative_to(BUILD)) for p in out.files)}, indent=2) + "\n")

    n = out.flush()
    if check:
        for c in out.changed:
            print(f"drift: {c}")
        return 1 if n else 0
    print(f"build: {n} file(s) changed" if n else "build: up to date")
    return 0


# ----------------------------------------------------------------------------- install

def write_json_merge(path: Path, old: dict, new: dict, dry: bool) -> str:
    if old == new:
        return f"ok      {path} (harness entries unchanged)"
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            BACKUPS.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(path, BACKUPS / f"{path.parent.name}-{path.name}.{time.time_ns()}")
        atomic_write(path, json.dumps(new, indent=2) + "\n")
    return f"merged  {path} (harness entries only)"


def merge_claude_settings(h, envcfg, dry: bool) -> str:
    path = CLAUDE / "settings.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    new = json.loads(json.dumps(old))
    new["hooks"] = merge_hook_events(new.get("hooks", {}), hook_groups(h, for_claude=True))
    if h.get("hooks", {}).get("context_budget") and ("statusLine" not in new or owned_hook(new["statusLine"])):
        new["statusLine"] = statusline_spec(h)
    return write_json_merge(path, old, new, dry)


def merge_statusline(path: Path, dry: bool) -> str:
    h, *_ = cfg()
    old = json.loads(path.read_text()) if path.exists() else {}
    if not h.get("hooks", {}).get("context_budget"):
        return f"skip    {path} statusLine (context_budget disabled)"
    if "statusLine" in old and not owned_hook(old["statusLine"]):
        return f"skip    {path} statusLine (user-owned)"
    new = {**old, "statusLine": statusline_spec(h)}
    return write_json_merge(path, old, new, dry)


def merge_codex_config(h, mcp, secrets, dry: bool) -> str:
    path = CODEX / "config.toml"
    doc = tomlkit.parse(path.read_text()) if path.exists() else tomlkit.document()
    before = tomlkit.dumps(doc)
    doc["project_doc_max_bytes"] = h["codex"]["project_doc_max_bytes"]
    doc["project_doc_fallback_filenames"] = h["codex"]["project_doc_fallback_filenames"]
    servers = mcp_for(mcp, "user", secrets, "codex")
    tbl = doc.setdefault("mcp_servers", tomlkit.table())
    for name in mcp.get("servers", {}):
        tbl.pop(name, None)
    for name, spec in servers.items():
        tbl[name] = spec
    after = tomlkit.dumps(doc)
    if before == after:
        return f"ok      {path} (owned keys unchanged)"
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
        BACKUPS.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.exists():
            shutil.copy2(path, BACKUPS / f"codex-config.toml.{time.time_ns()}")
        atomic_write(path, after)
    return f"merged  {path} keys: configured mcp_servers, project_doc_max_bytes, project_doc_fallback_filenames"


def install_codex_skills(dry: bool) -> list[str]:
    """Compatibility helper; all changes use the single managed installer."""
    install("codex", ["skills"], dry)
    return []


ITEMS = {
    "claude": ["lessons-dir", "lessons-md", "lessons-archive", "soul", "agent", "agents", "skills", "claude-md", "settings", "memory", "mcp"],
    "codex": ["agents-md", "hooks", "skills", "rules", "profiles", "personas", "config"],
    "opencode": ["agents-md", "config", "plugin", "agents"],
    "cursor": ["rules", "hooks", "mcp"],
    "agents": ["skills"],
}


def install(target: str, items: list[str], dry: bool) -> int:
    """Compatibility entry point for the single receipt-based installer."""
    from .installation import install as install_managed
    return install_managed(target, items, dry)


# ----------------------------------------------------------------------------- use / doctor / models

def use(profile: str | None) -> int:
    h, prov, mcp, envcfg = cfg()
    if profile is None:
        print(active_profile())
        return 0
    p = resolve_profile(prov, profile, {})
    if not p["native"]:
        key = p["env_key"]
        if not os.environ.get(key) and not SECRETS.exists():
            print(f"note: profile '{profile}' needs {key} before launch; add it to {SECRETS} (chmod 600) or the environment")
        if "${" in json.dumps(p):
            print(f"note: profile '{profile}' has unresolved ${{VAR}} placeholders; configure them before launch")
    STATE.mkdir(parents=True, exist_ok=True)
    atomic_write(STATE / "active", profile + "\n")
    print(f"active profile: {profile}" + ("" if p["native"] else f" ({p['provider']} / {p['model']})") + " — takes effect in new sessions")
    if not p["native"] and p.get("codex_via") == "litellm":
        print("note: start your configured LiteLLM Responses API bridge before using Codex")
    return 0


def model_id(cli: str) -> int:
    h, prov, *_ = cfg()
    p = resolve_profile(prov, active_profile(), load_secrets())
    if p["native"]:
        return 0
    validate_profile(cli, p)
    print(f"{p['provider']}/{p['model']}" if cli == "opencode" else p["model"])
    return 0


def codex_local_mcp(cwd: str) -> int:
    """Print NUL-delimited Codex CLI arguments for local-scoped MCP servers."""
    _, _, mcp, _ = cfg()
    args = codex_local_mcp_args(mcp, load_secrets(), Path(cwd))
    if args:
        sys.stdout.write("\0".join(args) + "\0")
    return 0


def models(provider: str) -> int:
    h, prov, *_ = cfg()
    secrets = load_secrets()
    pv = subst_tree(prov["providers"][provider], secrets, strict=True)
    key = secrets.get(pv["env_key"]) or os.environ.get(pv["env_key"])
    if not key:
        sys.exit(f"{pv['env_key']} not set in {SECRETS}")
    req = urllib.request.Request(pv["openai_base_url"].rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    for m in data.get("data", []):
        print(m.get("id"))
    return 0


def owned_changes_present(before, after, current) -> bool:
    """Check installation deltas without requiring unrelated user values to match."""
    from .ownership import MISSING
    if before == after:
        return True
    if after == MISSING:
        return current == MISSING
    if isinstance(after, dict):
        if not isinstance(current, dict) or current == MISSING:
            return False
        original = before if isinstance(before, dict) and before != MISSING else {}
        return all(owned_changes_present(original.get(key, MISSING), after.get(key, MISSING), current.get(key, MISSING))
                   for key in original.keys() | after.keys())
    if isinstance(after, list):
        if not isinstance(current, list):
            return False
        original = before if isinstance(before, list) else []
        added = [value for value in after if value not in original]
        removed = [value for value in original if value not in after]
        return all(value in current for value in added) and all(value not in current for value in removed)
    return current == after


def launcher_status() -> tuple[str, str]:
    """('ok'|'fail'|'info', message) for the package launcher -> PATH seam.

    uv and pipx write launchers into the user bin directory, and package
    installation never edits shell startup files, so nothing else puts that
    directory on PATH. 'info' means the check does not apply here.
    """
    launchers = HOME / ".local/bin"
    names = sorted(name for name in ("harness", "harness-subagent") if (launchers / name).exists())
    if not names:
        return "info", f"no package launcher in {launchers}; a checkout or module run needs no PATH entry"
    if not os.environ.get("PATH"):
        return "info", "PATH is unset in this environment; skipping the launcher check"
    entries = {Path(part).expanduser().resolve() for part in os.environ["PATH"].split(os.pathsep) if part}
    reachable = launchers.resolve() in entries
    found = shutil.which("harness")
    if not reachable and found and Path(found).resolve() == (launchers / "harness").resolve():
        reachable = True  # the same launcher is exposed from another directory on PATH
    if reachable:
        return "ok", f"{launchers}: package launcher reachable on PATH"
    return "fail", (f"{launchers} is not on PATH, so `harness` fails with 'command not found' in new shells; "
                    f'add: export PATH="{launchers}:$PATH"')


def doctor(cwd: str | None = None, target: str | None = None) -> int:
    """Inspect generated files and only integrations recorded as installed."""
    from .ownership import load_manifest, snapshot, MISSING
    h, prov, mcp, envcfg = cfg()
    secrets = load_secrets()
    bad = 0
    def report(ok, message):
        nonlocal bad
        bad += not ok
        print(("ok   " if ok else "FAIL ") + message)
    report(build(check=True) == 0, "generated configuration is current (run harness build to repair drift)")
    state, message = launcher_status()
    if state == "info":
        print(f"info {message}")
    else:
        report(state == "ok", message)
    manifest = load_manifest()
    installed_targets = set(manifest.get("targets", {}))
    receipt_path = STATE / "installation.json"
    if receipt_path.exists():
        from .managed import get, parse
        receipt = json.loads(receipt_path.read_text())
        installed_targets.update(receipt.get("targets", []))
        for entry in receipt.get("entries", {}).values():
            if target and target not in entry.get("targets", []):
                continue
            path, kind = Path(entry["path"]), entry["kind"]
            try:
                if kind == "link":
                    present = path.is_symlink() and os.readlink(path) == entry["installed"] and path.exists()
                elif kind == "file":
                    present = path.is_file() and not path.is_symlink() and path.read_text() == entry["installed"]
                elif kind == "block":
                    present = path.is_file() and path.read_text().count(entry["installed"]) == 1
                elif kind in ("value", "item", "removed"):
                    exists, value = get(parse(path.read_text(), entry["fmt"]), entry["keys"]) if path.is_file() else (False, None)
                    present = not exists if kind == "removed" else exists and (value == entry["installed"] if kind == "value" else isinstance(value, list) and entry["item"] in value)
                else:
                    present = False
                report(present, f"{path}: installed {kind}")
            except (OSError, ValueError, TypeError) as exc:
                report(False, f"{path}: {exc}")
    for installed in sorted(installed_targets | ({target} if target else set())):
        if target and installed != target:
            continue
        if installed in ADAPTERS:
            try:
                report(True, f"{installed} executable: {executable(installed, h)}")
            except FileNotFoundError as exc:
                report(False, str(exc))
        for filename, entry in manifest.get("targets", {}).get(installed, {}).items():
            current, after = snapshot(Path(filename)), entry["after"]
            if "document" in current and "document" in after:
                present = owned_changes_present(entry["before"].get("document", MISSING), after["document"], current["document"])
                report(present, f"{filename}: installed entries")
            else:
                report(current == after, f"{filename}: installed content")
    if target:
        report(target in installed_targets, f"{target}: installation receipt exists")
    elif not installed_targets:
        print("info no integrations installed; use harness install <target>")
    if SECRETS.exists():
        report((SECRETS.stat().st_mode & 0o077) == 0, f"{SECRETS} permissions restrict group/other access")
    active = active_profile()
    profile = resolve_profile(prov, active, secrets)
    if not profile["native"]:
        key = profile.get("codex_bridge_env_key", "LITELLM_MASTER_KEY") if target == "codex" and profile.get("codex_via") == "litellm" else profile["env_key"]
        report(bool(secrets.get(key) or os.environ.get(key)), f"active profile {active}: {key} configured")
    if target in ADAPTERS:
        try:
            validate_profile(target, profile)
            report(True, f"active profile {active}: compatible with {target}")
        except ValueError as exc:
            report(False, str(exc))
    print(f"info active profile: {active}")
    generated = BUILD / "AGENTS.md"
    if generated.exists():
        size = generated.stat().st_size
        report(size <= h["agents_md"]["max_bytes"], f"AGENTS.md size {size} <= {h['agents_md']['max_bytes']}")
        if cwd:
            for name in ("AGENTS.override.md", "AGENTS.md", *h["codex"]["project_doc_fallback_filenames"]):
                local = Path(cwd) / name
                if local.is_file():
                    size += local.stat().st_size
                    break
            report(size <= h["codex"]["project_doc_max_bytes"], f"instruction budget for {cwd}: {size} bytes")
    for directory in sorted((HARNESS / "skills").glob("*")):
        skill = directory / "SKILL.md"
        if skill.is_file():
            fm, _ = strip_frontmatter(skill.read_text())
            name, desc = str(fm.get("name", "")), str(fm.get("description", ""))
            valid = name == directory.name and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) and len(name) <= 64 and 1 <= len(desc) <= 1024 and not fm.get("_yaml_error")
            report(bool(valid), f"skill {directory.name}: valid frontmatter")
    return int(bool(bad))


def opencode_runtime_mcp(mcp: dict, secrets: dict, cwd: Path) -> dict:
    """Resolve scoped MCP credentials in configuration carried through the environment."""
    selected = scoped_mcp(mcp, cwd)
    rendered = mcp_for({"servers": selected}, "all", secrets, "opencode")
    for name, spec in rendered.items():
        if spec.get("type") == "local" and selected[name].get("env"):
            try:
                spec["environment"] = subst_tree(selected[name]["env"], secrets, strict=True)
            except KeyError as exc:
                raise ValueError(f"MCP server {name}: missing environment variable {exc.args[0]}") from None
    return rendered


def launch_args(cli: str, args: list[str], profile: str | None = None, *, cwd: Path | None = None) -> tuple[list[str], dict[str, str]]:
    """Resolve the same provider for interactive chats, direct runs and workers."""
    if cli not in ADAPTERS:
        raise ValueError(f"unknown CLI {cli!r}; choose {', '.join(ADAPTERS)}")
    cwd = Path(cwd) if cwd is not None else Path.cwd()
    h, providers, mcp, envcfg = cfg()
    selected_name = profile if profile is not None else active_profile()
    selected = resolve_profile(providers, selected_name, {})
    needs_mcp_secrets = any(server.get("env_vars") or any(_VAR.search(value) for value in server.get("env", {}).values()) for server in scoped_mcp(mcp, cwd).values())
    secrets = load_secrets() if not selected["native"] or needs_mcp_secrets else {}
    selected = resolve_profile(providers, selected_name, secrets)
    validate_profile(cli, selected)
    env = environment()
    if env.get("HARNESS_PROVIDER") not in (None, "native"):
        env.pop("OPENCODE_CONFIG_CONTENT", None)
    # Inherited provider settings must not change the selected session backend.
    # Native settings on disk remain untouched.
    for key in list(env):
        if key.startswith(("ANTHROPIC_", "OPENAI_", "CODEX_API_", "CLAUDE_CODE_USE_", "CURSOR_API_")) or key in ("HARNESS_MODEL", "HARNESS_SMALL_MODEL", "HARNESS_PROVIDER", "CLAUDE_CODE_SUBAGENT_MODEL"):
            env.pop(key)
    env["HARNESS_PROFILE"] = selected["profile"]
    env["HARNESS_PROVIDER"] = selected["provider"]
    command = [executable(cli, h)]
    has_model = any(arg in ("--model", "-m") or arg.startswith("--model=") for arg in args)
    if not selected["native"]:
        if "${" in json.dumps(selected):
            raise ValueError(f"profile {selected['profile']} has unresolved environment placeholders")
        bridge = cli == "codex" and selected.get("codex_via") == "litellm" and selected["provider"] != "litellm"
        key = selected.get("codex_bridge_env_key", "LITELLM_MASTER_KEY") if bridge else selected["env_key"]
        credential = os.environ.get(key) or secrets.get(key)
        if not credential:
            raise ValueError(f"profile {selected['profile']} requires {key} in {SECRETS} or the environment")
        # Never forward unrelated values from secrets.env to an agent process.
        env[key] = credential
        env["HARNESS_MODEL"] = selected["model"]
        if cli == "claude":
            env.update({"ANTHROPIC_BASE_URL": selected["anthropic_base_url"], "ANTHROPIC_AUTH_TOKEN": credential,
                        "ANTHROPIC_MODEL": selected["model"], "CLAUDE_CODE_SUBAGENT_MODEL": selected["model"],
                        "ANTHROPIC_DEFAULT_OPUS_MODEL": selected["model"], "ANTHROPIC_DEFAULT_SONNET_MODEL": selected["model"],
                        "ANTHROPIC_DEFAULT_HAIKU_MODEL": selected.get("small", selected["model"])})
            if not has_model:
                command += ["--model", selected["model"]]
        elif cli == "codex":
            if selected["provider"] == "deepseek":
                catalog_path = BUILD / "codex" / f"{selected['profile']}.models.json"
                catalog_text = json.dumps(model_catalog(selected, h, providers, envcfg), indent=2) + "\n"
                if not catalog_path.exists() or catalog_path.read_text() != catalog_text:
                    atomic_write(catalog_path, catalog_text)
            overlay = tomlkit.parse(render_codex_profile(selected, h)).unwrap()
            def overrides(mapping, prefix=""):
                for name, value in mapping.items():
                    path = prefix + toml_key(name)
                    if isinstance(value, dict):
                        yield from overrides(value, path + ".")
                    else:
                        yield path, value
            for name, value in overrides(overlay):
                if name == "model" and has_model:
                    continue
                command += ["-c", f"{name}={tomlkit.item(value).as_string()}"]
        elif cli == "opencode":
            conf, _, _ = render_opencode(h, providers, mcp, secrets)
            content = json.loads(conf)
            content["mcp"] = opencode_runtime_mcp(mcp, secrets, cwd)
            content["provider"][selected["provider"]]["options"]["apiKey"] = credential
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(content)
            if not has_model:
                command += ["--model", f"{selected['provider']}/{selected['model']}"]
    elif cli == "claude" and h["claude"].get("model") and not has_model:
        command += ["--model", h["claude"]["model"]]
    if cli == "opencode" and selected["native"]:
        runtime = opencode_runtime_mcp(mcp, secrets, cwd)
        if runtime:
            existing = json.loads(env.get("OPENCODE_CONFIG_CONTENT", "{}"))
            existing.setdefault("mcp", {}).update(runtime)
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(existing)
    if cli == "codex":
        command += codex_local_mcp_args(mcp, secrets, cwd)
    runtime_mcp = mcp_environment(mcp, secrets, cwd, cli)
    for key, value in runtime_mcp.items():
        provider_variable = key.startswith(("ANTHROPIC_", "OPENAI_", "CODEX_API_", "CLAUDE_CODE_", "CURSOR_API_"))
        protected = provider_variable or key.startswith("HARNESS_") or key == selected.get("env_key")
        if (selected["native"] and provider_variable) or (protected and key in env and env[key] != value):
            raise ValueError(f"MCP environment variable {key} conflicts with the selected provider; use a unique name")
        env[key] = value
    return command + args, env


# ----------------------------------------------------------------------------- main

def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "chat":
        from .chat import main as chat_main
        try:
            return chat_main(argv[1:])
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            sys.exit(f"harness chat: {exc}")
    ap = argparse.ArgumentParser(prog="harness", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("--check", action="store_true")
    i = sub.add_parser("install"); i.add_argument("target", choices=list(ITEMS)); i.add_argument("items", nargs="*"); i.add_argument("--dry-run", action="store_true")
    u = sub.add_parser("use"); u.add_argument("profile", nargs="?")
    d = sub.add_parser("doctor"); d.add_argument("--cwd"); d.add_argument("--target", choices=list(ADAPTERS))
    m = sub.add_parser("models"); m.add_argument("provider")
    mi = sub.add_parser("model-id"); mi.add_argument("cli", choices=["claude", "codex", "opencode"])
    clm = sub.add_parser("codex-local-mcp"); clm.add_argument("--cwd", required=True)
    sub.add_parser("cursor-plugins")
    sub.add_parser("items")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        return build(a.check)
    if a.cmd == "install":
        return install(a.target, a.items, a.dry_run)
    if a.cmd == "use":
        return use(a.profile)
    if a.cmd == "doctor":
        return doctor(a.cwd, a.target)
    if a.cmd == "models":
        return models(a.provider)
    if a.cmd == "model-id":
        return model_id(a.cli)
    if a.cmd == "codex-local-mcp":
        return codex_local_mcp(a.cwd)
    if a.cmd == "cursor-plugins":
        event = json.load(sys.stdin)
        print(json.dumps({"pluginPaths": cursor_plugins(cfg()[2], event.get("workspace_roots", []))}))
        return 0
    if a.cmd == "items":
        for t, its in ITEMS.items():
            print(f"{t}: {' '.join(its)}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
