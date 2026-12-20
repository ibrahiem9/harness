"""Record installation changes and undo only values still owned by harness."""
from __future__ import annotations

import base64
import copy
import json
import os
from pathlib import Path

import tomlkit

from .paths import STATE

MISSING = {"__harness_absent__": True}


def snapshot(path):
    if path.is_symlink():
        return {"kind": "link", "value": os.readlink(path)}
    if not path.exists():
        return {"kind": "absent"}
    if path.is_dir():
        return {"kind": "directory"}
    data = path.read_bytes()
    result = {"kind": "file", "value": base64.b64encode(data).decode(), "mode": path.stat().st_mode & 0o777}
    if path.suffix in (".json", ".toml"):
        result["document"] = (json.loads(data) if path.suffix == ".json" else tomlkit.parse(data.decode()).unwrap())
    return result


def save_manifest(manifest):
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = STATE / "installations.json"
    temp = path.with_suffix(".next")
    with open(temp, "w", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
        json.dump(manifest, stream, indent=2)
        stream.write("\n")
    temp.chmod(0o600)
    temp.replace(path)


def load_manifest():
    path = STATE / "installations.json"
    return json.loads(path.read_text()) if path.exists() else {"version": 1, "targets": {}}


def install(target, paths, action, dry=False):
    if dry:
        return action()
    paths = list(dict.fromkeys(paths))
    before = {str(p): snapshot(p) for p in paths}
    manifest = load_manifest()
    records = manifest["targets"].setdefault(target, {})
    try:
        return action()
    finally:
        # Also record partial installations so a failed install is recoverable.
        for p in paths:
            key, after = str(p), snapshot(p)
            if before[key] == after:
                continue
            previous = records.get(key)
            original = before[key]
            if previous:
                if original == previous["after"]:
                    original = previous["before"]
                elif "document" in original and "document" in previous["after"]:
                    baseline, _ = restore_value(previous["before"].get("document", MISSING), previous["after"]["document"], original["document"])
                    if baseline == MISSING:
                        original = {"kind": "absent"}
                    else:
                        original = {**original, "document": baseline}
                        encoded = tomlkit.dumps(baseline) if p.suffix == ".toml" else json.dumps(baseline)
                        original["value"] = base64.b64encode(encoded.encode()).decode()
            records[key] = {"before": original, "after": after}
        save_manifest(manifest)


def restore_value(before, after, current):
    """Three-way undo; return (remaining value, conflicts)."""
    if before == after:
        return current, False
    if current == after:
        return copy.deepcopy(before), False
    if isinstance(after, dict) and after != MISSING and isinstance(current, dict) and current != MISSING:
        old = before if isinstance(before, dict) and before != MISSING else {}
        result, conflict = copy.deepcopy(current), False
        for key in old.keys() | after.keys():
            value, changed = restore_value(old.get(key, MISSING), after.get(key, MISSING), current.get(key, MISSING))
            conflict |= changed
            if value == MISSING:
                result.pop(key, None)
            else:
                result[key] = value
        if not result and before == MISSING:
            return MISSING, conflict
        return result, conflict
    if isinstance(after, list) and isinstance(current, list) and (isinstance(before, list) or before == MISSING):
        old = before if isinstance(before, list) else []
        added, removed = list(after), list(old)
        for value in old:
            if value in added:
                added.remove(value)
        for value in after:
            if value in removed:
                removed.remove(value)
        result = list(current)
        conflict = False
        for value in added:
            if value in result:
                result.remove(value)
            else:
                conflict = True
        for value in removed:
            if value not in result:
                result.append(value)
        return result if result or before != MISSING else MISSING, conflict
    return current, current != before


def _write_document(path, doc):
    if path.suffix == ".toml":
        existing = tomlkit.parse(path.read_text()) if path.exists() else tomlkit.document()
        def merge(dst, src):
            for key in list(dst):
                if key not in src:
                    del dst[key]
            for key, value in src.items():
                if isinstance(value, dict) and key in dst and hasattr(dst[key], "keys"):
                    merge(dst[key], value)
                else:
                    dst[key] = value
        merge(existing, doc)
        text = tomlkit.dumps(existing)
    else:
        text = json.dumps(doc, indent=2) + "\n"
    path.write_text(text)
    path.chmod(0o600)


def uninstall(target, dry=False):
    # v0.2 uses one granular manager. Historical snapshot-only callers remain
    # supported until they explicitly import their receipt.
    if (STATE / 'installation.json').exists():
        from .managed import rollback
        return rollback(STATE, dry=dry, target=target)
    manifest = load_manifest()
    targets = list(manifest["targets"]) if target == "all" else [target]
    conflicts = False
    for name in targets:
        records = manifest["targets"].get(name, {})
        remaining = {}
        for filename, entry in reversed(list(records.items())):
            path = Path(filename)
            before, after, current = entry["before"], entry["after"], snapshot(path)
            conflict = False
            if current == before:
                continue
            if "document" in after and "document" in current and ("document" in before or before["kind"] == "absent"):
                restored, conflict = restore_value(before.get("document", MISSING), after["document"], current["document"])
                if not dry:
                    if restored == MISSING:
                        path.unlink()
                    else:
                        _write_document(path, restored)
            elif current == after and before["kind"] != "directory":
                if not dry:
                    if path.exists() or path.is_symlink():
                        path.unlink()
                    if before["kind"] == "link":
                        path.symlink_to(before["value"])
                    elif before["kind"] == "file":
                        path.write_bytes(base64.b64decode(before["value"]))
                        path.chmod(before["mode"])
            else:
                conflict = True
            print(f"{'preserve modified' if conflict else 'would restore' if dry else 'restored'} {path}")
            if conflict:
                remaining[filename] = entry
                conflicts = True
        if remaining:
            manifest["targets"][name] = remaining
        else:
            manifest["targets"].pop(name, None)
    if not dry:
        save_manifest(manifest)
    return int(conflicts)
