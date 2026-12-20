"""Public CLI integration with disposable projects and behavioral verification."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness_cli import cli, issues
from harness_cli.issues_store import IssueStore
from harness_cli.issues_worker import IssueWorkerError
from test_issues_controller import FixtureWorker
from test_issues_planning import PlanWorker
from test_issues_store import authorization, setup_project


def decode_output(text):
    decoder = json.JSONDecoder()
    values = []
    while text.strip():
        text = text.lstrip()
        value, end = decoder.raw_decode(text)
        values.append(value)
        text = text[end:]
    return values


class QuotaWorker(FixtureWorker):
    def __init__(self):
        super().__init__()
        self.exhausted = True
        self.preflight_calls = 0
        self.lifecycle = [{'event': 'account_verified', 'auth': 'chatgpt', 'provider': 'openai'}]

    def run(self, *args, **kwargs):
        self.preflight_calls += 1
        if self.exhausted:
            raise IssueWorkerError('quota', 'Included subscription usage exhausted; quota reset unknown')
        return super().run(*args, **kwargs)


class DiscoveryWorker(FixtureWorker):
    def __init__(self, proposal):
        super().__init__()
        self.proposal = proposal

    def run(self, worktree, model, sandbox, context, timeout, thread_id=None, on_thread=None, cancelled=None):
        data = json.loads(context)
        key = data['issue']['id']
        if key == 'helper':
            thread = thread_id or 'thread-helper'
            on_thread(thread)
            self.calls.append({'issue': key, 'thread': thread, 'context': data})
            (worktree / 'helper.py').write_text("def shared(): return 'hello'\n")
            (worktree / 'test_helper.py').write_text("import unittest\nfrom helper import shared\nclass Test(unittest.TestCase):\n def test_shared(self): self.assertEqual(shared(), 'hello')\n")
            return {'thread_id': thread, 'status': 'completed', 'summary': 'Shared helper',
                    'decisions': [], 'unresolved': [], 'followups': [],
                    'acceptance': [{'criterion': a, 'satisfied': True, 'evidence': 'behavioral test'} for a in data['issue']['acceptance']]}
        result = super().run(worktree, model, sandbox, context, timeout, thread_id,
                             on_thread, cancelled)
        if key == 'one' and sum(c['issue'] == 'one' for c in self.calls) == 1:
            result['followups'] = [copy.deepcopy(self.proposal)]
        elif key == 'one':
            assert data['prerequisites']['helper']['verification'][0]['exit_code'] == 0
            assert (worktree / 'helper.py').is_file()
        return result


class IssueCLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / 'repo'
        self.graph = setup_project(self.repo)
        self.state_patch = patch.object(issues, 'STATE', self.root / 'private-state')
        self.state_patch.start()

    def tearDown(self):
        self.state_patch.stop()
        self.temp.cleanup()

    def invoke(self, *arguments, worker=None):
        output, errors = io.StringIO(), io.StringIO()
        with patch('harness_cli.issues_worker.NativeIssueWorker', return_value=worker) as factory:
            with redirect_stdout(output), redirect_stderr(errors):
                code = cli.main(['issues', '--repo', str(self.repo), *map(str, arguments)])
        return code, decode_output(output.getvalue()), errors.getvalue(), factory.call_count

    def start(self, worker, *options, definition='issues.json'):
        return self.invoke('run', definition, '--model', 'fixture-model', '--authorize',
                           '--worker-timeout', 30, '--verification-timeout', 10,
                           '--run-timeout', 120, *options, worker=worker)

    def store(self):
        return issues.project_store(self.repo)

    def save_graph(self):
        (self.repo / 'issues.json').write_text(json.dumps(self.graph))

    def add_second(self):
        self.graph['issues'].append({**copy.deepcopy(self.graph['issues'][0]),
            'id': 'two', 'title': 'Loud greeting', 'dependencies': ['one'],
            'scope': ['extra.py', 'test_extra.py'],
            'verification': [['python3', '-m', 'unittest', 'test_extra']]})

    def test_run_status_accept_and_readonly_status(self):
        worker = FixtureWorker()
        code, values, errors, _ = self.start(worker)
        self.assertEqual(code, 0, errors or values)
        run_id = values[0]['run_id']
        self.assertEqual(values[1]['status'], 'awaiting_final_review')
        self.assertEqual(values[1]['issues'][0]['verification'][0]['exit_code'], 0)
        self.assertFalse((self.repo / 'hello.py').exists())
        snapshot = self.store().get(run_id)
        code, values, errors, constructions = self.invoke('status', run_id)
        self.assertEqual(code, 0, errors)
        self.assertEqual(constructions, 0)
        self.assertEqual(self.store().get(run_id), snapshot)
        self.assertEqual(values[0]['issues'][0]['thread_id'], 'thread-one')
        code, values, errors, constructions = self.invoke('accept', run_id)
        self.assertEqual(code, 0, errors)
        self.assertEqual(values[0]['status'], 'complete')
        self.assertEqual(constructions, 0)
        self.assertEqual(len(worker.calls), 1)

    def test_pause_resume_reuses_authorization_and_cancel_is_terminal(self):
        store = self.store()
        saved = store.create(self.repo, self.repo / 'issues.json', authorization())
        code, values, errors, constructions = self.invoke('pause', saved['id'])
        self.assertEqual(code, 2, errors)
        self.assertEqual(values[0]['reason'], 'manual pause')
        self.assertEqual(constructions, 0)
        worker = FixtureWorker()
        code, values, errors, _ = self.invoke('resume', saved['id'], worker=worker)
        self.assertEqual(code, 0, errors or values)
        self.assertEqual(values[0]['authorization'], saved['authorization'])
        other = store.create(self.repo, self.repo / 'issues.json', authorization())
        code, values, errors, _ = self.invoke('cancel', other['id'])
        self.assertEqual(code, 0, errors)
        self.assertEqual(values[0]['status'], 'cancelled')
        code, values, errors, constructions = self.invoke('resume', other['id'], worker=worker)
        self.assertEqual(code, 0, errors)
        self.assertEqual(values[0]['status'], 'cancelled')
        self.assertEqual(constructions, 0)
        self.assertEqual(len(worker.calls), 1)

    def test_reconcile_interrupt_requires_inspection_before_new_attempt(self):
        worker = FixtureWorker(crash=True)
        code, values, errors, _ = self.start(worker)
        self.assertEqual(code, 2, errors)
        run_id = values[0]['run_id']
        worker.crash = False
        code, values, errors, constructions = self.invoke('resume', run_id, worker=worker)
        self.assertEqual(code, 2, errors)
        self.assertIn('reconciliation required', values[0]['reason'])
        self.assertEqual(constructions, 0)
        self.assertEqual(len(worker.calls), 1)
        code, values, errors, _ = self.invoke('reconcile', run_id, '--issue', 'one',
            '--outcome', 'retry', '--note', 'Inspected partial greeting and safe replacement')
        self.assertEqual(code, 2, errors)
        self.assertEqual(values[0]['issues'][0]['status'], 'ready')
        self.assertFalse(self.store().get(run_id)['issues']['one']['attempts'][0]['resume_thread'])
        code, values, errors, _ = self.invoke('resume', run_id, worker=worker)
        self.assertEqual(code, 0, errors or values)
        self.assertEqual(len(worker.calls), 2)
        self.assertEqual(values[0]['status'], 'awaiting_final_review')

    def test_accept_rejects_stale_tree_without_provider_calls(self):
        code, values, errors, _ = self.start(FixtureWorker())
        self.assertEqual(code, 0, errors)
        run_id = values[0]['run_id']
        (Path(values[1]['worktree']) / 'hello.py').write_text("def greeting(): return 'regression'\n")
        code, values, errors, constructions = self.invoke('accept', run_id)
        self.assertNotEqual(code, 0)
        self.assertIn('current verified results', errors)
        self.assertEqual(constructions, 0)
        self.assertEqual(self.store().get(run_id)['status'], 'awaiting_final_review')

    def test_plan_untracked_output_then_two_issue_run_reconstructs_context(self):
        self.add_second()
        planning = PlanWorker(self.graph)
        code, values, errors, _ = self.invoke('plan', 'brief.md', '--output', 'planned.json',
            '--model', 'fixture-model', '--authorize', '--timeout', 30, worker=planning)
        self.assertEqual(code, 0, errors)
        self.assertTrue((self.repo / 'planned.json').is_file())
        self.assertEqual(values[0]['graph'], self.graph)
        # No intermediate commit is needed between planning and execution.
        worker = FixtureWorker()
        code, values, errors, _ = self.start(worker, definition='planned.json')
        self.assertEqual(code, 0, errors or values)
        self.assertEqual([c['issue'] for c in worker.calls], ['one', 'two'])
        self.assertNotEqual(worker.calls[0]['thread'], worker.calls[1]['thread'])
        self.assertEqual(worker.calls[1]['context']['prerequisites']['one']['verification'][0]['exit_code'], 0)
        self.assertEqual(values[1]['status'], 'awaiting_final_review')

    def test_discovered_prerequisite_finishes_before_parent_continues(self):
        self.add_second()
        self.graph['issues'][0]['scope'] += ['helper.py', 'test_helper.py']
        self.save_graph()
        proposal = {**copy.deepcopy(self.graph['issues'][0]), 'id': 'helper', 'title': 'Shared helper',
                    'scope': ['helper.py', 'test_helper.py'], 'dependencies': [],
                    'acceptance': ['Shared helper returns hello'],
                    'verification': [['python3', '-m', 'unittest', 'test_helper']],
                    'evidence': 'Greeting implementation requires a reusable helper',
                    'parent': 'one', 'required_for': 'one'}
        worker = DiscoveryWorker(proposal)
        code, values, errors, _ = self.start(worker, '--allow-followups')
        self.assertEqual(code, 0, errors or values)
        self.assertEqual([c['issue'] for c in worker.calls], ['one', 'helper', 'one', 'two'])
        saved = self.store().get(values[0]['run_id'])
        self.assertEqual(saved['graph']['issues'][0]['dependencies'], ['helper'])
        self.assertTrue(all(i['status'] == 'done' for i in saved['issues'].values()))
        self.assertEqual(len(saved['followups']), 1)
        self.assertEqual(len(saved['issues']['one']['attempts']), 2)

    def test_quota_checkpoints_without_retry_and_explicit_resume_preserves_scope(self):
        worker = QuotaWorker()
        code, values, errors, _ = self.start(worker)
        self.assertEqual(code, 2, errors)
        run_id = values[0]['run_id']
        paused = values[1]
        self.assertEqual(paused['status'], 'paused')
        self.assertIn('quota', paused['reason'])
        self.assertEqual(paused['quota_reset'], 'unknown')
        self.assertEqual(worker.preflight_calls, 1)
        self.assertEqual(paused['issues'][0]['status'], 'ready')
        self.assertIsNone(paused['issues'][0]['thread_id'])
        before = self.store().get(run_id)
        code, values, errors, constructions = self.invoke('status', run_id, worker=worker)
        self.assertEqual(code, 0, errors)
        self.assertEqual(constructions, 0)
        self.assertEqual(worker.preflight_calls, 1)
        self.assertEqual(self.store().get(run_id), before)
        worker.exhausted = False
        code, values, errors, _ = self.invoke('resume', run_id, worker=worker)
        self.assertEqual(code, 0, errors or values)
        self.assertEqual(worker.preflight_calls, 2)
        self.assertEqual(values[0]['authorization'], paused['authorization'])
        after = self.store().get(run_id)
        self.assertEqual(after['issues']['one']['attempts'][0]['failure'], 'quota')
        self.assertEqual(after['issues']['one']['attempts'][1]['phase'], 'published')
