"""Sequential issue controller with provider-independent acceptance and verification."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import time

from .issues_store import IssueStore, digest, git, load_definition, reference, repository, screen
from .execution_tools import ToolAdapter
from .paths import STATE
from .issues_contract import validate_envelope
from .issues_adapters import selection, create_worker

MAX_CONTEXT = 60000


def project_store(repo, readonly=False):
    identity = repository(repo)
    return IssueStore(STATE / 'issues' / identity['id'], readonly=readonly)


def tree_state(worktree):
    names = (git(worktree, 'ls-files', '-z', '--cached', '--others', '--exclude-standard') + '\0' +
             git(worktree, 'ls-files', '-z', '--others', '--ignored', '--exclude-standard')).split('\0')
    names = set(filter(None, names))
    for base, dirs, entries in os.walk(worktree, followlinks=False):
        if Path(base) == Path(worktree):
            dirs[:] = [name for name in dirs if name != '.git']
            entries = [name for name in entries if name != '.git']
        for name in dirs:
            if (Path(base) / name).is_symlink():
                raise ValueError('worktree directory symlink requires reconciliation')
        names.update((Path(base) / name).relative_to(worktree).as_posix() for name in entries)
        if len(names) > 10000:
            raise ValueError('worktree exceeds 10000-file boundary')
    files = {}
    total = 0
    for name in sorted(set(filter(None, names))):
        path = Path(worktree) / name
        if path.is_symlink():
            raise ValueError('worktree symlink requires explicit reconciliation: ' + name)
        if path.exists():
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError('nonregular worktree file: ' + name)
            if path.stat().st_size > 2_000_000:
                raise ValueError('worktree file too large: ' + name)
            total += path.stat().st_size
            if total > 60_000_000:
                raise ValueError('worktree exceeds 60MB verification boundary')
            files[name] = digest([hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mode & 0o777])
        else:
            files[name] = None
    return {'head': git(worktree, 'rev-parse', 'HEAD'), 'files': files, 'digest': digest(files)}


def changed_paths(before, after):
    return [p for p in sorted(before['files'].keys() | after['files'].keys())
            if before['files'].get(p) != after['files'].get(p)]


def in_scope(path, scopes):
    return any(s == '.' or path == s or path.startswith(s.rstrip('/') + '/') for s in scopes)


class Verifier(ToolAdapter):
    """Reuse proven disposable-copy OS boundary, adding cooperative interruption."""
    def __init__(self, workspace, cancelled):
        super().__init__(workspace)
        self.cancelled = cancelled

    def _files(self):
        # Exact source snapshot, including dot configuration and ignored files.
        for name in tree_state(self.workspace)['files']:
            path = self.workspace / name
            if path.exists():
                if path.name in {'.env', 'auth.json', 'credentials.json', 'secrets.env'}:
                    raise ValueError('verification snapshot contains a credential file')
                yield path

    def _run_command(self, argv, cwd, env, timeout, base):
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=True, close_fds=True)
        output = bytearray()
        total = 0
        selector = selectors.DefaultSelector()
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        deadline = time.monotonic() + timeout
        stopped = None
        try:
            while selector.get_map() or process.poll() is None:
                if self.cancelled():
                    stopped = 'cancelled'; break
                if time.monotonic() >= deadline:
                    stopped = 'timeout'; break
                for key, _ in selector.select(.05):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                    else:
                        total += len(chunk)
                        output.extend(chunk[:max(0, 20000 - len(output))])
                # Descendants cannot keep a successful check open indefinitely.
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            selector.close()
            process.stdout.close()
        return {'exit_code': process.returncode if stopped is None else None,
                'status': stopped or ('passed' if process.returncode == 0 else 'failed'),
                'output': output.decode('utf-8', 'replace'), 'omitted_bytes': total - len(output),
                'writes': 'discarded; verification used isolated worktree snapshot'}


def build_context(run, issue, previous=None):
    root = Path(run['worktree'])
    entries = []
    refs = {run['graph']['brief'], 'AGENTS.md', 'CLAUDE.md', *issue.get('context', [])}
    refs.update(name for name in run.get('inputs', {}) if Path(name).name == 'AGENTS.md')
    for name in sorted(refs, key=lambda name: (name != run['graph']['brief'], name)):
        material = run.get('inputs', {}).get(name)
        if material:
            entries.append({'reference': name, **material,
                            'provenance': 'exact authorized source snapshot; worktree code starts at saved base'})
        elif name in issue.get('context', []):
            path = reference(root, name)
            content = path.read_text()
            entries.append({'reference': name, 'content': content,
                            'sha256': hashlib.sha256(content.encode()).hexdigest(),
                            'provenance': 'generated issue reference in current worktree'})
    prerequisites = {}
    for key in issue['dependencies']:
        result = run['issues'][key]['result']
        prerequisites[key] = {field: result[field] for field in ('summary', 'decisions', 'unresolved', 'changed_paths', 'acceptance', 'issue_revision', 'brief_revision')}
        prerequisites[key]['verification'] = [{'argv': e['argv'], 'exit_code': e['exit_code'], 'checked_tree': e['checked_tree']} for e in result['verification']]
        prerequisites[key]['evidence_reference'] = 'private issue run ' + run['id'] + ' / issue ' + key
    context = {'policy': 'Implement only this issue. Inspect current repository code before editing. '
               'No provider calls, subagents, external tools, commits, publishing or scope expansion. '
               'Report discoveries as bounded followup proposals. Required checks are controller-run. '
               'Do not run them yourself. Pending controller verification is not an unresolved problem; '
               'leave unresolved empty when implementation is ready for those checks. Reserve unresolved '
               'for actual defects, missing decisions or scope questions that passing controller checks cannot resolve. '
               'Return JSON with summary, decisions, unresolved, followups, acceptance. '
               'Each acceptance entry: {criterion: exact criterion, satisfied: boolean, evidence: nonempty string}.',
               'issue': issue, 'brief_revision': run['brief_revision'], 'issue_revision': digest(issue),
               'authorization': run['authorization'], 'materials': entries, 'prerequisites': prerequisites,
               'previous_failure': previous, 'current_tree': {k: v for k, v in tree_state(root).items() if k != 'files'},
               'omitted': ['Prior conversations are excluded. Historical evidence remains in private run state.']}
    screen(context)
    serialized = json.dumps(context, ensure_ascii=False)
    if len(serialized.encode()) > MAX_CONTEXT:
        raise ValueError('required context exceeds 60000-byte boundary; narrow explicit context references')
    return serialized, {'digest': digest(context), 'bytes': len(serialized.encode()), 'context': context}


class Controller:
    def __init__(self, store, worker=None, verifier=Verifier):
        self.store = store
        self.worker = worker
        self.verifier = verifier
        self._worker_selection = None

    def pause(self, run_id, reason):
        def edit(run):
            if run['status'] != 'cancelled':
                run.update(status='paused', reason=reason)
        return self.store.edit(run_id, edit)

    def control(self, run_id, action):
        if action not in {'pause', 'cancel'}:
            raise ValueError('unknown control')
        def edit(run):
            if run['status'] in {'complete', 'cancelled'}:
                return
            run.update(status='paused' if action == 'pause' else 'cancelled', reason='manual ' + action,
                       control_version=run.get('control_version', 0) + 1)
            if action == 'cancel':
                for item in run['issues'].values():
                    if item['status'] != 'done':
                        item['status'] = 'cancelled'
        return self.store.edit(run_id, edit)

    def _cancelled(self, run_id):
        return self.store.get(run_id)['status'] != 'running'

    def _assert_current(self, run):
        if repository(run['project']['source'])['id'] != run['project']['id']:
            raise ValueError('target repository identity changed')
        _, revision, brief_revision = load_definition(run['definition'], run['project']['source'])
        if revision != run['graph_revision'] or brief_revision != run['brief_revision']:
            raise ValueError('brief/issue revisions changed; start a newly authorized run')
        for name, material in run.get('inputs', {}).items():
            path = reference(run['project']['source'], name)
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != material['sha256']:
                raise ValueError('authorized context revision changed: ' + name)
        if run['worktree']:
            if not Path(run['worktree']).is_dir() or repository(run['worktree'])['id'] != run['project']['id']:
                raise ValueError('worktree missing or belongs to another project')
            if git(run['worktree'], 'rev-parse', 'HEAD') != run['base']:
                raise ValueError('worktree HEAD changed; explicit reconciliation required')

    def _worktree(self, run):
        if run['worktree']:
            return run
        target = (self.store.root / 'worktrees' / run['id']).resolve()
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Intent is durable before git mutates anything; recovery checks membership.
        self.store.edit(run['id'], lambda r: r.update(worktree=str(target), worktree_phase='creating'))
        git(run['project']['source'], 'worktree', 'add', '--detach', str(target), run['base'])
        return self.store.edit(run['id'], lambda r: r.update(worktree_phase='ready', checkpoint=tree_state(target)))

    def _record_attempt(self, run_id, issue_id, update):
        def edit(run):
            update(run['issues'][issue_id]['attempts'][-1])
        return self.store.edit(run_id, edit)

    def execute(self, run_id, resume=False):
        initial = self.store.get(run_id)
        with self.store.lock(initial['project']['id']):
            run = self.store.get(run_id)
            if run['status'] in {'complete', 'cancelled', 'awaiting_final_review'}:
                return run
            if run['status'] == 'paused' and not resume:
                return run
            # A saved active attempt is uncertain even if it has no thread ID yet.
            uncertain = [key for key, item in run['issues'].items()
                         if item['status'] in {'running', 'verifying'}]
            if uncertain:
                return self.pause(run_id, 'reconciliation required for interrupted issue(s): ' + ', '.join(uncertain))
            try:
                self._assert_current(run)
                run = self._worktree(run)
                if run.get('worktree_phase') != 'ready':
                    return self.pause(run_id, 'reconciliation required for interrupted worktree creation')
                now = tree_state(run['worktree'])
                if run.get('checkpoint') and now != run['checkpoint']:
                    return self.pause(run_id, 'worktree changed since checkpoint; reconciliation required')
            except (ValueError, OSError) as error:
                return self.pause(run_id, str(error))
            def activate(r):
                if r.get('control_version', 0) == initial.get('control_version', 0) and (r['status'] == 'ready' or (resume and r['status'] == 'paused')):
                    r.update(status='running', reason=None)
            run = self.store.edit(run_id, activate)
            deadline = time.monotonic() + run['authorization']['run_timeout']
            try:
                while not self._cancelled(run_id):
                    if time.monotonic() >= deadline:
                        return self.pause(run_id, 'run wall-clock limit reached')
                    run = self.store.get(run_id)
                    for issue in run['graph']['issues']:
                        item = run['issues'][issue['id']]
                        if item['status'] == 'blocked' and not item.get('blocking_decisions') and all(run['issues'][d]['status'] == 'done' for d in issue['dependencies']):
                            self.store.edit(run_id, lambda r, key=issue['id']: r['issues'][key].update(status='ready') if r['status'] == 'running' else None)
                    run = self.store.get(run_id)
                    ready = next((i for i in run['graph']['issues'] if run['issues'][i['id']]['status'] == 'ready'), None)
                    if ready is None:
                        if all(i['status'] == 'done' for i in run['issues'].values()):
                            return self.store.edit(run_id, lambda r: r.update(status='awaiting_final_review' if r['authorization']['final_review'] else 'complete', reason=None) if r['status'] == 'running' else None)
                        return self.pause(run_id, 'queue blocked: inspect failed issues or missing decisions')
                    selected = selection(run['authorization'])
                    if self._worker_selection is not None and self._worker_selection != selected:
                        if self.worker is not None:
                            self.worker.cancel()
                        self.worker = None
                    if self.worker is None:
                        self.worker = create_worker(selected)
                    self._worker_selection = selected
                    self._issue(run_id, ready, deadline)
            except KeyboardInterrupt:
                stop = getattr(self.worker, 'cancel', None)
                if callable(stop):
                    stop()
                return self.pause(run_id, 'controller interrupted; inspect active attempt and reconcile')
            except Exception as error:
                # Provider exceptions expose a sanitized category; never save raw secrets.
                category = getattr(error, 'category', None)
                reason = (category + ': ' + str(error)) if category else 'controller error: ' + type(error).__name__
                return self.pause(run_id, reason)
            return self.store.get(run_id)

    def _issue(self, run_id, issue, deadline):
        key = issue['id']
        while not self._cancelled(run_id):
            if time.monotonic() >= deadline:
                self.pause(run_id, 'run wall-clock limit reached')
                return
            run = self.store.get(run_id)
            item = run['issues'][key]
            attempts = item['attempts']
            if len(attempts) >= run['authorization']['max_attempts']:
                self.store.edit(run_id, lambda r: r['issues'][key].update(status='failed') if r['status'] == 'running' else None)
                return
            previous = ({'failure': attempts[-1].get('failure'),
                         'verification': [{**e, 'output': e.get('output', '')[:4000]} for e in attempts[-1].get('verification', [])]} if attempts else None)
            context, manifest = build_context(run, issue, previous)
            before = tree_state(run['worktree'])
            attempt = {'number': len(attempts) + 1, 'phase': 'launch_intent', 'thread_id': None,
                       'issue_revision': digest(issue), 'brief_revision': run['brief_revision'],
                       'context_manifest': manifest, 'before': before, 'started_at': time.time(),
                       'verification': [], 'failure': None,
                       'worker': selection(run['authorization']), 'model': run['authorization']['model']}
            def launch(r):
                if r['status'] != 'running':
                    return
                r['issues'][key]['attempts'].append(attempt)
                r['issues'][key]['status'] = 'running'
            launched = self.store.edit(run_id, launch)
            if launched['status'] != 'running':
                return
            def on_thread(thread_id):
                if not isinstance(thread_id, str) or not thread_id:
                    raise ValueError('missing thread identity')
                current = self.store.get(run_id)
                saved = current['issues'][key]['attempts'][-1].get('thread_id')
                if (saved and saved != thread_id) or (last_thread and last_thread != thread_id):
                    raise ValueError('worker changed checkpointed session identity')
                if any(a.get('thread_id') == thread_id for other, v in current['issues'].items() if other != key for a in v['attempts']):
                    raise ValueError('worker reused another issue thread')
                self._record_attempt(run_id, key, lambda a: a.update(thread_id=thread_id, phase='running', worker_version=getattr(self.worker, 'version', None)))
            self.worker.on_event = lambda event: self._record_attempt(run_id, key, lambda a: a.setdefault('lifecycle', []).append(event))
            last_thread = attempts[-1].get('thread_id') if attempts and attempts[-1].get('resume_thread', True) else None
            if attempts and (attempts[-1].get('worker', 'codex') != selection(run['authorization'])
                             or attempts[-1].get('model', run['authorization']['model']) != run['authorization']['model']):
                raise ValueError('saved session belongs to another worker/model')
            try:
                result = self.worker.run(Path(run['worktree']), run['authorization']['model'],
                                         run['authorization']['sandbox'], context,
                                         max(1, min(run['authorization']['worker_timeout'], int(deadline-time.monotonic()))),
                                         thread_id=last_thread, on_thread=on_thread,
                                         cancelled=lambda: self._cancelled(run_id))
                saved_thread = self.store.get(run_id)['issues'][key]['attempts'][-1]['thread_id']
                result = validate_envelope(result, saved_thread)
            except Exception as error:
                stop = getattr(self.worker, 'cancel', None)
                if callable(stop):
                    stop()
                category = getattr(error, 'category', None)
                lifecycle = getattr(self.worker, 'lifecycle', [])
                self._record_attempt(run_id, key, lambda a: a.update(
                    failure=category or type(error).__name__, phase='interrupted', lifecycle=lifecycle))
                saved = self.store.get(run_id)['issues'][key]['attempts'][-1]
                if category in {'auth', 'quota', 'unsupported'} and not saved['thread_id'] and tree_state(run['worktree']) == before:
                    self.store.edit(run_id, lambda r: r['issues'][key].update(status='ready') if r['status'] == 'running' else None)
                raise
            self._record_attempt(run_id, key, lambda a: a.update(phase='implemented', implementation=result))
            if self._cancelled(run_id):
                return
            if not self.store.get(run_id)['issues'][key]['attempts'][-1]['thread_id']:
                raise ValueError('worker did not persist thread identity')
            after = tree_state(run['worktree'])
            changed = changed_paths(before, after)
            issue_changes = changed_paths(attempts[0]['before'] if attempts else before, after)
            if after['head'] != run['base'] or any(not in_scope(path, issue['scope']) for path in changed):
                self._record_attempt(run_id, key, lambda a: a.update(failure='worker exceeded authorized scope'))
                self.pause(run_id, 'scope changed; inspect worktree and reconcile')
                return
            self.store.edit(run_id, lambda r: r['issues'][key].update(status='verifying') if r['status'] == 'running' else None)
            self._record_attempt(run_id, key, lambda a: a.update(phase='verifying', after=after, changed_paths=changed))
            verifier = self.verifier(Path(run['worktree']), lambda: self._cancelled(run_id))
            evidence = []
            for argv in issue['verification']:
                if time.monotonic() >= deadline:
                    self.pause(run_id, 'run wall-clock limit reached during verification; inspect saved checks')
                    return
                if self._cancelled(run_id):
                    return
                prepared = verifier.prepare('command', {'argv': argv, 'timeout': min(120, run['authorization']['verification_timeout'], max(1, int(deadline-time.monotonic())))})
                outcome = verifier.execute(prepared)
                evidence.append({'argv': argv, 'checked_tree': after['digest'], **outcome})
                self._record_attempt(run_id, key, lambda a: a.update(verification=evidence))
            assessments = result.get('acceptance', [])
            accepted = all(any(a.get('criterion') == criterion and a.get('satisfied') is True and a.get('evidence')
                               for a in assessments if isinstance(a, dict)) for criterion in issue['acceptance'])
            passed = bool(evidence) and all(e.get('exit_code') == 0 and e.get('status', 'passed') == 'passed' for e in evidence)
            current = tree_state(run['worktree'])
            if current != after:
                passed = False
            failure = None if passed and accepted and result.get('status') == 'completed' and not result.get('unresolved') else 'required checks/acceptance failed or unresolved; inspect evidence'
            self._record_attempt(run_id, key, lambda a: a.update(phase='verified' if failure is None else 'failed', failure=failure, finished_at=time.time()))
            if self._cancelled(run_id):
                return
            self.store.edit(run_id, lambda r: r.update(checkpoint=current))
            if result.get('followups'):
                from .issues_planning import process_followups
                def discoveries(r):
                    if r['status'] == 'running':
                        r.update(process_followups(r, key, result['followups']))
                discovered = self.store.edit(run_id, discoveries)
                if discovered['issues'][key]['status'] == 'blocked':
                    return
            if result.get('unresolved') and passed:
                self.store.edit(run_id, lambda r: r['issues'][key].update(status='blocked', blocking_decisions=result['unresolved']) if r['status'] == 'running' else None)
                return
            if failure is not None:
                self.store.edit(run_id, lambda r: r['issues'][key].update(status='ready') if r['status'] == 'running' else None)
                continue
            final = {'worker': selection(run['authorization']), 'model': run['authorization']['model'],
                     'usage': result.get('usage'), 'metadata': result.get('metadata'),
                     'summary': result.get('summary'), 'decisions': result.get('decisions', []),
                     'unresolved': result.get('unresolved', []), 'followups': result.get('followups', []),
                     'acceptance': assessments, 'verification': evidence, 'tree': after,
                     'changed_paths': issue_changes, 'diff_sha256': hashlib.sha256(git(run['worktree'], 'diff', run['base']).encode()).hexdigest(),
                     'issue_revision': digest(issue), 'brief_revision': run['brief_revision']}
            # Publication is a single transaction; dependencies never see a partial result.
            def publish(r):
                if r['status'] != 'running':
                    return
                stale = []
                for old_key, old in r['issues'].items():
                    if old_key != key and old['status'] == 'done' and any(in_scope(p, next(i['scope'] for i in r['graph']['issues'] if i['id'] == old_key)) for p in changed_paths(old['result']['tree'], after)):
                        old.update(status='failed', stale_result=True)
                        stale.append(old_key)
                if stale:
                    r.update(status='paused', reason='prior verification became stale: ' + ', '.join(stale))
                    r['issues'][key].update(status='blocked', result=final)
                    return
                r['issues'][key].update(status='done', result=final)
                r['issues'][key]['attempts'][-1]['phase'] = 'published'
            self.store.edit(run_id, publish)
            return

    def reconcile(self, run_id, issue_id, disposition, note):
        if not note.strip() or disposition not in {'retry', 'verify', 'accept-tree', 'reset-worktree'}:
            raise ValueError('explicit inspection note and retry/verify/accept-tree required')
        run = self.store.get(run_id)
        with self.store.lock(run['project']['id']):
            if disposition == 'reset-worktree':
                if run.get('worktree_phase') != 'creating' or Path(run['worktree']).exists():
                    raise ValueError('reset requires absent worktree with saved creation intent')
                listing = git(run['project']['source'], 'worktree', 'list', '--porcelain')
                if ('worktree ' + run['worktree'] + '\n') in listing + '\n':
                    raise ValueError('worktree remains registered; inspect Git metadata first')
                return self.store.edit(run_id, lambda r: r.update(worktree=None, worktree_phase=None, checkpoint=None, reason='worktree intent reset after inspection: ' + note))
            self._assert_current(run)
            current = tree_state(run['worktree'])
            if disposition == 'accept-tree':
                if any(v['status'] in {'running', 'verifying'} for v in run['issues'].values()):
                    raise ValueError('reconcile active issue first')
                # Preserve evidence, but invalidate done results if their changed paths differ.
                def edit(r):
                    for item in r['issues'].values():
                        if item['status'] == 'done' and any(item['result']['tree']['files'].get(p) != current['files'].get(p) for p in item['result']['changed_paths']):
                            item.update(status='failed', stale_result=True)
                    for definition in r['graph']['issues']:
                        if any(r['issues'][dep]['status'] != 'done' for dep in definition['dependencies']):
                            item = r['issues'][definition['id']]
                            if item['status'] == 'done':
                                item.update(status='failed', stale_result=True)
                    r.update(checkpoint=current, worktree_phase='ready')
                    r['events'].append({'reconciliation': note, 'at': time.time(), 'tree': current['digest']})
                return self.store.edit(run_id, edit)
            if issue_id not in run['issues']:
                raise ValueError('unknown issue')
            item = run['issues'][issue_id]
            if item['status'] not in {'running', 'verifying', 'failed'}:
                raise ValueError('issue does not require reconciliation')
            if disposition == 'verify':
                raise ValueError('verify-only recovery requires saved completed implementation; use retry after inspecting it')
            def edit(r):
                item = r['issues'][issue_id]
                if item['attempts']:
                    item['attempts'][-1].update(phase='reconciled', reconciliation=note, replacement_reason='explicit retry after inspection')
                    # Preserve history; next attempt starts fresh for uncertain side effects.
                    item['attempts'][-1]['resume_thread'] = False
                item['status'] = 'ready'
                r.update(checkpoint=current)
            return self.store.edit(run_id, edit)


def status(run):
    """Pure projection: status never creates worktrees, calls providers or recovers."""
    issues = []
    for definition in run['graph']['issues']:
        item = run['issues'][definition['id']]
        attempt = item['attempts'][-1] if item['attempts'] else None
        issues.append({'id': definition['id'], 'status': item['status'],
                       'dependencies': definition['dependencies'], 'attempts': len(item['attempts']),
                       'thread_id': attempt.get('thread_id') if attempt else None,
                       'worker': attempt.get('worker', selection(run['authorization'])) if attempt else selection(run['authorization']),
                       'worker_version': attempt.get('worker_version', attempt.get('codex_version')) if attempt else None,
                       'phase': attempt.get('phase') if attempt else None,
                       'failure': attempt.get('failure') if attempt else None,
                       'blocking_decisions': item.get('blocking_decisions', []),
                       'verification': attempt.get('verification', []) if attempt else [],
                       'result': item.get('result'), 'stale_result': item.get('stale_result', False)})
    return {'id': run['id'], 'status': run['status'], 'reason': run['reason'],
            'project': run['project'], 'base': run['base'], 'worktree': run['worktree'],
            'authorization': run['authorization'], 'issues': issues, 'followups': run.get('followups', []),
            'quota_reset': run.get('quota_reset', 'unknown'),
            'next_action': run['reason'] or ('accept after reviewing results' if run['status'] == 'awaiting_final_review'
                           else 'run/resume' if run['status'] in {'ready', 'paused'} else run['status'])}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog='harness issues', description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path.cwd(), help='Target repository (also on status/resume)')
    subs = parser.add_subparsers(dest='command', required=True)
    run_parser = subs.add_parser('run', help='Authorize and start a local issue graph')
    run_parser.add_argument('definition', type=Path)
    run_parser.add_argument('--model', required=True)
    run_parser.add_argument('--worker', default='codex', help='Explicit issue adapter (default: codex; never falls back)')
    run_parser.add_argument('--authorize', action='store_true', required=True, help='Authorize exact saved graph, scopes and verification commands')
    run_parser.add_argument('--sandbox', choices=['workspace-write', 'read-only'], default='workspace-write')
    run_parser.add_argument('--max-attempts', type=int, default=3)
    run_parser.add_argument('--max-issues', type=int, default=20)
    run_parser.add_argument('--worker-timeout', type=int, default=300)
    run_parser.add_argument('--verification-timeout', type=int, default=60)
    run_parser.add_argument('--run-timeout', type=int, default=1800)
    run_parser.add_argument('--allow-followups', action='store_true')
    run_parser.add_argument('--no-final-review', action='store_true', help='Complete after verified issues without additional human acceptance')
    for name in ('status', 'resume', 'pause', 'cancel', 'accept'):
        p = subs.add_parser(name)
        p.add_argument('run_id')
    p = subs.add_parser('reconcile')
    p.add_argument('run_id')
    p.add_argument('--issue', default='')
    p.add_argument('--outcome', choices=['retry', 'accept-tree', 'reset-worktree'], required=True)
    p.add_argument('--note', required=True)
    p = subs.add_parser('plan')
    p.add_argument('brief', type=Path)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--model', required=True)
    p.add_argument('--worker', default='codex', help='Explicit planning adapter')
    p.add_argument('--authorize', required=True, action='store_true')
    p.add_argument('--timeout', type=int, default=300)
    subs.add_parser('adapters', help='List adapter support without launching workers')
    args = parser.parse_args(argv)
    if args.command == 'adapters':
        from .issues_adapters import information
        print(json.dumps(information(), indent=2))
        return 0
    repo = args.repo.resolve()
    store = project_store(repo, readonly=args.command == 'status')
    controller = Controller(store)
    if args.command == 'plan':
        from .issues_planning import plan
        auth = {'subscription_only': True, 'github_publish': False, 'model': args.model, 'worker': args.worker,
                'sandbox': 'read-only', 'max_attempts': 1, 'max_issues': 20,
                'worker_timeout': args.timeout, 'verification_timeout': 60,
                'run_timeout': args.timeout, 'followups': False, 'final_review': True}
        output = plan(repo, args.brief, args.output, auth, store=store)
        print(json.dumps(output, indent=2))
        return 0
    if args.command == 'run':
        definition = args.definition if args.definition.is_absolute() else repo / args.definition
        auth = {'subscription_only': True, 'github_publish': False, 'model': args.model, 'worker': args.worker,
                'sandbox': args.sandbox, 'max_attempts': args.max_attempts, 'max_issues': args.max_issues,
                'worker_timeout': args.worker_timeout, 'verification_timeout': args.verification_timeout,
                'run_timeout': args.run_timeout, 'followups': args.allow_followups,
                'final_review': not args.no_final_review}
        run = store.create(repo, definition, auth)
        # Print the durable ID before any launch can fail or be interrupted.
        print(json.dumps({'run_id': run['id'], 'authorization': auth}), flush=True)
        result = controller.execute(run['id'])
    elif args.command == 'status':
        result = store.get(args.run_id)
    elif args.command == 'resume':
        result = controller.execute(args.run_id, resume=True)
    elif args.command in {'pause', 'cancel'}:
        result = controller.control(args.run_id, args.command)
    elif args.command == 'reconcile':
        result = controller.reconcile(args.run_id, args.issue, args.outcome, args.note)
    else:
        run = store.get(args.run_id)
        with store.lock(run['project']['id']):
            controller._assert_current(run)
            if run['status'] != 'awaiting_final_review' or tree_state(run['worktree']) != run['checkpoint']:
                raise ValueError('accept requires current verified results awaiting final review')
            result = store.edit(run['id'], lambda r: r.update(status='complete', accepted_at=time.time()))
    print(json.dumps(status(result), indent=2))
    return 0 if args.command == 'status' or result['status'] in {'complete', 'awaiting_final_review', 'cancelled'} else 2
