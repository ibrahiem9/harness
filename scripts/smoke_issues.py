#!/usr/bin/env python3
"""Opt-in bounded subscription smoke in a disposable Git project (never API mode)."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time

from harness_cli.issues import Controller, tree_state
from harness_cli.issues_planning import plan
from harness_cli.issues_store import IssueStore, git
from harness_cli.issues_worker import NativeIssueWorker

BRIEF = '''Build an offline greeting library using only Python standard library.
Preferred solution: simple pure functions. Rejected: web services or dependencies.
Non-goals: UI, network, packaging, commits, GitHub publication.
Decompose into exactly TWO dependent issues with narrow filename scopes:
1. greeting.py: greet(name) returns "Hello, NAME!", stripping outer whitespace;
   empty or whitespace-only name raises ValueError. Add test_greeting.py with
   meaningful unittest cases for normal, trimmed and empty names.
2. loud.py imports greet and loud_greet(name) returns greet(name).upper().
   Add test_loud.py covering a normal name and propagated empty-name error.
   Depends on first issue; do not modify its files. Check both unittest modules.
Use system python3 -m unittest commands. No shell strings or custom runtimes.
Each issue has two concise executable-test-backed acceptance criteria.
Do not run tests in workers; the controller runs them. Do not create cache files.
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', required=True, action='store_true')
    parser.add_argument('--model', required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists():
        parser.error('report already exists; choose a new evidence file')
    started = time.time()
    report = {'started_at': started, 'model': args.model, 'fixture': False,
              'limits': {'planning_seconds': 120, 'worker_seconds': 120,
                         'run_seconds': 300, 'verification_seconds': 20,
                         'attempts_per_issue': 2, 'maximum_issues': 2}}
    source = Path(__file__).resolve().parents[1]
    report['harness_base_commit'] = git(source, 'rev-parse', 'HEAD')
    source_digest = hashlib.sha256()
    for path in sorted((source / 'src/harness_cli').glob('issues*.py')):
        source_digest.update(path.name.encode() + b'\0' + path.read_bytes())
    report['issue_implementation_sha256'] = source_digest.hexdigest()
    report['tracked_diff_sha256'] = hashlib.sha256(git(source, 'diff', 'HEAD').encode()).hexdigest()
    with tempfile.TemporaryDirectory(prefix='harness-issues-live-') as directory:
        root = Path(directory).resolve()
        repo = root / 'project'
        repo.mkdir()
        git(repo, 'init', '-q')
        git(repo, 'config', 'user.name', 'Harness smoke')
        git(repo, 'config', 'user.email', 'smoke@example.invalid')
        (repo / 'brief.md').write_text(BRIEF)
        git(repo, 'add', 'brief.md')
        git(repo, 'commit', '-qm', 'disposable initial brief')
        store = IssueStore(root / 'private')
        auth = {'subscription_only': True, 'github_publish': False, 'model': args.model,
                'sandbox': 'read-only', 'max_attempts': 2, 'max_issues': 2,
                'worker_timeout': 120, 'verification_timeout': 20, 'run_timeout': 300,
                'followups': False, 'final_review': True}
        worker = NativeIssueWorker()
        run = None
        try:
            report['preflight'] = worker.preflight(repo, args.model, 'read-only')
            planned = plan(repo, 'brief.md', 'issues.json', auth, store=store, worker=worker)
            report['planning'] = {k: planned[k] for k in ('id', 'thread_id', 'graph_revision', 'brief_revision', 'status')}
            report['graph'] = planned['graph']
            # Save created definitions as authorized source evidence; runner handles
            # an untracked generated definition and exact saved brief without commit.
            auth['sandbox'] = 'workspace-write'
            run = store.create(repo, repo / 'issues.json', auth)
            report['run_id'] = run['id']
            result = Controller(store, worker).execute(run['id'])
            report['run_status'] = result['status']
            report['reason'] = result['reason']
            report['issues'] = {}
            for key, item in result['issues'].items():
                report['issues'][key] = {'status': item['status'], 'attempts': [
                    {'phase': a['phase'], 'thread_id': a['thread_id'], 'failure': a['failure'],
                     'verification': a['verification'], 'context_digest': a['context_manifest']['digest'],
                     'prerequisites': list(a['context_manifest']['context']['prerequisites']),
                     'summary': a.get('implementation', {}).get('summary'),
                     'unresolved': a.get('implementation', {}).get('unresolved'),
                     'acceptance': a.get('implementation', {}).get('acceptance'),
                     'metadata': a.get('implementation', {}).get('metadata'),
                     'lifecycle': a.get('implementation', {}).get('lifecycle', a.get('lifecycle', []))}
                    for a in item['attempts']]}
            ids = [a['thread_id'] for item in result['issues'].values() for a in item['attempts'] if a['thread_id']]
            report['distinct_issue_threads'] = len(set(ids)) >= 2
            report['source_isolated'] = not (repo / 'greeting.py').exists() and not (repo / 'loud.py').exists()
            report['passed'] = result['status'] == 'awaiting_final_review' and report['distinct_issue_threads'] and report['source_isolated']
        except Exception as error:
            for checkpoint in (store.root / 'plans').glob('*/plan.json'):
                saved_plan = json.loads(checkpoint.read_text())
                report['planning_failure'] = {k: saved_plan.get(k) for k in ('status', 'reason', 'thread_id', 'result')}
            report.update(passed=False, error_category=getattr(error, 'category', type(error).__name__),
                          limitation=str(error))
        finally:
            worker.cancel()
            if run:
                saved = store.get(run['id'])
                if saved['worktree'] and Path(saved['worktree']).exists():
                    git(repo, 'worktree', 'remove', '--force', saved['worktree'])
            report['cleanup'] = 'native process groups stopped; disposable worktrees, repository and private state removed'
    report['elapsed_seconds'] = round(time.time() - started, 2)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'report': str(args.report), 'passed': report.get('passed'),
                      'status': report.get('run_status'), 'limitation': report.get('limitation')}, indent=2))
    return 0 if report.get('passed') else 1


if __name__ == '__main__':
    raise SystemExit(main())
