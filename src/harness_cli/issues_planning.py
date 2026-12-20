"""Subscription-only local planning and bounded discovery reconciliation."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

from .issues_store import digest, git, reference, repository, screen, validate

MAX_PLAN_CONTEXT = 60_000
MAX_PROPOSALS = 10
ISSUE_KEYS = {'id', 'title', 'rationale', 'dependencies', 'scope', 'context',
              'acceptance', 'verification'}


def _atomic_json(path, value):
    """Private durable evidence, never a partial checkpoint."""
    screen(value)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.plan-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _portable_output(path, graph):
    """Publish a complete definition without replacing concurrently created files."""
    screen(graph)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.issues-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(graph, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        # A hard link is an atomic no-replace publication on the same filesystem.
        os.link(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def plan(repo, brief, output, authorization, *, store=None, worker=None):
    """Generate a portable graph in a read-only native thread and isolated tree.

    The caller authorizes exactly the supplied brief, model, limits, and output.
    Private evidence remains inspectable on failure; existing definitions and
    revised briefs are never overwritten or silently substituted.
    """
    from .issues import project_store, tree_state
    identity = repository(repo)
    root = Path(identity['source'])
    brief_path = Path(brief)
    if brief_path.is_absolute():
        try:
            brief_name = brief_path.relative_to(root).as_posix()
        except ValueError as error:
            raise ValueError('brief must belong to target project') from error
    else:
        brief_name = brief_path.as_posix()
    brief_path = reference(root, brief_name)
    text = brief_path.read_text()
    screen(text)
    if not text.strip():
        raise ValueError('brief is empty')
    output_path = Path(output)
    if output_path.is_absolute():
        try:
            output_name = output_path.relative_to(root).as_posix()
        except ValueError as error:
            raise ValueError('output must belong to target project') from error
    else:
        output_name = output_path.as_posix()
    output_path = reference(root, output_name)
    if output_path.exists() or output_path.is_symlink():
        raise ValueError('existing issue definition will not be replaced')
    auth = copy.deepcopy(authorization)
    from .issues_adapters import selection, create_worker
    from .issues_contract import validate_envelope
    auth['worker'] = selection(auth)
    if auth.get('subscription_only') is not True or auth.get('github_publish', False):
        raise ValueError('subscription-only local authorization required')
    if auth.get('sandbox') != 'read-only':
        raise ValueError('planning requires explicitly authorized read-only sandbox')
    if not isinstance(auth.get('model'), str) or not auth['model'].strip():
        raise ValueError('explicit planning model required')
    for field in ('worker_timeout', 'max_issues'):
        if type(auth.get(field)) is not int or auth[field] <= 0:
            raise ValueError('positive planning limit required: ' + field)
    store = store or project_store(root)
    plan_id = uuid.uuid4().hex
    worktree = (store.root / 'plans' / plan_id / 'worktree').resolve()
    checkpoint = store.root / 'plans' / plan_id / 'plan.json'
    base = git(root, 'rev-parse', 'HEAD')
    brief_revision = hashlib.sha256(text.encode()).hexdigest()
    state = {'schema': 1, 'id': plan_id, 'status': 'launch_intent', 'project': identity,
             'brief': brief_name, 'brief_revision': brief_revision, 'base': base,
             'output': output_name, 'authorization': auth, 'thread_id': None,
             'worktree': str(worktree), 'created_at': time.time(),
             'omissions': ['Uncommitted source changes are excluded from the planning worktree; the exact supplied brief is included.']}
    with store.lock(identity['id']):
        _atomic_json(checkpoint, state)
        try:
            git(root, 'worktree', 'add', '--detach', str(worktree), base)
            materials = []
            for name in ('AGENTS.md', 'CLAUDE.md'):
                path = reference(root, name)
                if path.is_file():
                    content = path.read_text()
                    materials.append({'reference': name, 'content': content,
                                      'sha256': hashlib.sha256(content.encode()).hexdigest()})
            context = {
                'policy': 'Plan only. Inspect the current worktree repository code. Do not edit files, '
                    'call providers, delegate, publish GitHub issues, commit or change the brief. '
                    'Preserve the exact brief intent, rejected approaches, preferred solution, constraints '
                    'and non-goals. Decompose into bounded local issues with rationale, dependencies, '
                    'explicit path scopes, acceptance criteria, executable verification argv lists and '
                    'sufficient relative project context references. Every context entry must be ONLY an existing '
                    'relative repository filename such as brief.md: no annotations, line numbers or prose. '
                    'Future issue code is retrieved through prerequisite results, never nonexistent context paths. '
                    'Return the complete portable JSON '
                    'graph encoded in the summary string of the normal result contract. Return '
                    'decisions, unresolved, followups and acceptance as arrays. Do not wrap the graph '
                    'in Markdown. The graph format is {schema:1, brief:<provided relative brief>, issues:['
                    '{id,title,rationale,dependencies:[],scope:[],context:[],acceptance:[],verification:[[argv...]]}]}.',
                'brief': {'reference': brief_name, 'revision': brief_revision, 'content': text},
                'authorization': auth, 'repository_base': base, 'materials': materials,
                'omissions': state['omissions'],
            }
            screen(context)
            context_text = json.dumps(context, ensure_ascii=False)
            if len(context_text.encode()) > MAX_PLAN_CONTEXT:
                raise ValueError('planning context exceeds 60000-byte boundary')
            state['context_manifest'] = {'context': context, 'digest': digest(context),
                                         'bytes': len(context_text.encode())}
            state['before'] = tree_state(worktree)
            _atomic_json(checkpoint, state)
            if worker is None:
                worker = create_worker(auth['worker'])
            def on_thread(thread_id):
                if not isinstance(thread_id, str) or not thread_id:
                    raise ValueError('missing planning thread identity')
                state.update(thread_id=thread_id, status='running')
                _atomic_json(checkpoint, state)
            def on_event(event):
                state.setdefault('lifecycle', []).append(event)
                _atomic_json(checkpoint, state)
            worker.on_event = on_event
            result = worker.run(worktree, auth['model'], 'read-only', context_text,
                                auth['worker_timeout'], on_thread=on_thread,
                                cancelled=lambda: False)
            if not state['thread_id']:
                raise ValueError('planning worker did not persist thread identity')
            if tree_state(worktree) != state['before']:
                raise ValueError('planning worker modified its read-only worktree')
            if hashlib.sha256(brief_path.read_bytes()).hexdigest() != brief_revision:
                raise ValueError('brief revision changed during planning; generated plan withheld')
            if git(root, 'rev-parse', 'HEAD') != base:
                raise ValueError('repository revision changed during planning; generated plan withheld')
            result = validate_envelope(result, state['thread_id'])
            state['result'] = screen(result)
            _atomic_json(checkpoint, state)
            if result.get('status') != 'completed' or result.get('unresolved'):
                raise ValueError('planning did not complete or has unresolved decisions')
            try:
                graph = json.loads(result['summary'])
            except (KeyError, TypeError, json.JSONDecodeError) as error:
                raise ValueError('planning summary must contain a portable JSON graph') from error
            screen(result)
            graph = validate(graph, root)
            screen(graph)
            if graph['brief'] != brief_name:
                raise ValueError('generated plan replaced the authorized brief reference')
            if len(graph['issues']) > min(100, auth['max_issues']):
                raise ValueError('generated plan exceeds authorized issue limit')
            state.update(status='validated', graph_revision=digest(graph), result=result)
            _atomic_json(checkpoint, state)
            _portable_output(output_path, graph)
            state.update(status='published', finished_at=time.time())
            _atomic_json(checkpoint, state)
            return {'id': plan_id, 'graph': graph, 'graph_revision': digest(graph),
                    'brief_revision': brief_revision, 'thread_id': state['thread_id'],
                    'output': str(output_path), 'evidence': str(checkpoint),
                    'worktree': str(worktree), 'status': 'published'}
        except BaseException as error:
            state.update(status='paused', reason=getattr(error, 'category', type(error).__name__),
                         finished_at=time.time())
            _atomic_json(checkpoint, state)
            raise
        finally:
            # Planning never owns implementation changes; inspect any unexpected writes
            # rather than forcing removal. Private intent/evidence outlives cleanup.
            if worktree.exists():
                try:
                    git(root, 'worktree', 'remove', str(worktree))
                    state['cleanup'] = 'planning worktree removed'
                except (ValueError, OSError):
                    state['cleanup'] = 'planning worktree retained for inspection'
                _atomic_json(checkpoint, state)


def _discovery_key(issue):
    # Stable across cosmetic IDs and repeated rediscovery by another worker.
    return digest({'title': ' '.join(issue['title'].casefold().split()),
                   'scope': sorted(issue['scope']), 'acceptance': sorted(issue['acceptance']),
                   'verification': issue['verification']})


def process_followups(run, parent_id, proposals):
    """Return a copied run with validated local proposals and dependency changes.

    Invalid/cyclic discoveries fail atomically. Missing authorization blocks only
    named dependents via ``blocking_decisions``; independent ready issues retain
    their state. The controller must honor those explicit decision blockers.
    """
    screen(proposals)
    result = copy.deepcopy(run)
    if parent_id not in result['issues']:
        raise ValueError('unknown discovery parent')
    if not isinstance(proposals, list) or len(proposals) > MAX_PROPOSALS:
        raise ValueError('at most ten followup proposals per result')
    if len(json.dumps(proposals).encode()) > 100_000:
        raise ValueError('followup proposals exceed evidence boundary')
    if not proposals:
        return result
    graph = result['graph']
    original_scopes = result['authorization'].get('scopes') or [scope for issue in graph['issues'] for scope in issue['scope']]
    def within(scope):
        return any(s == '.' or scope == s or scope.startswith(s.rstrip('/') + '/') for s in original_scopes)
    known = {_discovery_key(i): i['id'] for i in graph['issues']}
    records = result.setdefault('followups', [])
    record_keys = {r['discovery_key']: r for r in records if 'discovery_key' in r}
    for raw in proposals:
        if not isinstance(raw, dict):
            raise ValueError('followup must be an object')
        # Native worker contract is flat; wrapped issue is accepted for local callers.
        proposed = raw.get('issue', raw)
        if not isinstance(proposed, dict):
            raise ValueError('followup issue must be an object')
        issue = {k: copy.deepcopy(v) for k, v in proposed.items() if k in ISSUE_KEYS}
        evidence = raw.get('evidence')
        if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 4000:
            raise ValueError('bounded discovery evidence required')
        if raw.get('parent') != parent_id:
            raise ValueError('discovery parent must match reporting issue')
        required_for = raw.get('required_for')
        if required_for is not None and required_for not in result['issues']:
            raise ValueError('unknown followup dependent')
        if not ISSUE_KEYS <= issue.keys():
            raise ValueError('followup requires complete portable issue fields')
        # Validate structure/references without depending on newly queued state.
        candidate = copy.deepcopy(graph)
        existing = next((i for i in graph['issues'] if i['id'] == issue['id']), None)
        if existing is not None:
            if existing != issue:
                raise ValueError('followup ID conflicts with existing definition')
        else:
            candidate['issues'].append(issue)
        validate(candidate, result.get('worktree') or result['project']['source'])
        key = _discovery_key(issue)
        canonical = known.get(key)
        prior = record_keys.get(key)
        if canonical is None and prior is not None:
            canonical = prior.get('issue_id') if prior.get('status') == 'enqueued' else None
        eligible = result['authorization'].get('followups') is True and all(within(s) for s in issue['scope'])
        if canonical is None and prior is None:
            limit = min(100, result['authorization']['max_issues'])
            if len(records) >= limit or (eligible and len(graph['issues']) >= limit):
                raise ValueError('generated issue limit reached')
            record = {'discovery_key': key, 'parent': parent_id, 'evidence': evidence,
                      'issue': issue, 'issue_id': issue['id'], 'required_for': required_for,
                      'source_issue_revision': result['issues'][parent_id]['revision'],
                      'brief_revision': result['brief_revision'],
                      'status': 'enqueued' if eligible else 'awaiting_authorization'}
            records.append(record)
            record_keys[key] = record
            if eligible:
                graph['issues'].append(issue)
                result['issues'][issue['id']] = {'status': 'blocked' if issue['dependencies'] else 'ready',
                                               'revision': digest(issue), 'attempts': [], 'result': None}
                known[key] = canonical = issue['id']
        elif prior is not None:
            record = prior
        else:
            record = {'status': 'existing', 'issue_id': canonical}
        if required_for is not None:
            dependent = result['issues'][required_for]
            if canonical is None:
                blockers = dependent.setdefault('blocking_decisions', [])
                if key not in blockers:
                    blockers.append(key)
                dependent['status'] = 'blocked'
            else:
                definition = next(i for i in graph['issues'] if i['id'] == required_for)
                if canonical not in definition['dependencies']:
                    definition['dependencies'].append(canonical)
                    dependent['revision'] = digest(definition)
                    dependent['status'] = 'blocked'
                    if dependent.get('result') is not None:
                        dependent['stale_result'] = True
        # All dependency changes, including deduplicated prerequisites, must be acyclic.
        validate(graph, result.get('worktree') or result['project']['source'])
    result['generated_graph_revision'] = digest(graph)
    return result
