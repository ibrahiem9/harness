"""Durable knowledge addressed only by a canonical repository/directory identity."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .paths import CONFIG, DATA


def project_identity(cwd):
    path = Path(cwd).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f'Project directory is not a directory: {path}')
    env = os.environ.copy()
    for name in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE', 'GIT_PREFIX'):
        env.pop(name, None)
    try:
        result = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'],
                                capture_output=True, text=True, env=env)
    except FileNotFoundError:
        return path
    if result.returncode == 0:
        path = Path(result.stdout.strip()).resolve()
    return path


def project_path(cwd):
    path = project_identity(cwd)
    slug = re.sub(r'[^a-zA-Z0-9_-]+', '-', path.name)[:48] or 'root'
    return DATA / 'memory' / (slug + '-' + hashlib.sha256(os.fsencode(path)).hexdigest()[:20])


def memory_hook():
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    path = project_path(data.get('cwd') or os.getcwd())
    text = f'Project memory directory: {path}. Use MEMORY.md as its index. Create it only when recording durable project facts.'
    index = path / 'MEMORY.md'
    if index.is_file():
        from .core import cfg
        limit = cfg()[0]['memory']['max_inject_bytes']
        if type(limit) is not int or limit < 0:
            raise ValueError('memory.max_inject_bytes must be a non-negative integer')
        with index.open('rb') as stream:
            text += '\n\n' + stream.read(limit).decode('utf-8', errors='ignore')
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': text}}))
    return 0


def validate_directory(directory, root):
    """Reject link traversal and file/directory collisions before any copy begins."""
    parents = [root]
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        parents.append(current)
    for parent in parents:
        if parent.is_symlink():
            raise ValueError(f'Memory destination refuses symlinks: {parent}')
        if parent.exists() and not parent.is_dir():
            raise ValueError(f'Memory destination directory conflicts with a file: {parent}')


def validate_target(target, root):
    validate_directory(target.parent, root)
    if target.is_symlink():
        raise ValueError(f'Memory destination refuses symlinks: {target}')
    if target.exists() and not target.is_file():
        raise ValueError(f'Memory destination file conflicts with a directory: {target}')


def validate_pending(files):
    for path in files:
        if any(parent in files for parent in path.parents):
            raise ValueError(f'Memory mappings have a file/directory conflict: {path}')


def migration_files(mapping):
    """An explicit JSON map links each legacy memory directory to a real project."""
    if not isinstance(mapping, dict):
        raise ValueError('Memory mapping must be an object of source directories to project directories')
    files = {}
    for source, project in mapping.items():
        source = Path(source).expanduser()
        if source.is_symlink():
            raise ValueError(f'Memory migration refuses symlinks: {source}')
        source = source.resolve(strict=True)
        if not source.is_dir():
            raise ValueError(f'Memory source is not a directory: {source}')
        destination = project_path(project)
        if source == destination or destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError('Memory source and destination must be separate')
        for path in source.rglob('*'):
            if path.is_symlink():
                raise ValueError(f'Memory migration refuses symlinks: {path}')
            if not path.is_file():
                continue
            target = destination / path.relative_to(source)
            validate_target(target, DATA)
            content = path.read_bytes()
            if target in files and files[target].read_bytes() != content:
                raise ValueError(f'Conflicting memory mapping: {target}')
            if target.exists() and (not target.is_file() or target.read_bytes() != content):
                raise ValueError(f'Existing knowledge differs: {target}')
            files[target] = path
    validate_pending(files)
    return files


def migrate_knowledge(memory_map: Path | None = None, lessons_from: Path | None = None,
                      apply=False):
    """Preview or copy explicitly selected knowledge without migrating configuration."""
    if memory_map is None and lessons_from is None:
        raise ValueError('Knowledge migration requires --memory-map or --lessons-from')
    files = {}
    if memory_map is not None:
        memory_map = Path(memory_map).expanduser()
        if memory_map.is_symlink():
            raise ValueError(f'Knowledge migration refuses symlinks: {memory_map}')
        files.update(migration_files(json.loads(memory_map.read_text())))
    if lessons_from is not None:
        source = Path(lessons_from).expanduser()
        if source.is_symlink():
            raise ValueError(f'Knowledge migration refuses symlinks: {source}')
        source = source.resolve(strict=True)
        destination = DATA / 'lessons'
        if source == destination or source.is_relative_to(destination) or destination.is_relative_to(source):
            raise ValueError('Lesson source and destination must be separate, non-overlapping paths')
        if not source.is_file() and not source.is_dir():
            raise ValueError(f'Lesson source must be a file or directory: {source}')
        for item in sorted(source.rglob('*')) if source.is_dir() else [source]:
            if item.is_symlink():
                raise ValueError(f'Knowledge migration refuses symlinks: {item}')
            if not item.is_file():
                continue
            relative = item.relative_to(source) if source.is_dir() else Path(source.name)
            target = destination / relative
            validate_target(target, DATA)
            if target.exists() and target.read_bytes() != item.read_bytes():
                raise ValueError(f'Existing knowledge differs: {target}')
            files[target] = item
    validate_pending(files)
    for target, source in sorted(files.items()):
        if target.exists():
            print(f'Already present: {target}')
            continue
        print(f'{"Copy" if apply else "Preview"} {source} -> {target}')
        if apply:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with source.open('rb') as incoming, open(target, 'xb', opener=lambda p, flags: os.open(p, flags, 0o600)) as outgoing:
                shutil.copyfileobj(incoming, outgoing)
    if not apply:
        print('Use --apply to copy the reviewed knowledge migration; sources remain unchanged.')
    return 0


def sync_main(argv=None):
    """Synchronization is opt-in, with explicit identities; never match old slugs."""
    import argparse
    parser = argparse.ArgumentParser(description=sync_main.__doc__)
    parser.add_argument('--map', type=Path, help='JSON list of {project, directory} mappings')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    from .core import cfg
    settings = cfg()[0].get('memory', {})
    enabled = settings.get('sync', False)
    if type(enabled) is not bool:
        raise ValueError('memory.sync must be a boolean')
    mappings = json.loads(args.map.read_text()) if args.map else settings.get('mappings', [])
    if not args.map and not enabled:
        print('Memory synchronization is disabled; provide --map or enable memory.sync with mappings.')
        return 0
    if not isinstance(mappings, list) or not mappings:
        raise ValueError('Memory synchronization requires explicit project/directory mappings')
    pending = {}
    for mapping in mappings:
        if not isinstance(mapping, dict) or set(mapping) != {'project', 'directory'}:
            raise ValueError('Each memory mapping requires project and directory')
        a, b = project_path(mapping['project']), Path(mapping['directory']).expanduser()
        if b.is_symlink():
            raise ValueError(f'Memory sync refuses symlinks: {b}')
        b = b.resolve()
        validate_directory(a, DATA)
        validate_directory(b, b)
        if a == b or a.is_relative_to(b) or b.is_relative_to(a):
            raise ValueError('Memory sync directories must not overlap')
        paths = set()
        for root in (a, b):
            for path in root.rglob('*'):
                if path.is_symlink():
                    raise ValueError(f'Memory sync refuses symlinks: {path}')
                if path.is_file():
                    paths.add(path.relative_to(root))
        for relative in sorted(paths):
            left, right = a / relative, b / relative
            validate_target(left, DATA)
            validate_target(right, b)
            if left.is_file() and right.is_file():
                if left.read_bytes() != right.read_bytes():
                    raise ValueError(f'Memory sync conflict; reconcile both versions: {left} and {right}')
                continue
            source, target = (left, right) if left.is_file() else (right, left)
            if target in pending and pending[target].read_bytes() != source.read_bytes():
                raise ValueError(f'Conflicting memory mappings: {target}')
            pending[target] = source
    validate_pending(pending)
    for target, source in pending.items():
        print(f'{"DRIFT" if args.check else "Copy"} {source} -> {target}')
        if not args.check:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(source, target)
            target.chmod(0o600)
    return int(args.check and bool(pending))
