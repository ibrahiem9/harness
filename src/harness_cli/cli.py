"""User-facing package lifecycle and compatibility entry points."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import __version__
from .paths import CONFIG, STATE, BUILD, RESOURCES, TEMPLATES, DATA, environment


def initialize():
    created = 0
    for source in sorted(TEMPLATES.rglob("*")):
        if not source.is_file():
            continue
        dest = CONFIG / source.relative_to(TEMPLATES)
        if dest.exists() or dest.is_symlink():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(dest, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            stream.write(source.read_text())
        created += 1
    for name in ("skills", "agents"):
        (CONFIG / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    print(f"Initialized {CONFIG}: {created} new files; existing files preserved.")
    print("Next: harness install <claude|codex|cursor|opencode> --dry-run; harness chat <cli>")
    return 0


def migrate(source: Path, apply=False, receipts=(), state_from=None, memory_map=None):
    from .migration import import_receipts
    from .memory import migration_files, validate_target, validate_pending
    source = source.expanduser().resolve()
    if not (source / "harness.yaml").is_file():
        raise ValueError(f"No harness.yaml in {source}")
    if source == CONFIG or CONFIG.is_relative_to(source) or source.is_relative_to(CONFIG):
        raise ValueError("Migration requires separate, non-overlapping source and destination directories; use migrate-receipts for in-place ownership upgrades")
    if CONFIG.exists() and (not CONFIG.is_dir() or any(CONFIG.iterdir())):
        raise ValueError(f'Destination configuration must be empty: {CONFIG}')
    for receipt in receipts:
        if not receipt.expanduser().exists():
            raise ValueError(f'Receipt source does not exist: {receipt}')
    names = ("harness.yaml", "providers.yaml", "mcp.yaml", "config.yaml", "instructions", "skills", "agents")
    selected = [source / name for name in names if (source / name).exists() or (source / name).is_symlink()]
    memory_files = migration_files(json.loads(memory_map.read_text())) if memory_map else {}
    copies = {}
    for path in selected:
        if path.is_symlink():
            raise ValueError(f'Migration refuses symlinks; resolve explicitly: {path}')
        candidates = path.rglob('*') if path.is_dir() else [path]
        for item in candidates:
            if item.is_symlink():
                raise ValueError(f'Migration refuses symlinks; resolve explicitly: {item}')
            if item.is_file() and not any(part in ('.git', '__pycache__', 'node_modules', '.venv') for part in item.relative_to(source).parts) and item.suffix != '.env':
                copies[CONFIG / item.relative_to(source)] = item
    if state_from:
        state_from = state_from.expanduser().resolve(strict=True)
        if state_from == STATE or STATE.is_relative_to(state_from) or state_from.is_relative_to(STATE):
            raise ValueError('State migration requires separate, non-overlapping directories')
        # Preserve sessions, handoff artifacts and selection; receipts use adapters.
        for name in ('chat', 'handoffs', 'active', 'active-profile'):
            path = state_from / name
            if path.is_symlink():
                raise ValueError(f'State migration refuses symlinks: {path}')
            for item in (path.rglob('*') if path.is_dir() else [path]):
                if item.is_symlink():
                    raise ValueError(f'State migration refuses symlinks: {item}')
                if item.is_file():
                    copies[STATE / item.relative_to(state_from)] = item
    copies.update(memory_files)
    validate_pending(copies)
    for target, original in copies.items():
        root = next(root for root in (CONFIG, STATE, DATA) if target.is_relative_to(root))
        validate_target(target, root)
        if target.exists() and (not target.is_file() or target.read_bytes() != original.read_bytes()):
            raise ValueError(f'Migration would overwrite existing data: {target}')
    sources = [source, *receipts, *([state_from] if state_from else [])]
    import_receipts(sources, dry=True)
    print(f'{"Copy" if apply else "Preview"} configuration: {source} -> {CONFIG}')
    for target, original in copies.items():
        print(f'  {original} -> {target}')
    print('Secrets and source files are preserved in place; legacy memory requires --memory-map.')
    if not apply:
        print('Use --apply to copy the reviewed migration.')
        return 0
    if CONFIG.exists() and any(CONFIG.iterdir()):
        raise ValueError(f'Destination configuration must be empty: {CONFIG}')
    for target, original in copies.items():
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(original, target)
        target.chmod(0o600)
    import_receipts(sources, dry=False)
    return initialize()


def helper(name, args):
    if name == "harness-subagent":
        from .worker import main
        return main(args)
    if name == "memsync":
        from .memory import sync_main
        return sync_main(args)
    interpreter = sys.executable if name == "memsync" else "bash"
    return subprocess.run([interpreter, str(RESOURCES / "bin" / name), *args], env=environment()).returncode


def handoff_main():
    return helper("handoff", sys.argv[1:])


def memsync_main():
    return main(["memsync", *sys.argv[1:]])


def subagent_main():
    return main(["subagent", *sys.argv[1:]])


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--version"]:
        print(f"harness {__version__}")
        return 0
    parser = argparse.ArgumentParser(prog="harness", description="Shared agent configuration and resumable cross-CLI sessions")
    subs = parser.add_subparsers(dest="command")
    subs.add_parser("init", help="Create neutral user configuration without overwriting existing files")
    p = subs.add_parser("migrate", help="Preview or copy a legacy configuration into an empty destination")
    p.add_argument("--from", dest="source", type=Path, required=True)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--receipt", action="append", type=Path, default=[], help="Explicit old receipt or data directory")
    p.add_argument("--state-from", type=Path, help="Old package state directory containing sessions")
    p.add_argument("--memory-map", type=Path, help="JSON map of legacy memory directories to project directories")
    p = subs.add_parser("migrate-receipts", help="Preview/import ownership for an existing configuration")
    p.add_argument("--from", dest="sources", type=Path, action="append", required=True)
    p.add_argument("--apply", action="store_true")
    p = subs.add_parser("migrate-knowledge", help="Preview/copy explicitly mapped project memory and lessons")
    p.add_argument("--memory-map", type=Path)
    p.add_argument("--lessons-from", type=Path)
    p.add_argument("--apply", action="store_true")
    p = subs.add_parser("memory-path", help="Print this repository's isolated knowledge path")
    p.add_argument("--cwd", default=os.getcwd())
    subs.add_parser("lessons-path")
    subs.add_parser("memory-hook")
    p = subs.add_parser("rollback", help="Compatibility alias for uninstall all")
    p.add_argument("--dry-run", action="store_true")
    p = subs.add_parser("uninstall", help="Undo unchanged harness-owned integrations")
    p.add_argument("target", choices=["claude", "codex", "cursor", "opencode", "agents", "all"])
    p.add_argument("--dry-run", action="store_true")
    p = subs.add_parser("shell", help="Print optional Bash/Zsh wrappers")
    p.add_argument("shell", choices=["bash", "zsh"])
    subs.add_parser("paths", help="Print resolved configuration, state, and resource paths")
    for name in ("build", "install", "use", "doctor", "models", "model-id", "items", "codex-local-mcp", "cursor-plugins", "chat", "issues", "run", "launch", "handoff", "memsync", "subagent"):
        subs.add_parser(name, add_help=False)
    if not args or args[0] in ("-h", "--help"):
        parser.print_help()
        return 0
    try:
        if args[0] == "issues":
            from .issues import main as issues_main
            return issues_main(args[1:])
        if args[0] in ("handoff", "memsync", "subagent"):
            return helper({"subagent": "harness-subagent"}.get(args[0], args[0]), args[1:])
        if args[0] in ("init", "migrate", "migrate-receipts", "migrate-knowledge", "uninstall", "rollback", "shell", "paths", "memory-path", "lessons-path", "memory-hook"):
            parsed = parser.parse_args(args)
            if parsed.command == "init":
                return initialize()
            if parsed.command == "migrate":
                return migrate(parsed.source, parsed.apply, parsed.receipt, parsed.state_from, parsed.memory_map)
            if parsed.command == "migrate-knowledge":
                from .memory import migrate_knowledge
                return migrate_knowledge(parsed.memory_map, parsed.lessons_from, parsed.apply)
            if parsed.command == "migrate-receipts":
                from .migration import import_receipts
                if not all(p.exists() for p in parsed.sources):
                    raise ValueError('Receipt source does not exist')
                return import_receipts(parsed.sources, dry=not parsed.apply)
            if parsed.command in ("uninstall", "rollback"):
                from .ownership import uninstall
                return uninstall('all' if parsed.command == 'rollback' else parsed.target, parsed.dry_run)
            if parsed.command == 'memory-path':
                from .memory import project_path
                print(project_path(parsed.cwd))
                return 0
            if parsed.command == 'lessons-path':
                print(DATA / 'lessons')
                return 0
            if parsed.command == 'memory-hook':
                from .memory import memory_hook
                return memory_hook()
            if parsed.command == "shell":
                print((RESOURCES / "shell/harness.sh").read_text(), end="")
                return 0
            if parsed.command == "paths":
                print(json.dumps({"config": str(CONFIG), "state": str(STATE), "build": str(BUILD), "resources": str(RESOURCES), "data": str(DATA)}, indent=2))
                return 0
        from . import core
        if args[0] == "launch":
            from .launch import main as launch_main
            return launch_main(args[1:])
        if args[0] == "run":
            if len(args) < 2 or args[1] in ("-h", "--help"):
                print("usage: harness run <claude|codex|cursor|opencode> [native CLI arguments ...]")
                return 0 if len(args) > 1 else 2
            command, env = core.launch_args(args[1], args[3:] if args[2:3] == ["--"] else args[2:])
            os.execvpe(command[0], command, env)
            return 0
        if args[0] == "install" and not any(a in ("--help", "-h") for a in args):
            ip = argparse.ArgumentParser(prog="harness install")
            ip.add_argument("target", choices=list(core.ITEMS))
            ip.add_argument("items", nargs="*")
            ip.add_argument("--dry-run", action="store_true")
            parsed = ip.parse_args(args[1:])
            from .installation import install
            return install(parsed.target, parsed.items, parsed.dry_run)
        return core.main(args)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"harness: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
