"""A single conservative installer for package and checkout entry points."""
from __future__ import annotations

import contextlib
import copy
import io
import json
from pathlib import Path
import re
import sys

import tomlkit

from . import core
from .managed import Installation, rollback
from .paths import STATE, RESOURCES, CONFIG


def selected_skills(h):
    names = h.get('skills', {}).get('enabled', ['planning', 'testing', 'lessons'])
    if not isinstance(names, list):
        raise ValueError('skills.enabled must be a list')
    result = []
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9]+(-[a-z0-9]+)*', name):
            raise ValueError(f'Invalid skill name: {name!r}')
        path = next((root / name for root in (CONFIG / 'skills', RESOURCES / 'skills', RESOURCES / 'library')
                     if (root / name / 'SKILL.md').is_file()), None)
        if path is None:
            raise ValueError(f'Skill {name!r} is not bundled or installed in {CONFIG / "skills"}')
        if path not in result:
            result.append(path)
    return result


def render():
    """Use the shared renderers without touching cache files, even on a fresh home."""
    files = {}
    original = core.Out
    class Collected(original):
        def flush(self):
            files.update(self.files)
            return 0
    try:
        core.Out = Collected
        with contextlib.redirect_stdout(io.StringIO()):
            core.build(False)
    finally:
        core.Out = original
    return files


def retire_checkout_launchers(tx):
    """Retire imported checkout startup entries without touching package launchers."""
    if not tx.receipt.get('migrations'):
        return
    launchers = {str(core.HOME / '.local/bin' / name) for name in ('harness', 'harness-subagent')}
    for key, entry in list(tx.receipt['entries'].items()):
        filename = entry['path']
        is_launcher = entry['kind'] == 'link' and filename in launchers
        is_shell = entry['kind'] == 'block' and entry.get('label') == 'shell' and filename == str(core.HOME / '.zshrc')
        if not is_launcher and not is_shell:
            continue
        path = Path(filename)
        current = tx.current(path)
        original = tx.receipt['originals'][filename]
        sole_entry = sum(other['path'] == filename for other in tx.receipt['entries'].values()) == 1
        if current == tx.receipt['last'].get(filename) and sole_entry:
            tx.plan(path, copy.deepcopy(original))
        elif is_shell and 'text' in current and current['text'].count(entry['installed']) == 1:
            tx.plan(path, {**current, 'text': current['text'].replace(entry['installed'], '', 1)})
        elif is_shell and current != original:
            tx.conflict(f'{path}: modified legacy shell block preserved; remove it explicitly')
            continue
        print(('DRY ' if tx.dry else '') + f'retire checkout startup ownership: {path}')
        # A replacement uv/pipx symlink or executable belongs to that installer.
        # Retain historical evidence, while relinquishing active ownership.
        tx.receipt.setdefault('retired', {})[key] = {'entry': copy.deepcopy(entry), 'original': copy.deepcopy(original)}
        del tx.receipt['entries'][key]
        if not any(other['path'] == filename for other in tx.receipt['entries'].values()):
            tx.receipt['originals'].pop(filename, None)
            tx.receipt['last'].pop(filename, None)
            if filename in tx.receipt.get('preserve_user_edits', []):
                tx.receipt['preserve_user_edits'].remove(filename)
    tx.receipt['targets'] = sorted({target for entry in tx.receipt['entries'].values() for target in entry['targets']})


def install(target, items=None, dry=False):
    if target not in core.ITEMS:
        raise ValueError(f'Unknown installation target: {target}')
    items = items or core.ITEMS[target]
    unknown = set(items) - set(core.ITEMS[target])
    if unknown:
        raise ValueError(f'Unknown items for {target}: {", ".join(sorted(unknown))}')
    h, providers, mcp, _ = core.cfg()
    skills = selected_skills(h)
    files = render()
    tx = Installation(STATE, dry)
    for name in ('installations.json', 'install-manifest.json'):
        legacy = STATE / name
        if legacy.is_file() and json.loads(legacy.read_text()).get('targets'):
            if str(legacy.resolve()) not in tx.receipt.get('migrations', {}):
                raise ValueError(f'Existing installation receipt requires explicit migration: {legacy}')
    retire_checkout_launchers(tx)
    # Cache files are shared dependencies, owned by each installed target.
    for path, content in files.items():
        tx.file(path, content, target)
    # Persistent configuration keeps credential references; runtime resolves them.
    secrets = {}
    def generated(name):
        return files[core.BUILD / name]
    def directory(destination, source):
        if source.is_dir():
            for child in sorted(source.iterdir()):
                tx.link(destination / child.name, child, target)
            tx.prune_links(destination, target)
    def instructions(path):
        # A migrated package installation may already own a whole-file alias.
        # Keep that ownership shape so its original file is still reversible.
        key, old = tx.entry(path, 'link', target)
        if old and path.is_symlink():
            tx.link(path, core.BUILD / 'AGENTS.md', target)
        else:
            tx.block(path, generated('AGENTS.md'), 'instructions', target)
    for item in items:
        if item == 'memory':
            print('Memory synchronization is opt-in; use an explicit project identity mapping.')
            continue
        if item == 'skills':
            root = {'codex': core.AGENTS_DIR, 'agents': core.AGENTS_DIR,
                    'claude': core.CLAUDE, 'opencode': core.OPENCODE}.get(target, core.CURSOR) / 'skills'
            _, legacy_root = tx.entry(root, 'link', target)
            if legacy_root and root.is_symlink():
                tx.link(root, CONFIG / 'skills', target)
                root = CONFIG / 'skills'
            for skill in skills:
                other = core.CODEX / 'skills' / skill.name
                if target in ('codex', 'agents') and (other.exists() or other.is_symlink()):
                    tx.conflict(f'{other}: existing skill name; preserved')
                    continue
                if root / skill.name != skill:
                    tx.link(root / skill.name, skill, target)
            tx.prune_links(root, target)
        elif target == 'codex':
            if item == 'agents-md':
                instructions(core.CODEX / 'AGENTS.md')
            elif item == 'hooks':
                tx.merge(core.CODEX / 'hooks.json', json.loads(generated('codex/hooks.json')), 'json', target)
            elif item == 'config':
                conf = {key: value for key, value in h['codex'].items() if key not in ('allow', 'reasoning', 'executable', 'command')}
                if core.hook_groups(h, for_claude=False):
                    conf.setdefault('features', {})['hooks'] = True
                conf['mcp_servers'] = core.mcp_for(mcp, 'user', secrets, 'codex')
                tx.merge(core.CODEX / 'config.toml', conf, 'toml', target)
            elif item == 'profiles':
                for name in providers['profiles']:
                    path = core.BUILD / f'codex/{name}.config.toml'
                    if path in files:
                        tx.merge(core.CODEX / f'harness_{name}.config.toml', tomlkit.parse(files[path]), 'toml', target)
            elif item == 'rules':
                if generated('codex/harness.rules').strip():
                    tx.link(core.CODEX / 'rules/harness.rules', core.BUILD / 'codex/harness.rules', target)
        elif target == 'claude':
            if item == 'claude-md':
                instructions(core.CLAUDE / 'CLAUDE.md')
            elif item == 'settings':
                desired = {'hooks': core.hook_groups(h, for_claude=True)}
                if h.get('hooks', {}).get('context_budget'):
                    desired['statusLine'] = core.statusline_spec(h)
                tx.merge(core.CLAUDE / 'settings.json', desired, 'json', target)
            elif item == 'mcp':
                desired = {'mcpServers': core.mcp_for(mcp, 'user', secrets, 'claude')}
                for name, server in mcp['servers'].items():
                    if server.get('scope') == 'local':
                        cwd = str(Path(server['cwd']).expanduser().resolve())
                        desired.setdefault('projects', {}).setdefault(cwd, {})['mcpServers'] = core.mcp_for({'servers': {name: server}}, 'all', secrets, 'claude')
                tx.merge(core.HOME / '.claude.json', desired, 'json', target)
            elif item == 'agents':
                directory(core.CLAUDE / 'agents', CONFIG / 'agents')
            elif item in ('soul', 'agent'):
                source = CONFIG / 'instructions' / f'{item}.md'
                if source.exists():
                    tx.link(core.CLAUDE / source.name, source, target)
            # Legacy lessons items remain accepted; durable knowledge is accessed
            # using lessons-path rather than installing aliases to private files.
        elif target == 'cursor':
            if item == 'rules':
                tx.link(core.CURSOR / 'rules/harness.mdc', core.BUILD / 'cursor/harness.mdc', target)
            elif item in ('hooks', 'mcp'):
                tx.merge(core.CURSOR / f'{item}.json', json.loads(generated(f'cursor/{item}.json')), 'json', target)
                if item == 'hooks' and h.get('hooks', {}).get('context_budget'):
                    tx.merge(core.CURSOR / 'cli-config.json', {'statusLine': core.statusline_spec(h)}, 'json', target)
        elif target == 'opencode':
            if item == 'agents-md':
                instructions(core.OPENCODE / 'AGENTS.md')
            elif item == 'config':
                tx.merge(core.OPENCODE / 'opencode.json', json.loads(generated('opencode/opencode.json')), 'json', target)
            elif item == 'plugin':
                tx.link(core.OPENCODE / 'plugins/harness-hooks.ts', core.BUILD / 'opencode/plugins/harness-hooks.ts', target)
            elif item == 'agents':
                for path in files:
                    if path.parent == core.BUILD / 'opencode/agents':
                        tx.link(core.OPENCODE / 'agents' / path.name, path, target)
    status = tx.commit()
    if status == 0 and not dry:
        state, message = core.launcher_status()
        if state == 'fail':
            print(f'warn: {message}', file=sys.stderr)
    return status


def uninstall(target='all', dry=False):
    return rollback(STATE, dry=dry, target=target)
