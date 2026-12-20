"""Provider-independent issue worker contract; Harness owns acceptance and effects.

Adapters must checkpoint session identity before inference or repository effects.
A completed result is a worker claim, never controller verification evidence.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Callable, Protocol

from .issues_store import screen

MAX_CONTEXT = 120_000
MAX_RESULT = 64_000
STRINGS = {'type': 'array', 'items': {'type': 'string'}}
ISSUE_FIELDS = {
    'id': {'type': 'string'}, 'title': {'type': 'string'}, 'rationale': {'type': 'string'},
    'dependencies': STRINGS, 'acceptance': STRINGS, 'scope': STRINGS, 'context': STRINGS,
    'verification': {'type': 'array', 'items': STRINGS},
    'evidence': {'type': 'string'}, 'parent': {'type': 'string'},
    'required_for': {'type': ['string', 'null']},
}
RESULT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'summary': {'type': 'string'}, 'decisions': STRINGS, 'unresolved': STRINGS,
        'followups': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'properties': ISSUE_FIELDS, 'required': list(ISSUE_FIELDS)}},
        'acceptance': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'properties': {'criterion': {'type': 'string'}, 'satisfied': {'type': 'boolean'},
                           'evidence': {'type': 'string'}},
            'required': ['criterion', 'satisfied', 'evidence']}},
    },
    'required': ['summary', 'decisions', 'unresolved', 'followups', 'acceptance'],
}


class IssueWorkerError(RuntimeError):
    def __init__(self, category, message):
        self.category = category
        super().__init__(message)


def _safe_text(value):
    """Fail closed on common credentials; never persist arbitrary tool output."""
    if not isinstance(value, str):
        raise IssueWorkerError('failed', 'Malformed worker text')
    if re.search(r'\b(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)', value):
        raise IssueWorkerError('failed', 'Credential-like material in worker result; result withheld')
    return value


def validate_result(value):
    if not isinstance(value, dict) or set(value) != set(RESULT_SCHEMA['required']):
        raise IssueWorkerError('failed', 'Worker final message does not match the issue result contract')
    try:
        serialized = json.dumps(value, allow_nan=False)
        screen(value)
    except (TypeError, ValueError, RecursionError) as error:
        raise IssueWorkerError('failed', 'Malformed or credential-like worker result withheld') from error
    if len(serialized.encode()) > MAX_RESULT:
        raise IssueWorkerError('failed', 'Worker result exceeds the bounded result allowance')
    _safe_text(serialized)
    if not isinstance(value['summary'], str) or not value['summary'].strip():
        raise IssueWorkerError('failed', 'Worker summary is missing')
    for field in ('decisions', 'unresolved'):
        if not isinstance(value[field], list) or any(not isinstance(x, str) for x in value[field]):
            raise IssueWorkerError('failed', 'Malformed worker ' + field)
    if not isinstance(value['followups'], list) or len(value['followups']) > 10 or any(not isinstance(x, dict) for x in value['followups']):
        raise IssueWorkerError('failed', 'Malformed or excessive follow-up proposals')
    for proposal in value['followups']:
        if set(proposal) != set(ISSUE_FIELDS):
            raise IssueWorkerError('failed', 'Follow-up proposal does not match the issue schema')
        for field in ('id', 'title', 'rationale', 'evidence', 'parent'):
            if not isinstance(proposal[field], str):
                raise IssueWorkerError('failed', 'Malformed follow-up text')
        for field in ('dependencies', 'acceptance', 'scope', 'context'):
            if not isinstance(proposal[field], list) or any(not isinstance(item, str) for item in proposal[field]):
                raise IssueWorkerError('failed', 'Malformed follow-up ' + field)
        if proposal['required_for'] is not None and not isinstance(proposal['required_for'], str):
            raise IssueWorkerError('failed', 'Malformed follow-up dependent')
        if not isinstance(proposal['verification'], list) or any(
                not isinstance(command, list) or any(not isinstance(arg, str) for arg in command)
                for command in proposal['verification']):
            raise IssueWorkerError('failed', 'Malformed follow-up verification')
    if not isinstance(value['acceptance'], list):
        raise IssueWorkerError('failed', 'Missing acceptance evidence')
    for assessment in value['acceptance']:
        if (not isinstance(assessment, dict) or set(assessment) != {'criterion', 'satisfied', 'evidence'}
                or not isinstance(assessment['criterion'], str) or type(assessment['satisfied']) is not bool
                or not isinstance(assessment['evidence'], str) or not assessment['evidence'].strip()):
            raise IssueWorkerError('failed', 'Malformed acceptance evidence')
    return value


MAX_ENVELOPE = 128_000


class IssueWorker(Protocol):
    """One explicit model per adapter; no implicit provider/model fallback.

    Restart is explicit through thread_id. A session callback must succeed before
    work starts. cancel() must interrupt active work and clean up descendants.
    Errors expose category (auth/quota/unsupported/approval/cancelled/timeout/failed).
    """

    lifecycle: list[dict[str, Any]]
    on_event: Callable[[dict[str, Any]], None] | None
    version: str | None

    def run(self, worktree: Path, model: str, sandbox: str, context: str,
            timeout: float, thread_id: str | None = None,
            on_thread: Callable[[str], None] = lambda value: None,
            cancelled: Callable[[], bool] = lambda: False) -> dict[str, Any]: ...

    def cancel(self) -> None: ...


def validate_envelope(value, thread_id):
    """Validate an adapter response against its durably checkpointed session.

    Adapters may attach bounded JSON metadata, usage, quota, and lifecycle facts.
    Unknown measurements should be omitted or null, never fabricated. The
    controller independently computes changes and executes required checks.
    """
    required = set(RESULT_SCHEMA['required']) | {'status', 'thread_id'}
    optional = {'metadata', 'usage', 'quota', 'lifecycle'}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - optional:
        raise IssueWorkerError('failed', 'Worker response does not match the issue envelope contract')
    if (value['status'] != 'completed' or not isinstance(thread_id, str) or not thread_id
            or value['thread_id'] != thread_id):
        raise IssueWorkerError('failed', 'Worker response does not match the checkpointed completed session')
    try:
        serialized = json.dumps(value, allow_nan=False)
        if len(serialized.encode()) > MAX_ENVELOPE:
            raise IssueWorkerError('failed', 'Worker envelope exceeds the bounded allowance')
        _safe_text(serialized)
        screen(value)
    except (TypeError, ValueError, RecursionError) as error:
        raise IssueWorkerError('failed', 'Malformed or credential-like worker envelope withheld') from error
    validate_result({key: value[key] for key in RESULT_SCHEMA['required']})
    for field in ('metadata', 'usage', 'quota'):
        if value.get(field) is not None and not isinstance(value[field], dict):
            raise IssueWorkerError('failed', 'Malformed worker ' + field)
    if value.get('lifecycle') is not None and (not isinstance(value['lifecycle'], list)
            or any(not isinstance(event, dict) for event in value['lifecycle'])):
        raise IssueWorkerError('failed', 'Malformed worker lifecycle')
    return value
