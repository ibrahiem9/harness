#!/usr/bin/env python3
"""Audit the source tree and optional wheel/source archives without extracting them."""
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import re
import os
import sys
import tarfile
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", "dist", "build"}
PRIVATE_DIRS = {"legacy", "memory", "memories", "lessons", "skills", "handoffs", "state", "secrets", "node_modules"}
BUNDLED_SKILLS = {"planning", "testing", "lessons"}
BUNDLED_LIBRARY = {"tdd", "research", "write-a-prd"}
PRIVATE_FILES = {"secrets.env", ".env", "auth.json", "credentials.json", "mcp.yaml"}
PATTERNS = {
    "private workstation path": re.compile(r"/(?:home|Users)/[A-Za-z0-9_.-]+/"),
    "private-key material": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "GitHub credential": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "Slack credential": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    "provider credential": re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{32,}\b"),
}
# Organization-specific terms come from the environment so they never live in this repo.
_PRIVATE_TERMS = [t.strip() for t in os.environ.get("HARNESS_PRIVATE_TERMS", "").split(",") if t.strip()]
if _PRIVATE_TERMS:
    PATTERNS["internal organization reference"] = re.compile("|".join(map(re.escape, _PRIVATE_TERMS)), re.I)


def inspect(name: str, data: bytes) -> list[str]:
    path = PurePosixPath(name)
    errors = []
    if path.is_absolute() or ".." in path.parts:
        errors.append(f"{name}: unsafe archive path")
    parts = path.parts
    resource_index = next((i for i in range(len(parts)-1) if parts[i:i+2] == ('harness_cli', 'resources')), None)
    bundled = False
    if resource_index is not None:
        relative = parts[resource_index+2:]
        bundled = len(relative) >= 3 and ((relative[0] == 'skills' and relative[1] in BUNDLED_SKILLS) or (relative[0] == 'library' and relative[1] in BUNDLED_LIBRARY))
        if relative and relative[0] == 'library' and not bundled:
            errors.append(f'{name}: unreviewed library resource')
    if any(part in PRIVATE_DIRS for part in path.parts) and not bundled:
        errors.append(f"{name}: private/runtime directory in distribution")
    # An empty, neutral MCP template is the only bundled MCP configuration.
    if path.name in PRIVATE_FILES and not (path.name == "mcp.yaml" and "templates" in path.parts):
        errors.append(f"{name}: private configuration filename")
    if path.suffix in {".pyc", ".pyo"}:
        errors.append(f"{name}: compiled cache file in distribution")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return errors
    for label, pattern in PATTERNS.items():
        match = pattern.search(text)
        if match:
            line = text.count("\n", 0, match.start()) + 1
            # Never emit the matching value: a failed audit may have found a secret.
            errors.append(f"{name}:{line}: {label}")
    return errors


def source_files():
    """Audit the explicit sdist selection, not private historical checkout files."""
    config = tomllib.loads((ROOT / 'pyproject.toml').read_text())
    selected = set()
    for pattern in config['tool']['hatch']['build']['targets']['sdist']['include']:
        for path in ROOT.glob(pattern.lstrip('/')):
            if path.is_dir():
                selected.update(p for p in path.rglob('*') if p.is_file() or p.is_symlink())
            else:
                selected.add(path)
    for path in sorted(selected):
        relative = path.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.endswith('.egg-info') for part in relative.parts):
            continue
        yield str(relative), None if path.is_symlink() else path.read_bytes()


def archive_files(path: Path):
    if path.suffix == ".whl" or path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            for entry in archive.infolist():
                if not entry.is_dir():
                    mode = entry.external_attr >> 16
                    yield entry.filename, None if mode & 0o170000 == 0o120000 else archive.read(entry)
    elif path.name.endswith((".tar.gz", ".tgz")):
        with tarfile.open(path, "r:gz") as archive:
            for entry in archive:
                if entry.isdir():
                    continue
                if not entry.isfile():
                    yield entry.name, None
                else:
                    stream = archive.extractfile(entry)
                    assert stream is not None
                    yield entry.name, stream.read()
    else:
        raise ValueError(f"Unsupported archive: {path.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="*", type=Path)
    args = parser.parse_args()
    errors, count = [], 0
    sources = [("source", source_files())] + [(p.name, archive_files(p)) for p in args.archives]
    try:
        for origin, entries in sources:
            for name, data in entries:
                count += 1
                findings = [f"{name}: symlink or special file in distribution"] if data is None else inspect(name, data)
                errors.extend(f"{origin}: {finding}" for finding in findings)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        errors.append(str(exc))
    if errors:
        print("Release audit failed:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    print(f"Release audit passed: {count} files across source and {len(args.archives)} archive(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
