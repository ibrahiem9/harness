"""Failure-boundary regressions for durable subscription issue execution."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from harness_cli.issues import Controller, Verifier, build_context, changed_paths, main, tree_state
from harness_cli.issues_store import IssueStore, git
from test_issues_controller import FixtureWorker
from test_issues_store import authorization, setup_project


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / 'project'
        self.graph = setup_project(self.repo)
        self.store = IssueStore(self.root / 'state')

    def tearDown(self):
        self.temp.cleanup()

    def save_graph(self):
        (self.repo / 'issues.json').write_text(json.dumps(self.graph))
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '--allow-empty', '-qm', 'test graph'], check=True)

    def run_fixture(self, worker=None, two=False, **limits):
        if two:
            self.graph['issues'].append({**self.graph['issues'][0], 'id': 'two',
                'title': 'Loud greeting', 'dependencies': ['one'],
                'scope': ['extra.py', 'test_extra.py'],
                'verification': [['python3', '-m', 'unittest', 'test_extra']]})
        self.save_graph()
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization(**limits))
        controller = Controller(self.store, worker or FixtureWorker())
        return run, controller

    def test_exact_uncommitted_brief_snapshot_reaches_worker(self):
        (self.repo / 'brief.md').write_text('New intent. Prefer a pure function; reject a server.')
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization())
        controller = Controller(self.store, FixtureWorker())
        run = controller._worktree(run)
        _, manifest = build_context(run, self.graph['issues'][0])
        material = manifest['context']['materials'][0]
        self.assertEqual(material['content'], (self.repo / 'brief.md').read_text())
        self.assertEqual(material['sha256'], run['brief_revision'])
        self.assertNotEqual(material['content'], (Path(run['worktree']) / 'brief.md').read_text())
        self.assertIn('authorized', material['provenance'])

    def test_ignored_out_of_scope_write_is_detected(self):
        (self.repo / '.gitignore').write_text('outside/\n')
        class IgnoredWriter(FixtureWorker):
            def run(self, worktree, *args, **kwargs):
                result = super().run(worktree, *args, **kwargs)
                (worktree / 'outside').mkdir()
                (worktree / 'outside' / 'unauthorized.txt').write_text('outside scope')
                return result
        worker = IgnoredWriter()
        run, controller = self.run_fixture(worker, two=True)
        result = controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        self.assertIn('scope', result['reason'])
        self.assertEqual(result['issues']['two']['status'], 'blocked')
        self.assertEqual(len(worker.calls), 1)
        self.assertIn('outside/unauthorized.txt', tree_state(result['worktree'])['files'])
        self.assertFalse((self.repo / 'outside').exists())

    def test_whitespace_filename_is_preserved_and_fingerprinted(self):
        path = self.repo / ' leading.py'
        path.write_text('before')
        before = tree_state(self.repo)
        self.assertIn(' leading.py', before['files'])
        path.write_text('after')
        after = tree_state(self.repo)
        self.assertEqual(changed_paths(before, after), [' leading.py'])
        self.assertNotEqual(before['digest'], after['digest'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO support required')
    def test_fifo_rejected_without_reading_it(self):
        os.mkfifo(self.repo / 'pipe')
        with self.assertRaisesRegex(ValueError, 'nonregular'):
            tree_state(self.repo)

    def test_pause_and_cancel_win_publication_race(self):
        for action in ('pause', 'cancel'):
            with self.subTest(action=action):
                run, controller = self.run_fixture()
                edit = self.store.edit
                fired = []
                def intercepted(run_id, change):
                    if change.__name__ == 'publish' and not fired:
                        fired.append(True)
                        controller.control(run_id, action)
                    return edit(run_id, change)
                with patch.object(self.store, 'edit', side_effect=intercepted):
                    result = controller.execute(run['id'])
                self.assertTrue(fired)
                self.assertEqual(result['status'], 'paused' if action == 'pause' else 'cancelled')
                self.assertNotEqual(result['issues']['one']['status'], 'done')
                self.assertEqual(result['issues']['one']['attempts'][-1]['phase'], 'verified')
                self.assertEqual(self.store.get(run['id'])['status'], result['status'])

    def test_overlapping_change_invalidates_prior_behavioral_evidence(self):
        class OverlapWorker(FixtureWorker):
            def run(self, worktree, *args, **kwargs):
                result = super().run(worktree, *args, **kwargs)
                if self.calls[-1]['issue'] == 'two':
                    # Loud greeting still passes; original lowercase behavior regresses.
                    (worktree / 'hello.py').write_text("def greeting(): return 'HELLO'\n")
                return result
        worker = OverlapWorker()
        self.graph['issues'].append({**self.graph['issues'][0], 'id': 'two',
            'title': 'Loud greeting', 'dependencies': ['one'],
            'scope': ['hello.py', 'extra.py', 'test_extra.py'],
            'verification': [['python3', '-m', 'unittest', 'test_extra']]})
        run, controller = self.run_fixture(worker)
        result = controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused', result.get('reason'))
        self.assertIn('stale', result['reason'])
        self.assertEqual(result['issues']['one']['status'], 'failed')
        self.assertTrue(result['issues']['one']['stale_result'])
        self.assertNotEqual(result['issues']['two']['status'], 'done')
        self.assertEqual(len(worker.calls), 2)

    def test_creation_intent_before_git_can_be_explicitly_reset(self):
        run, controller = self.run_fixture()
        missing = self.store.root / 'worktrees' / run['id']
        self.store.edit(run['id'], lambda r: r.update(status='paused', worktree=str(missing), worktree_phase='creating'))
        result = controller.execute(run['id'], resume=True)
        self.assertEqual(result['status'], 'paused')
        self.assertFalse(missing.exists())
        result = controller.reconcile(run['id'], '', 'reset-worktree', 'Inspected Git registry: no tree was created')
        self.assertIsNone(result['worktree'])
        result = controller.execute(run['id'], resume=True)
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))

    def test_creation_intent_after_git_requires_explicit_tree_acceptance(self):
        run, controller = self.run_fixture()
        target = self.store.root / 'worktrees' / run['id']
        target.parent.mkdir(parents=True)
        git(self.repo, 'worktree', 'add', '--detach', str(target), run['base'])
        self.store.edit(run['id'], lambda r: r.update(status='paused', worktree=str(target), worktree_phase='creating'))
        result = controller.execute(run['id'], resume=True)
        self.assertIn('reconciliation', result['reason'])
        with self.assertRaisesRegex(ValueError, 'absent worktree'):
            controller.reconcile(run['id'], '', 'reset-worktree', 'Cannot reset an existing tree')
        result = controller.reconcile(run['id'], '', 'accept-tree', 'Inspected registered worktree and base; no worker launched')
        self.assertEqual(result['worktree_phase'], 'ready')
        result = controller.execute(run['id'], resume=True)
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))

    def test_status_is_read_only_and_never_runs_recovery(self):
        run, controller = self.run_fixture()
        self.store.edit(run['id'], lambda r: r.update(status='paused', reason='manual pause'))
        before = {p.name: (p.stat().st_mtime_ns, p.stat().st_ctime_ns, p.stat().st_mode, p.read_bytes())
                  for p in self.store.root.iterdir() if p.is_file()}
        readonly = IssueStore(self.store.root, readonly=True)
        with patch('harness_cli.issues.project_store', return_value=readonly), \
             patch.object(Controller, 'execute', side_effect=AssertionError('status dispatched')), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(['--repo', str(self.repo), 'status', run['id']]), 0)
        self.assertEqual(json.loads(output.getvalue())['reason'], 'manual pause')
        after = {p.name: (p.stat().st_mtime_ns, p.stat().st_ctime_ns, p.stat().st_mode, p.read_bytes())
                 for p in self.store.root.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        self.assertIsNone(readonly.get(run['id'])['worktree'])
        with self.assertRaisesRegex(ValueError, 'read-only'):
            readonly.edit(run['id'], lambda r: r.update(status='ready'))

    def test_duplicate_controller_never_dispatches(self):
        worker = FixtureWorker()
        run, controller = self.run_fixture(worker)
        with self.store.lock(run['project']['id']):
            with self.assertRaisesRegex(ValueError, 'another controller'):
                controller.execute(run['id'])
        self.assertEqual(worker.calls, [])
        self.assertIsNone(self.store.get(run['id'])['worktree'])

    def test_crash_before_publication_never_replays_without_reconciliation(self):
        worker = FixtureWorker()
        run, controller = self.run_fixture(worker)
        edit = self.store.edit
        def interrupted(run_id, change):
            if change.__name__ == 'publish':
                raise KeyboardInterrupt()
            return edit(run_id, change)
        with patch.object(self.store, 'edit', side_effect=interrupted):
            result = controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['issues']['one']['attempts'][-1]['phase'], 'verified')
        self.assertEqual(result['issues']['one']['status'], 'verifying')
        result = Controller(self.store, worker).execute(run['id'], resume=True)
        self.assertIn('reconciliation', result['reason'])
        self.assertEqual(len(worker.calls), 1)
        self.assertEqual(result['issues']['one']['attempts'][-1]['verification'][0]['exit_code'], 0)

    def test_crash_after_publication_advances_without_duplicate_work(self):
        worker = FixtureWorker()
        run, controller = self.run_fixture(worker, two=True)
        edit = self.store.edit
        fired = []
        def interrupted(run_id, change):
            result = edit(run_id, change)
            if change.__name__ == 'publish' and not fired:
                fired.append(True)
                raise KeyboardInterrupt()
            return result
        with patch.object(self.store, 'edit', side_effect=interrupted):
            result = controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['issues']['one']['status'], 'done')
        result = Controller(self.store, worker).execute(run['id'], resume=True)
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))
        self.assertEqual([call['issue'] for call in worker.calls], ['one', 'two'])
        self.assertNotEqual(worker.calls[0]['thread'], worker.calls[1]['thread'])

    def test_failure_evidence_and_cumulative_changes_reach_repair(self):
        worker = FixtureWorker(fail_first=True)
        run, controller = self.run_fixture(worker)
        result = controller.execute(run['id'])
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))
        previous = worker.calls[1]['context']['previous_failure']
        self.assertIn('FAIL', previous['verification'][0]['output'])
        self.assertEqual(previous['verification'][0]['argv'], ['python3', '-m', 'unittest', 'test_hello'])
        self.assertEqual(result['issues']['one']['result']['changed_paths'], ['hello.py', 'test_hello.py'])

    def test_crash_after_launch_intent_never_dispatches_implicitly(self):
        worker = FixtureWorker()
        run, controller = self.run_fixture(worker)
        edit = self.store.edit
        fired = []
        def interrupted(run_id, change):
            result = edit(run_id, change)
            if change.__name__ == 'launch' and not fired:
                fired.append(True)
                raise KeyboardInterrupt()
            return result
        with patch.object(self.store, 'edit', side_effect=interrupted):
            result = controller.execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        attempt = result['issues']['one']['attempts'][-1]
        self.assertEqual(attempt['phase'], 'launch_intent')
        self.assertIsNone(attempt['thread_id'])
        result = Controller(self.store, worker).execute(run['id'], resume=True)
        self.assertIn('reconciliation', result['reason'])
        self.assertEqual(worker.calls, [])

    def test_verification_interruption_retains_uncertainty(self):
        for phase in ('before_check', 'after_check'):
            with self.subTest(phase=phase):
                worker = FixtureWorker()
                run, controller = self.run_fixture(worker)
                class InterruptedVerifier(Verifier):
                    def prepare(self, *args, **kwargs):
                        if phase == 'before_check':
                            raise KeyboardInterrupt()
                        return super().prepare(*args, **kwargs)

                    def execute(self, *args, **kwargs):
                        super().execute(*args, **kwargs)
                        raise KeyboardInterrupt()
                controller.verifier = InterruptedVerifier
                result = controller.execute(run['id'])
                self.assertEqual(result['status'], 'paused')
                item = result['issues']['one']
                self.assertEqual(item['status'], 'verifying')
                self.assertEqual(item['attempts'][-1]['phase'], 'verifying')
                self.assertEqual(item['attempts'][-1]['verification'], [])
                result = Controller(self.store, worker).execute(run['id'], resume=True)
                self.assertIn('reconciliation', result['reason'])
                self.assertEqual(len(worker.calls), 1)

    def test_state_refuses_late_symlink_and_hardlink_replacement(self):
        run, _ = self.run_fixture()
        backup = self.root / 'database-copy'
        backup.write_bytes(self.store.path.read_bytes())
        self.store.path.unlink()
        self.store.path.symlink_to(backup)
        with self.assertRaises((OSError, ValueError)):
            self.store.get(run['id'])
        self.store.path.unlink()
        os.link(backup, self.store.path)
        with self.assertRaisesRegex(ValueError, 'private regular file'):
            self.store.get(run['id'])

    def test_readonly_missing_store_does_not_create_state(self):
        target = self.root / 'absent-state'
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            IssueStore(target, readonly=True)
        self.assertFalse(target.exists())
