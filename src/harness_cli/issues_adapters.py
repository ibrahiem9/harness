"""Explicit issue adapter selection, independent of model names and verification.

Local extensions expose a zero-argument factory in the harness.issue_workers
entry-point group. Selection is saved with authorization; discovery never loads
extension code, probes credentials, or launches inference.
"""
from __future__ import annotations

from importlib.metadata import entry_points
import re

from .issues_contract import IssueWorkerError

GROUP = 'harness.issue_workers'
BUILTINS = {
    'codex': {'status': 'available', 'route': 'native ChatGPT subscription',
              'note': 'Runtime capability/auth/allowance checks required; prior live evidence is model/version specific.'},
    'claude': {'status': 'experimental-gated', 'route': 'native Claude Code login',
               'note': 'Transport fixtures only. Included-usage permission and managed-policy isolation are unverified; inference refused.'},
    'deepseek': {'status': 'unsupported', 'route': 'Codex custom-provider profile',
                 'note': 'Issue execution, recovery and API billing authorization are not verified; no fallback.'},
    'grok': {'status': 'unsupported', 'route': 'Cursor or direct API (unselected)',
             'note': 'No issue adapter has passed capability and acceptance testing; no fallback.'},
}


def extensions():
    result = {}
    for entry in entry_points(group=GROUP):
        if (entry.name in BUILTINS or entry.name in result
                or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', entry.name)):
            raise ValueError('Conflicting or invalid issue worker entry point')
        result[entry.name] = entry
    return result


def selection(authorization):
    """Legacy saved runs used Codex; model names never imply an adapter."""
    name = authorization.get('worker', 'codex')
    if not isinstance(name, str) or name not in BUILTINS and name not in extensions():
        raise ValueError('Unknown issue worker adapter; choose one explicitly')
    return name


def information():
    return {**BUILTINS, **{name: {'status': 'extension-unverified',
                                'note': 'Installed local factory; requires the shared acceptance suite and runtime capability checks.'}
                          for name in extensions()}}


def create_worker(name):
    name = selection({'worker': name})
    if name == 'codex':
        from .issues_worker import NativeIssueWorker
        return NativeIssueWorker()
    if name == 'claude':
        from .issues_claude import ClaudeIssueWorker
        return ClaudeIssueWorker()
    if name in BUILTINS:
        raise IssueWorkerError('unsupported', BUILTINS[name]['note'])
    try:
        worker = extensions()[name].load()()
    except Exception as error:
        raise IssueWorkerError('unsupported', 'Selected issue worker extension could not be loaded; no fallback') from error
    if not all(callable(getattr(worker, method, None)) for method in ('run', 'cancel')):
        raise IssueWorkerError('unsupported', 'Selected extension does not implement the issue worker contract')
    return worker
