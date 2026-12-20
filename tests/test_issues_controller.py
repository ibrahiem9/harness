import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from harness_cli.issues import Controller, Verifier, build_context, tree_state
from harness_cli.issues_store import digest
from test_issues_store import StoreTests, authorization


class FixtureWorker:
    def __init__(self, fail_first=False, false_success=False, crash=False):
        self.calls = []
        self.fail_first = fail_first
        self.false_success = false_success
        self.crash = crash

    def run(self, worktree, model, sandbox, context, timeout, thread_id=None, on_thread=None, cancelled=None):
        data = json.loads(context)
        key = data['issue']['id']
        thread = thread_id or 'thread-' + key
        on_thread(thread)
        self.calls.append({'issue': key, 'thread': thread, 'context': data})
        if self.crash:
            (worktree / 'hello.py').write_text("def greeting(): return 'uncertain'\n")
            raise KeyboardInterrupt()
        if key == 'one':
            wrong = self.false_success or self.fail_first and len(self.calls) == 1
            (worktree / 'hello.py').write_text("def greeting(): return '" + ('wrong' if wrong else 'hello') + "'\n")
            (worktree / 'test_hello.py').write_text("import unittest\nfrom hello import greeting\nclass Test(unittest.TestCase):\n def test_greeting(self): self.assertEqual(greeting(), 'hello')\n")
        else:
            assert 'one' in data['prerequisites']
            assert "return 'hello'" in (worktree / 'hello.py').read_text()
            (worktree / 'extra.py').write_text('from hello import greeting\ndef loud(): return greeting().upper()\n')
            (worktree / 'test_extra.py').write_text("import unittest\nfrom extra import loud\nclass Test(unittest.TestCase):\n def test_loud(self): self.assertEqual(loud(), 'HELLO')\n")
        return {'thread_id': thread, 'status': 'completed', 'summary': 'Implemented ' + key,
                'decisions': [], 'unresolved': [], 'followups': [],
                'acceptance': [{'criterion': a, 'satisfied': True, 'evidence': 'behavioral test'} for a in data['issue']['acceptance']]}


class ControllerTests(StoreTests):
    def make_run(self, worker, **auth):
        two = {**self.graph['issues'][0], 'id': 'two', 'title': 'Loud greeting', 'dependencies': ['one'],
               'scope': ['extra.py', 'test_extra.py'], 'verification': [['python3', '-m', 'unittest', 'test_extra']]}
        self.graph['issues'].append(two)
        (self.repo / 'issues.json').write_text(json.dumps(self.graph))
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-qm', 'graph'], check=True)
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization(**auth))
        self.controller = Controller(self.store, worker)
        return run

    def test_two_issue_chain_real_checks_and_source_isolation(self):
        worker = FixtureWorker()
        run = self.make_run(worker)
        # An unrelated source edit must be preserved and not copied into the worktree.
        (self.repo / 'local.txt').write_text('unrelated')
        result = self.controller.execute(run['id'])
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))
        self.assertEqual([c['thread'] for c in worker.calls], ['thread-one', 'thread-two'])
        self.assertEqual([v['status'] for v in result['issues'].values()], ['done', 'done'])
        self.assertIn('one', worker.calls[1]['context']['prerequisites'])
        self.assertFalse((self.repo / 'hello.py').exists())
        self.assertEqual((self.repo / 'local.txt').read_text(), 'unrelated')
        for item in result['issues'].values():
            self.assertEqual(item['result']['verification'][0]['exit_code'], 0)
            self.assertIn('OK', item['result']['verification'][0]['output'])
        self.assertEqual(self.controller.execute(run['id'], resume=True), result)
        self.assertEqual(len(worker.calls), 2)

    def test_failure_then_same_issue_repair_is_retained(self):
        worker = FixtureWorker(fail_first=True)
        run = self.make_run(worker, final_review=False)
        result = self.controller.execute(run['id'])
        self.assertEqual(result['status'], 'complete', result.get('reason'))
        attempts = result['issues']['one']['attempts']
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0]['verification'][0]['exit_code'], 0)
        self.assertEqual(attempts[1]['verification'][0]['exit_code'], 0)
        self.assertEqual([c['thread'] for c in worker.calls[:2]], ['thread-one', 'thread-one'])

    def test_false_success_never_unblocks(self):
        worker = FixtureWorker(false_success=True)
        run = self.make_run(worker)
        result = self.controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['issues']['one']['status'], 'failed')
        self.assertEqual(result['issues']['two']['status'], 'blocked')
        self.assertEqual(len(worker.calls), 2)

    def test_interruption_never_replays_uncertain_work(self):
        worker = FixtureWorker(crash=True)
        run = self.make_run(worker)
        result = self.controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        worker.crash = False
        result = Controller(self.store, worker).execute(run['id'], resume=True)
        self.assertIn('reconciliation', result['reason'])
        self.assertEqual(len(worker.calls), 1)
        self.controller.reconcile(run['id'], 'one', 'retry', 'Inspected partial greeting; replacement authorized')
        result = self.controller.execute(run['id'], resume=True)
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))

    def test_changed_brief_and_stale_worktree_pause(self):
        run = self.make_run(FixtureWorker())
        (self.repo / 'brief.md').write_text('New intent')
        result = self.controller.execute(run['id'])
        self.assertIn('revisions changed', result['reason'])
        self.assertIsNone(result['worktree'])

    def test_context_bound_and_no_parent_memory(self):
        run = self.make_run(FixtureWorker())
        run = self.controller._worktree(run)
        context, manifest = build_context(run, self.graph['issues'][0])
        self.assertLess(len(context.encode()), 60001)
        self.assertEqual([m['reference'] for m in manifest['context']['materials']], ['brief.md'])
        run['inputs']['brief.md']['content'] = 'X' * 60001
        with self.assertRaisesRegex(ValueError, 'context exceeds'):
            build_context(run, self.graph['issues'][0])

    def test_manual_pause_and_cancel_are_durable(self):
        worker = FixtureWorker()
        run = self.make_run(worker)
        self.controller.control(run['id'], 'pause')
        self.assertEqual(self.controller.execute(run['id'])['status'], 'paused')
        self.assertEqual(worker.calls, [])
        self.controller.control(run['id'], 'cancel')
        self.assertEqual(self.controller.execute(run['id'], resume=True)['status'], 'cancelled')
        self.assertEqual(worker.calls, [])

    def test_verification_timeout_and_cancellation(self):
        verifier = Verifier(self.repo, lambda: False)
        prepared = verifier.prepare('command', {'argv': ['python3', '-c', 'import time; time.sleep(3)'], 'timeout': .1})
        self.assertEqual(verifier.execute(prepared)['status'], 'timeout')
        verifier = Verifier(self.repo, lambda: True)
        prepared = verifier.prepare('command', {'argv': ['python3', '-c', 'import time; time.sleep(3)'], 'timeout': 2})
        self.assertEqual(verifier.execute(prepared)['status'], 'cancelled')
