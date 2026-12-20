"""Explicit, write-free previews for importing either historical receipt format.

Source receipts and backups are never modified. Imported receipts are archived
privately so ownership and original content remain reviewable after migration.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
from pathlib import Path

from .managed import Installation, write
from .paths import STATE


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f'Conflicting duplicate receipt key: {key}')
        value[key] = item
    return value


def _claim(entry):
    return {key: value for key, value in entry.items() if key != 'targets'}


def _overlap(first, second):
    if first['path'] != second['path']:
        return False
    if {first['kind'], second['kind']} & {'file', 'link'}:
        return True
    if 'block' in (first['kind'], second['kind']):
        if first['kind'] != second['kind']:
            return True
        return (first['label'] == second['label'] or first['installed'] in second['installed']
                or second['installed'] in first['installed'])
    left, right = first['keys'], second['keys']
    if left == right and first['kind'] == second['kind'] == 'item':
        return first['item'] == second['item']
    return left[:len(right)] == right or right[:len(left)] == left


def _validated(receipt):
    """Normalize entry identities and reject ambiguous or incomplete claims."""
    if not all(isinstance(receipt.get(key), dict) for key in ('entries', 'originals', 'last')):
        raise ValueError('Incomplete granular installation receipt')
    if not isinstance(receipt.get('targets'), list):
        raise ValueError('Installation receipt targets must be a list')
    entries = {}
    for entry in receipt['entries'].values():
        if not isinstance(entry, dict) or not isinstance(entry.get('path'), str) or not Path(entry['path']).is_absolute():
            raise ValueError('Installation receipt requires absolute entry paths')
        filename, kind = entry['path'], entry.get('kind')
        if filename not in receipt['originals'] or filename not in receipt['last']:
            raise ValueError(f'Incomplete original/installed snapshots: {filename}')
        if not all(isinstance(receipt[key][filename], dict) for key in ('originals', 'last')):
            raise ValueError(f'Invalid original/installed snapshots: {filename}')
        for group in ('originals', 'last'):
            state = receipt[group][filename]
            valid = (not state or set(state) == {'directory'} and state['directory'] is True
                     or set(state) == {'link'} and isinstance(state['link'], str)
                     or set(state) == {'binary', 'mode'} and isinstance(state['binary'], str)
                     and type(state['mode']) is int and 0 <= state['mode'] <= 0o7777
                     or set(state) == {'text', 'mode'} and isinstance(state['text'], str)
                     and type(state['mode']) is int and 0 <= state['mode'] <= 0o7777)
            if not valid:
                raise ValueError(f'Invalid {group} snapshot: {filename}')
        if not isinstance(entry.get('targets'), list) or not entry['targets'] or not all(isinstance(t, str) for t in entry['targets']):
            raise ValueError(f'Invalid ownership targets: {filename}')
        if kind not in ('file', 'link', 'block', 'value', 'item', 'removed'):
            raise ValueError(f'Unsupported ownership kind: {kind}')
        if kind in ('file', 'link', 'block') and not isinstance(entry.get('installed'), str):
            raise ValueError(f'Invalid installed content: {filename}')
        if kind == 'block' and (not isinstance(entry.get('label'), str) or not entry['installed']):
            raise ValueError(f'Invalid installed block: {filename}')
        if kind in ('value', 'item', 'removed'):
            if not isinstance(entry.get('keys'), list) or not entry['keys'] or not all(isinstance(k, str) for k in entry['keys']):
                raise ValueError(f'Invalid configuration ownership keys: {filename}')
            if entry.get('fmt') not in ('json', 'toml'):
                raise ValueError(f'Invalid configuration ownership format: {filename}')
            if kind == 'value' and 'installed' not in entry or kind == 'item' and 'item' not in entry:
                raise ValueError(f'Incomplete configuration ownership: {filename}')
        key = json.dumps([filename, kind, entry.get('keys'), entry.get('item'), entry.get('label')], sort_keys=True)
        for other in entries.values():
            if _overlap(entry, other) and _claim(entry) != _claim(other):
                raise ValueError(f'Conflicting ownership claims: {filename}')
        old = entries.get(key, {})
        entry['targets'] = sorted(set(entry['targets'] + old.get('targets', [])))
        entries[key] = entry
    receipt['entries'] = entries
    receipt['targets'] = sorted(set(receipt['targets']) | {t for e in entries.values() for t in e['targets']})
    return receipt


def receipt_paths(source):
    source = Path(source).expanduser().resolve()
    if not source.exists():
        raise ValueError(f'Installation receipt source does not exist: {source}')
    if source.is_file():
        return [source]
    candidates = [source / name for name in ('installation.json', 'installations.json', 'install-manifest.json')]
    candidates += [source / 'state' / name for name in ('installation.json', 'installations.json', 'install-manifest.json')]
    return [path for path in candidates if path.is_file()]


def _state(value):
    if 'kind' not in value:
        return copy.deepcopy(value)
    kind = value['kind']
    if kind == 'absent':
        return {}
    if kind == 'link':
        return {'link': value['value']}
    if kind == 'directory':
        return {'directory': True}
    if kind == 'file':
        data = base64.b64decode(value['value'])
        try:
            return {'text': data.decode('utf-8'), 'mode': value.get('mode', 0o600)}
        except UnicodeDecodeError:
            return {'binary': base64.b64encode(data).decode('ascii'), 'mode': value.get('mode', 0o600)}
    raise ValueError(f'Unsupported receipt snapshot kind: {kind}')


def adapt_receipt(receipt):
    """Translate historical snapshots to the granular receipt, without I/O."""
    if receipt.get('version', 1) != 1:
        raise ValueError('Unsupported installation receipt version')
    if 'entries' in receipt:
        required = ('originals', 'last', 'targets')
        if not all(key in receipt for key in required):
            raise ValueError('Incomplete granular installation receipt')
        return _validated(copy.deepcopy(receipt))
    if not isinstance(receipt.get('targets'), dict):
        raise ValueError('Unrecognized installation receipt format')
    result = {'version': 1, 'entries': {}, 'originals': {}, 'last': {}, 'targets': []}
    absent = object()
    for target, records in receipt['targets'].items():
        for filename, snapshots in records.items():
            before, after = snapshots['before'], snapshots['after']
            original, installed = _state(before), _state(after)
            if filename in result['originals'] and result['originals'][filename] != original:
                raise ValueError(f'Conflicting original ownership claims: {filename}')
            if filename in result['last'] and result['last'][filename] != installed:
                raise ValueError(f'Conflicting installed ownership claims: {filename}')
            result['originals'][filename] = original
            result['last'][filename] = installed
            def own(kind, **fields):
                key = json.dumps([filename, kind, fields.get('keys'), fields.get('item'), fields.get('label')], sort_keys=True)
                old = result['entries'].get(key, {})
                entry = {'path': filename, 'kind': kind, **fields, 'targets': sorted(set(old.get('targets', []) + [target]))}
                result['entries'][key] = entry
            fmt = 'toml' if Path(filename).suffix == '.toml' else 'json'
            def visit(old, new, keys):
                if old == new:
                    return
                if new is absent:
                    own('removed', keys=keys, fmt=fmt)
                elif isinstance(new, dict) and (isinstance(old, dict) or old is absent):
                    previous = old if isinstance(old, dict) else {}
                    for key in previous.keys() | new.keys():
                        visit(previous.get(key, absent), new.get(key, absent), keys + [key])
                elif isinstance(new, list) and (isinstance(old, list) or old is absent):
                    previous = list(old) if isinstance(old, list) else []
                    added = list(new)
                    for item in previous:
                        if item not in added:
                            own('value', keys=keys, installed=new, fmt=fmt)
                            return
                        added.remove(item)
                    for item in added:
                        own('item', keys=keys, item=item, fmt=fmt)
                else:
                    own('value', keys=keys, installed=new, fmt=fmt)
            if 'document' in after and ('document' in before or not original):
                visit(before.get('document', absent), after['document'], [])
            elif 'link' in installed:
                own('link', installed=installed['link'])
            elif 'text' in installed:
                own('file', installed=installed['text'])
            elif original != installed:
                raise ValueError(f'Cannot safely import non-file removal: {filename}')
        result['targets'].append(target)
    return _validated(result)


def import_receipts(sources, *, dry=True, state=None):
    """Import explicit receipt files/directories; return 0 or raise on conflicts.

    A preview validates the same claims as apply and never creates files.
    Repeating an unchanged import is a no-op, including after an uninstall.
    """
    state = Path(state) if state is not None else STATE
    tx = Installation(state, dry)
    pending = []
    paths = list(dict.fromkeys(path for source in sources for path in receipt_paths(source)))
    for path in paths:
        if path == tx.receipt_path.resolve():
            continue
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        identity = str(path)
        prior = tx.receipt.get('migrations', {}).get(identity)
        if prior == digest:
            print(f'Already imported receipt: {path}')
            continue
        if prior is not None:
            raise ValueError(f'Previously imported receipt changed: {path}; resolve ownership explicitly')
        imported = adapt_receipt(json.loads(raw, object_pairs_hook=_unique_object))
        for filename, original in imported['originals'].items():
            existing = tx.receipt['originals'].get(filename)
            if existing is not None and existing != original:
                raise ValueError(f'Conflicting original ownership claims: {filename}')
            installed = tx.receipt['last'].get(filename)
            if installed is not None and installed != imported['last'].get(filename):
                raise ValueError(f'Conflicting installed ownership claims: {filename}')
        for key, entry in imported['entries'].items():
            old = tx.receipt['entries'].get(key)
            for other in tx.receipt['entries'].values():
                if other['path'] != entry['path']:
                    continue
                if _overlap(other, entry) and _claim(other) != _claim(entry):
                    raise ValueError(f'Conflicting ownership claims: {entry["path"]}')
            if old and {k: v for k, v in old.items() if k != 'targets'} != {k: v for k, v in entry.items() if k != 'targets'}:
                raise ValueError(f'Conflicting ownership claims: {entry["path"]}')
            entry['targets'] = sorted(set(entry['targets'] + (old or {}).get('targets', [])))
            tx.receipt['entries'][key] = entry
        tx.receipt['originals'].update(imported['originals'])
        tx.receipt['last'].update(imported['last'])
        tx.receipt['targets'] = sorted(set(tx.receipt['targets'] + imported['targets']))
        tx.receipt['preserve_user_edits'] = sorted(set(tx.receipt.get('preserve_user_edits', []) + imported.get('preserve_user_edits', [])))
        tx.receipt.setdefault('migrations', {})[identity] = digest
        pending.append((path, raw, digest))
        print(f'{"Preview" if dry else "Import"} installation ownership: {path}')
    # Validate everything before writing either the new receipt or its archive.
    if not dry:
        for path, raw, digest in pending:
            archive = state / 'migrations' / (digest + '.json')
            write(archive, raw.decode('utf-8'))
    return tx.commit() if pending else 0
