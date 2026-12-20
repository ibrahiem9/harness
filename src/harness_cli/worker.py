"""Bounded worker dispatch using the same provider runtime as chat and run."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import sys

from .paths import CONFIG, RESOURCES


def main(argv=None):
    words = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if '--' in words:
        boundary = words.index('--')
        words, extra = words[:boundary], words[boundary + 1:]
    parser = argparse.ArgumentParser(prog='harness-subagent')
    parser.add_argument('role')
    parser.add_argument('prompt')
    parser.add_argument('--cli', choices=['codex', 'claude', 'opencode', 'cursor'])
    parser.add_argument('--profile')
    parser.add_argument('--sandbox', choices=['read-only', 'workspace-write'], default='read-only')
    args = parser.parse_args(words)
    from . import core
    if not re.fullmatch(r'[a-z0-9-]+', args.role):
        raise ValueError('invalid role')
    if args.role == 'explore':
        persona = 'Explore the repository read-only. Report findings with file references. Follow repository instructions.'
    elif args.role == 'worker':
        persona = 'Complete the assigned task within its scope and permissions. Follow repository instructions, preserve unrelated work, and return findings or changes with relevant verification and limitations.'
    else:
        path = next((p for p in (CONFIG / 'agents' / (args.role + '.md'),) if p.is_file()), None)
        if path is None:
            raise ValueError(f'unknown role: {args.role}')
        _, persona = core.strip_frontmatter(path.read_text())
    h, providers, _, _ = core.cfg()
    profile = args.profile if args.profile is not None else core.active_profile()
    spec = core.resolve_profile(providers, profile, {})
    cli = args.cli or os.environ.get('HARNESS_CLI') or spec.get('cli')
    if cli is None:
        for candidate in core.ADAPTERS:
            try:
                core.executable(candidate, h)
                cli = candidate
                break
            except FileNotFoundError:
                pass
    if cli is None:
        raise ValueError('no supported CLI found')
    prompt = f'Role instructions (follow repository AGENTS.md):\n{persona}\n\nTask:\n{args.prompt}'
    if cli == 'codex':
        native_args = ['exec', '--sandbox', args.sandbox, *extra, prompt]
    elif cli == 'claude':
        native_args = ['-p', '--append-system-prompt', persona, *extra, args.prompt]
    elif cli == 'cursor':
        native_args = ['--print', '--sandbox', 'enabled', *(['--mode', 'ask'] if args.sandbox == 'read-only' else []), *extra, prompt]
    elif cli == 'opencode':
        native_args = ['run', *extra, prompt]
    else:
        raise ValueError(f'unsupported CLI: {cli}')
    command, env = core.launch_args(cli, native_args, profile=profile)
    # Non-interactive Codex must not wait on an open, silent stdin.
    if not sys.stdin.isatty():
        with open(os.devnull) as null:
            os.dup2(null.fileno(), 0)
    os.execvpe(command[0], command, env)
