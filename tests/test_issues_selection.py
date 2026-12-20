"""Explicit adapter selection, immutable resume identity, and controller checks."""
from contextlib import redirect_stdout
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from harness_cli import issues_adapters
from harness_cli.issues import Controller, main
from harness_cli.issues_contract import IssueWorkerError
from test_issues_store import StoreTests, authorization
from test_issues_controller import FixtureWorker


class SelectionTests(StoreTests):
    def test_saved_selection_is_immutable_and_legacy_defaults_to_codex(self):
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization(worker='claude'))
        self.assertEqual(run['authorization']['worker'], 'claude')
        with self.assertRaisesRegex(ValueError, 'immutable'):
            self.store.edit(run['id'], lambda r: r['authorization'].update(worker='codex'))
        self.assertEqual(issues_adapters.selection({'model': 'arbitrary'}), 'codex')
        with self.assertRaisesRegex(ValueError, 'Unknown'):
            self.store.create(self.repo, self.repo / 'issues.json', authorization(worker='misspelled'))

    def test_unsupported_adapter_never_falls_back_or_calls_verification(self):
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization(worker='grok'))
        with patch('harness_cli.issues_worker.NativeIssueWorker') as native, patch('harness_cli.issues.Verifier') as verify:
            result = Controller(self.store, verifier=verify).execute(run['id'])
        self.assertEqual(result['status'], 'paused')
        self.assertIn('unsupported', result['reason'])
        native.assert_not_called()
        verify.assert_not_called()
        self.assertEqual(result['issues']['one']['attempts'], [])

    def test_restart_constructs_persisted_adapter(self):
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization(worker='claude'))
        worker = FixtureWorker()
        with patch('harness_cli.issues.create_worker', return_value=worker) as factory:
            result = Controller(self.store).execute(run['id'])
        self.assertEqual(result['status'], 'awaiting_final_review', result['reason'])
        factory.assert_called_once_with('claude')
        self.assertEqual(result['issues']['one']['attempts'][0]['worker'], 'claude')
        self.assertEqual(result['issues']['one']['result']['worker'], 'claude')

    def test_adapter_listing_never_loads_extensions_or_creates_store(self):
        entry = SimpleNamespace(name='local-test', load=lambda: self.fail('listing loaded executable code'))
        output = io.StringIO()
        with patch.object(issues_adapters, 'entry_points', return_value=[entry]), patch('harness_cli.issues.project_store') as store, redirect_stdout(output):
            self.assertEqual(main(['adapters']), 0)
        store.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['local-test']['status'], 'extension-unverified')

    def test_extension_loads_only_selected_factory_and_requires_contract(self):
        worker = FixtureWorker()
        worker.cancel = lambda: None
        entry = SimpleNamespace(name='local-test', load=lambda: lambda: worker)
        with patch.object(issues_adapters, 'entry_points', return_value=[entry]):
            self.assertIs(issues_adapters.create_worker('local-test'), worker)
        entry.load = lambda: lambda: object()
        with patch.object(issues_adapters, 'entry_points', return_value=[entry]), self.assertRaises(IssueWorkerError):
            issues_adapters.create_worker('local-test')

    def test_controller_rejects_malformed_result_before_verification_or_persistence(self):
        for corruption in ('session', 'schema', 'credential'):
            with self.subTest(corruption=corruption):
                worker = FixtureWorker()
                original = worker.run
                def run(*args, **kwargs):
                    result = original(*args, **kwargs)
                    if corruption == 'session':
                        result['thread_id'] = 'another-session'
                    elif corruption == 'schema':
                        result['decisions'] = 'malformed'
                    else:
                        result['summary'] = 'Bearer private-test-credential'
                    return result
                worker.run = run
                saved = self.store.create(self.repo, self.repo / 'issues.json', authorization())
                verifier = unittest.mock.Mock()
                result = Controller(self.store, worker, verifier).execute(saved['id'])
                self.assertEqual(result['status'], 'paused')
                attempt = result['issues']['one']['attempts'][-1]
                self.assertNotIn('implementation', attempt)
                self.assertEqual(attempt['verification'], [])
                self.assertIsNone(result['issues']['one']['result'])
                verifier.assert_not_called()
