"""Conservative installation receipts and reversible, field-level configuration edits."""
from __future__ import annotations

import copy
import base64
import hashlib
import json
import os
import stat
import tempfile
import time
from pathlib import Path

import tomlkit


def write(path, content, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'wb' if isinstance(content, bytes) else 'w') as f:
            f.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def snapshot(path):
    if path.is_symlink(): return {'link': os.readlink(path)}
    if path.is_file():
        mode = stat.S_IMODE(path.stat().st_mode)
        try:
            return {'text': path.read_text(), 'mode': mode}
        except UnicodeDecodeError:
            return {'binary': base64.b64encode(path.read_bytes()).decode('ascii'), 'mode': mode}
    if path.exists(): return {'directory': True}
    return {}


def restore(path, state):
    if 'text' in state:
        write(path, state['text'], state['mode'])
    elif 'binary' in state:
        write(path, base64.b64decode(state['binary']), state['mode'])
    elif 'link' in state:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or path.is_file(): path.unlink()
        path.symlink_to(state['link'])
    elif not state:
        if path.is_symlink() or path.is_file(): path.unlink()


def get(doc, keys):
    for key in keys:
        if not isinstance(doc, dict) or key not in doc: return False, None
        doc = doc[key]
    return True, doc


def set_value(doc, keys, value, remove=False):
    cur = doc
    parents = []
    for key in keys[:-1]:
        if key not in cur: cur[key] = {}
        parents.append((cur, key))
        cur = cur[key]
    if remove:
        cur.pop(keys[-1], None)
        for parent, key in reversed(parents):
            if not parent[key]: del parent[key]
            else: break
    else:
        cur[keys[-1]] = value


def parse(text, fmt):
    return tomlkit.parse(text) if fmt == 'toml' else json.loads(text or '{}')


def dump(doc, fmt):
    return tomlkit.dumps(doc) if fmt == 'toml' else json.dumps(doc, indent=2) + '\n'


class Installation:
    def __init__(self, data, dry=False):
        self.data, self.dry = data, dry
        self.receipt_path = data / 'installation.json'
        self.receipt = json.loads(self.receipt_path.read_text()) if self.receipt_path.exists() else {'version': 1, 'entries': {}, 'originals': {}, 'last': {}, 'targets': []}
        self.initial_receipt = copy.deepcopy(self.receipt)
        self.planned = {}
        self.observed = {}
        self.conflicts = []
        self.seen_links = set()

    def conflict(self, message):
        self.conflicts.append(message)
        print('CONFLICT ' + message)

    def current(self, path):
        key = str(path)
        if key not in self.observed:
            self.observed[key] = snapshot(path)
            # Reinstallation must not make later user edits look like pristine
            # installed content and then erase them during whole-file rollback.
            if key in self.receipt['last'] and self.observed[key] != self.receipt['last'][key]:
                changed = self.receipt.setdefault('preserve_user_edits', [])
                if key not in changed: changed.append(key)
        return copy.deepcopy(self.planned.get(key, self.observed[key]))

    def plan(self, path, state):
        key = str(path)
        self.current(path)
        self.receipt['originals'].setdefault(key, self.observed[key])
        self.planned[key] = state

    def entry(self, path, kind, target, **extra):
        key = json.dumps([str(path), kind, extra.get('keys'), extra.get('item'), extra.get('label')], sort_keys=True)
        previous = self.receipt['entries'].get(key)
        return key, previous

    def own(self, key, path, kind, target, **extra):
        prior = self.receipt['entries'].get(key, {})
        self.receipt['entries'][key] = {'path': str(path), 'kind': kind, **extra, 'targets': sorted(set(prior.get('targets', []) + [target]))}
        if target not in self.receipt['targets']: self.receipt['targets'].append(target)

    def release(self, key, target):
        """Release one claimant without undoing another target's integration."""
        entry = self.receipt['entries'][key]
        if len(entry['targets']) > 1:
            entry['targets'].remove(target)
            return False
        del self.receipt['entries'][key]
        return True

    def file(self, path, text, target):
        key, old = self.entry(path, 'file', target)
        state = self.current(path)
        if state and (not old or state.get('text') != old['installed']):
            # A build performed before installation may already have this output.
            if state.get('text') == text:
                if old:
                    self.own(key, path, 'file', target, installed=text)
                    self.plan(path, state)
                return
            self.conflict(f'{path}: user-owned or modified file'); return
        self.plan(path, {'text': text, 'mode': state.get('mode', 0o600)})
        self.own(key, path, 'file', target, installed=text)

    def link(self, path, destination, target):
        key, old = self.entry(path, 'link', target)
        self.seen_links.add(str(path))
        state = self.current(path)
        if path.parent.is_symlink():
            self.conflict(f'{path.parent}: user-owned directory symlink'); return
        if state and (not old or state.get('link') != old['installed']):
            self.conflict(f'{path}: existing entry preserved'); return
        self.plan(path, {'link': str(destination)})
        self.own(key, path, 'link', target, installed=str(destination))

    def prune_links(self, root, target):
        for key, old in list(self.receipt['entries'].items()):
            path = Path(old['path'])
            if old['kind'] != 'link' or target not in old['targets'] or path.parent != root or str(path) in self.seen_links:
                continue
            if self.current(path).get('link') != old['installed']:
                self.conflict(f'{path}: modified link preserved'); continue
            if len(old['targets']) > 1:
                old['targets'].remove(target); continue
            self.plan(path, self.receipt['originals'][str(path)])
            del self.receipt['entries'][key]

    def block(self, path, text, label, target):
        key, old = self.entry(path, 'block', target, label=label)
        state = self.current(path)
        if state and 'text' not in state:
            self.conflict(f'{path}: existing non-file preserved'); return
        before = state.get('text', '')
        block = f'# >>> harness:{label}\n{text.rstrip()}\n# <<< harness:{label}\n'
        if old:
            if before.count(old['installed']) != 1:
                self.conflict(f'{path}: managed block changed; preserved'); return
            after = before.replace(old['installed'], block, 1)
        else:
            if f'# >>> harness:{label}' in before:
                self.conflict(f'{path}: unowned harness block preserved'); return
            after = before + ('\n' if before and not before.endswith('\n') else '') + block
        self.plan(path, {'text': after, 'mode': state.get('mode', 0o600)})
        self.own(key, path, 'block', target, label=label, installed=block)

    def merge(self, path, desired, fmt, target):
        state = self.current(path)
        if state and 'text' not in state:
            self.conflict(f'{path}: existing non-file preserved'); return
        doc = parse(state.get('text', ''), fmt)

        def visit(value, keys):
            exists, current = get(doc, keys)
            # Namespaced profiles/providers/MCP servers must not absorb a user's definition.
            if len(keys) == 2 and keys[0] in ('profiles', 'model_providers', 'mcp_servers', 'mcpServers', 'provider', 'mcp') and exists:
                owned = any(e['path'] == str(path) and e.get('keys', [])[:2] == keys for e in self.receipt['entries'].values())
                if not owned:
                    if current != value: self.conflict(f'{path}: {".".join(keys)} already exists')
                    return
            if isinstance(value, dict):
                if exists and not isinstance(current, dict):
                    self.conflict(f'{path}: {".".join(keys)} has a different type'); return
                for k, v in value.items(): visit(v, keys + [k])
                return
            if isinstance(value, list):
                if exists and not isinstance(current, list):
                    self.conflict(f'{path}: {".".join(keys)} is not a list'); return
                if not exists and not value:
                    return
                updated = list(current or [])
                # Remove only previously owned list items no longer requested.
                for oldkey, old in list(self.receipt['entries'].items()):
                    if old['path'] == str(path) and old['kind'] == 'item' and old['keys'] == keys and target in old['targets'] and old['item'] not in value:
                        if self.release(oldkey, target) and old['item'] in updated: updated.remove(old['item'])
                for item in value:
                    key, old = self.entry(path, 'item', target, keys=keys, item=item)
                    if item not in updated:
                        updated.append(item)
                        self.own(key, path, 'item', target, keys=keys, item=item, fmt=fmt)
                    elif old:
                        self.own(key, path, 'item', target, keys=keys, item=item, fmt=fmt)
                set_value(doc, keys, updated)
                return
            key, old = self.entry(path, 'value', target, keys=keys)
            if old:
                if not exists or current != old['installed']:
                    self.conflict(f'{path}: {".".join(keys)} changed since install'); return
            elif exists:
                if current != value: self.conflict(f'{path}: {".".join(keys)} user setting preserved')
                return
            set_value(doc, keys, value)
            self.own(key, path, 'value', target, keys=keys, installed=value, fmt=fmt)
        # Prune previously owned fields omitted by a later overlay. Lists remove
        # only owned items, preserving user additions and hook indices.
        for oldkey, old in list(self.receipt['entries'].items()):
            if old['path'] != str(path) or target not in old['targets'] or old['kind'] not in ('item', 'value'):
                continue
            wanted, _ = get(desired, old['keys'])
            if wanted: continue
            if len(old['targets']) > 1:
                old['targets'].remove(target)
                continue
            exists, current = get(doc, old['keys'])
            if old['kind'] == 'item' and exists and isinstance(current, list) and old['item'] in current:
                current = list(current); current.remove(old['item'])
                set_value(doc, old['keys'], current)
                del self.receipt['entries'][oldkey]
            elif old['kind'] == 'value' and exists and current == old['installed']:
                baseline = self.receipt['originals'].get(str(path), {})
                had_before, before = get(parse(baseline.get('text', ''), fmt), old['keys'])
                set_value(doc, old['keys'], copy.deepcopy(before), remove=not had_before)
                del self.receipt['entries'][oldkey]
            elif exists:
                self.conflict(f'{path}: {".".join(old["keys"])} changed since install; preserved')
        for k, v in desired.items(): visit(v, [k])
        if not doc and not state:
            return
        after = dump(doc, fmt)
        if after != state.get('text', ''):
            self.plan(path, {'text': after, 'mode': state.get('mode', 0o600)})

    def commit(self):
        changed = {p: s for p, s in self.planned.items() if s != self.observed[p]}
        for path in changed: print(('DRY ' if self.dry else '') + 'install ' + path)
        if self.dry: return int(bool(self.conflicts))
        # Refuse a concurrent edit instead of overwriting it.
        if self.receipt_path.exists():
            if json.loads(self.receipt_path.read_text()) != self.initial_receipt:
                raise ValueError('Installation receipt changed concurrently; retry')
        for path in changed:
            if snapshot(Path(path)) != self.observed[path]:
                raise ValueError(f'{path} changed during installation; retry')
        backup_dir = self.data / 'backups' / str(time.time_ns())
        applied = []
        try:
            for path, state in changed.items():
                # Backups are private even if the original configuration was public.
                backup = backup_dir / (hashlib.sha256(path.encode()).hexdigest() + '.json')
                write(backup, json.dumps({'path': path, 'before': self.observed[path]}))
                restore(Path(path), state)
                applied.append(path)
            self.receipt['last'].update({p: state for p, state in self.planned.items() if p in self.receipt['originals']})
            if self.receipt != self.initial_receipt:
                write(self.receipt_path, json.dumps(self.receipt, indent=2) + '\n')
        except BaseException:
            for path in reversed(applied): restore(Path(path), self.observed[path])
            raise
        print(f'Installation receipt: {self.receipt_path}')
        return int(bool(self.conflicts))


def rollback(data, dry=False, target='all'):
    """Undo selected ownership, preserving edits and other targets' shared files."""
    tx = Installation(data, dry)
    receipt = tx.receipt
    if not receipt['entries']:
        print('Nothing installed')
        return 0
    for filename, original in list(receipt['originals'].items()):
        path = Path(filename)
        current = tx.current(path)
        all_entries = [(k, e) for k, e in receipt['entries'].items() if e['path'] == filename]
        entries = [(k, e) for k, e in all_entries if target == 'all' or target in e['targets']]
        if not entries:
            continue
        removable = []
        for key, entry in entries:
            if target != 'all' and len(entry['targets']) > 1:
                entry['targets'].remove(target)
            else:
                removable.append((key, entry))
        if not removable:
            continue
        if (len(removable) == len(all_entries) and current == receipt['last'].get(filename)
                and filename not in receipt.get('preserve_user_edits', [])):
            result = original
            removed = [key for key, _ in removable]
        else:
            result, removed = copy.deepcopy(current), []
            for key, entry in reversed(removable):
                kind = entry['kind']
                if kind == 'block' and 'text' in result and result['text'].count(entry['installed']) == 1:
                    result['text'] = result['text'].replace(entry['installed'], '', 1)
                    removed.append(key)
                elif kind in ('link', 'file'):
                    field = 'link' if kind == 'link' else 'text'
                    if result.get(field) == entry['installed']:
                        result = copy.deepcopy(original)
                        removed.append(key)
                    elif not result:
                        removed.append(key)
                elif kind in ('value', 'item', 'removed') and 'text' in result:
                    try:
                        doc = parse(result['text'], entry['fmt'])
                    except (ValueError, tomlkit.exceptions.ParseError):
                        continue
                    baseline = parse(original.get('text', ''), entry['fmt'])
                    exists, value = get(doc, entry['keys'])
                    had_before, before = get(baseline, entry['keys'])
                    if kind == 'removed' and not exists:
                        if had_before:
                            set_value(doc, entry['keys'], copy.deepcopy(before))
                        removed.append(key)
                    elif kind == 'value' and exists and value == entry['installed']:
                        set_value(doc, entry['keys'], copy.deepcopy(before), remove=not had_before)
                        removed.append(key)
                    elif kind == 'item' and exists and isinstance(value, list) and entry['item'] in value:
                        value = list(value)
                        value.remove(entry['item'])
                        set_value(doc, entry['keys'], value, remove=not value and not had_before)
                        removed.append(key)
                    elif not exists:
                        removed.append(key)
                    result['text'] = dump(doc, entry['fmt'])
            if len(removed) < len(removable):
                tx.conflict(f'{path}: modified owned content preserved')
        if result != current:
            tx.plan(path, result)
        for key in removed:
            receipt['entries'].pop(key, None)
        if not any(e['path'] == filename for e in receipt['entries'].values()):
            receipt['originals'].pop(filename, None)
            receipt['last'].pop(filename, None)
            if filename in receipt.get('preserve_user_edits', []):
                receipt['preserve_user_edits'].remove(filename)
    receipt['targets'] = sorted({t for e in receipt['entries'].values() for t in e['targets']})
    return tx.commit()
