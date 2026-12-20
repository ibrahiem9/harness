"""Claude protocol fixtures: these do not certify live provider support."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from harness_cli.issues_claude import ClaudeIssueWorker
from harness_cli.issues_contract import IssueWorkerError

RESULT = {'summary': 'Implemented behavior', 'decisions': [], 'unresolved': [],
          'followups': [], 'acceptance': [
              {'criterion': 'Works', 'satisfied': True, 'evidence': 'Ready for controller checks'}]}


def proposal(action='finish', arguments=None):
    return {'action': action, 'arguments': arguments or {},
            'result': copy.deepcopy(RESULT) if action == 'finish' else None}


def response(value, model, session, **overrides):
    init = {'type': 'system', 'subtype': 'init', 'session_id': session,
            'model': model, 'tools': [], 'mcp_servers': [], 'plugins': [], 'skills': []}
    result = {'type': 'result', 'subtype': 'success', 'is_error': False,
              'session_id': session, 'structured_output': value,
              'modelUsage': {model: {}}, 'usage': {'input_tokens': 10, 'output_tokens': 2}}
    result.update(overrides)
    return '\n'.join(map(json.dumps, (init, result))) + '\n'


class FixtureWorker(ClaudeIssueWorker):
    def __init__(self, values=None):
        super().__init__('fixture-claude')
        self.values = list(values or [proposal()])
        self.calls = []
        self.auth = {'authMethod': 'claude.ai', 'apiProvider': 'firstParty'}
        self.persisted = []
        self.usage_gate = True

    def _included_usage(self):
        if not self.usage_gate:
            return super()._included_usage()
        return {'available': True, 'source': 'fixture-only'}

    def _invoke(self, args, cwd, deadline, cancelled, prompt=''):
        self._check(deadline, cancelled)
        self.calls.append((args, cwd, prompt))
        if args == ['--help']:
            return 0, '--print --safe-mode --restricted --json-schema --tools --strict-mcp-config --setting-sources --settings --session-id --resume --disable-slash-commands --output-format --max-turns'
        if args == ['--version']:
            return 0, 'fixture-claude 1'
        if args[0] == 'auth':
            return 0, json.dumps(self.auth)
        assert self.persisted, 'inference before durable callback'
        model = args[args.index('--model') + 1]
        session = args[-1]
        return 0, response(self.values.pop(0), model, session)

    def execute(self, root, **overrides):
        options = dict(worktree=root, model='chosen-model', sandbox='workspace-write',
                       context='Implement this issue', timeout=2, on_thread=self.persisted.append)
        options.update(overrides)
        self.session_root = root.parent / 'sessions'
        return self.run(**options)


class ClaudeIssueWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'worktree'
        self.root.mkdir()
        (self.root / 'code.py').write_text('old')

    def tearDown(self):
        self.temp.cleanup()

    def assert_category(self, category, function):
        with self.assertRaises(IssueWorkerError) as caught:
            function()
        self.assertEqual(caught.exception.category, category, str(caught.exception))

    def test_native_tools_disabled_and_controller_tools_implement_changes(self):
        worker = FixtureWorker([proposal('read', {'path': 'code.py'}),
                                proposal('patch', {'path': 'code.py', 'old': 'old', 'new': 'new'}),
                                proposal()])
        result = worker.execute(self.root)
        self.assertEqual((self.root / 'code.py').read_text(), 'new')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['usage'], {'input_tokens': 30, 'output_tokens': 6})
        inference = [call for call in worker.calls if call[0][0] == '--print']
        self.assertEqual(len(inference), 3)
        self.assertNotIn('--resume', inference[0][0])
        self.assertIn('--session-id', inference[0][0])
        self.assertIn('--resume', inference[1][0])
        self.assertEqual(inference[0][0][-1], inference[2][0][-1])
        self.assertEqual(json.loads(inference[1][2])['tool_result']['text'], 'old')
        for args, cwd, _ in inference:
            self.assertNotEqual(cwd, self.root)
            self.assertEqual(args[args.index('--tools') + 1], '')
            self.assertEqual(args[args.index('--setting-sources') + 1], '')
            self.assertIn('--safe-mode', args)
            self.assertIn('--restricted', args)
            self.assertNotIn('--fallback-model', args)
            self.assertEqual(json.loads(args[args.index('--settings') + 1])['fallbackModel'], [])

    def test_fresh_and_resumed_session_identity_before_inference(self):
        worker = FixtureWorker([proposal(), proposal(), proposal()])
        first = worker.execute(self.root)
        second = worker.execute(self.root)
        third = worker.execute(self.root, thread_id=second['thread_id'])
        self.assertNotEqual(first['thread_id'], second['thread_id'])
        self.assertEqual(second['thread_id'], third['thread_id'])
        self.assertEqual(worker.persisted, [first['thread_id'], second['thread_id'], third['thread_id']])

    def test_worker_restart_reuses_exact_native_cwd_and_saved_identity(self):
        worker = FixtureWorker()
        first = worker.execute(self.root)
        initial_cwd = next(cwd for args, cwd, _ in worker.calls if args[0] == '--print')
        restarted = FixtureWorker()
        recovered = restarted.execute(self.root, thread_id=first['thread_id'])
        resumed_call = next(call for call in restarted.calls if call[0][0] == '--print')
        self.assertEqual(resumed_call[1], initial_cwd)
        self.assertEqual(recovered['thread_id'], first['thread_id'])
        self.assertIn('--resume', resumed_call[0])
        self.assertEqual(initial_cwd.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads((initial_cwd / 'session.json').read_text())['model'], 'chosen-model')

    def test_resume_missing_changed_or_symlinked_identity_refuses_inference(self):
        for mutation in ('missing', 'model', 'symlink'):
            worker = FixtureWorker()
            first = worker.execute(self.root)
            directory = worker.session_root / first['thread_id']
            identity = directory / 'session.json'
            if mutation == 'missing':
                identity.unlink()
            elif mutation == 'model':
                saved = json.loads(identity.read_text()); saved['model'] = 'other'
                identity.write_text(json.dumps(saved))
            else:
                identity.unlink(); identity.symlink_to(self.root / 'code.py')
            restarted = FixtureWorker()
            self.assert_category('unsupported', lambda: restarted.execute(self.root, thread_id=first['thread_id']))
            self.assertFalse(restarted.persisted)
            self.assertFalse(any(args[0] == '--print' for args, _, _ in restarted.calls))

    def test_auth_and_unverified_usage_never_dispatch_inference(self):
        for auth in ({}, {'authMethod': 'api_key', 'apiProvider': 'firstParty'},
                     {'authMethod': 'claude.ai', 'apiProvider': 'bedrock'}):
            worker = FixtureWorker(); worker.auth = auth
            self.assert_category('auth', lambda: worker.execute(self.root))
            self.assertFalse(worker.persisted)
            self.assertFalse(any(args[0] == '--print' for args, _, _ in worker.calls))
        worker = FixtureWorker(); worker.usage_gate = False
        self.assert_category('unsupported', lambda: worker.execute(self.root))
        self.assertFalse(worker.persisted)
        self.assertFalse(any(args[0] == '--print' for args, _, _ in worker.calls))
        self.assertFalse(worker.session_root.exists())

    def test_production_adapter_missing_executable_and_usage_gate_are_honest(self):
        with patch('harness_cli.issues_claude.shutil.which', return_value=None):
            worker = ClaudeIssueWorker()
        self.assert_category('unsupported', lambda: worker.run(self.root, 'chosen-model', 'workspace-write', 'x', 1))
        self.assert_category('unsupported', ClaudeIssueWorker('fixture')._included_usage)

    def test_missing_isolation_capability_refuses_auth_and_inference(self):
        worker = FixtureWorker()
        original = worker._invoke
        def missing(args, *rest, **options):
            if args == ['--help']:
                return 0, '--print --tools --json-schema'
            return original(args, *rest, **options)
        worker._invoke = missing
        self.assert_category('unsupported', lambda: worker.execute(self.root))
        self.assertFalse(worker.persisted)
        self.assertFalse(worker.calls)

    def test_readonly_outside_symlink_command_and_malformed_proposals_fail(self):
        for value in (proposal('patch', {'path': '../outside', 'content': 'private'}),
                      proposal('patch', {'path': '.git/config', 'content': 'private'}),
                      proposal('command', {'argv': ['true']}),
                      {'action': 'read', 'arguments': {'path': 'code.py'}, 'result': RESULT}):
            worker = FixtureWorker([value])
            self.assert_category('failed', lambda: worker.execute(self.root))
        worker = FixtureWorker([proposal('patch', {'path': 'code.py', 'content': 'new'})])
        self.assert_category('approval', lambda: worker.execute(self.root, sandbox='read-only'))
        self.assertEqual((self.root / 'code.py').read_text(), 'old')
        (self.root / 'link').symlink_to(self.root / 'code.py')
        worker = FixtureWorker([proposal('read', {'path': 'link'})])
        self.assert_category('failed', lambda: worker.execute(self.root))

    def test_model_session_tools_and_structured_output_must_match(self):
        session = str(uuid.uuid4())
        base = response(proposal(), 'chosen-model', session)
        for field, value in (('model', 'other'), ('session_id', str(uuid.uuid4())),
                             ('tools', ['Bash']), ('mcp_servers', [{'name': 'external'}]),
                             ('plugins', ['external']), ('skills', ['external'])):
            events = [json.loads(line) for line in base.splitlines()]
            events[0][field] = value
            self.assert_category('unsupported', lambda: ClaudeIssueWorker._response(
                '\n'.join(map(json.dumps, events)), 'chosen-model', session, 0))
        for overrides, category in (({'session_id': 'wrong'}, 'unsupported'),
                ({'modelUsage': {'fallback-model': {}}}, 'unsupported'),
                ({'structured_output': None}, 'failed'),
                ({'is_error': True, 'subtype': 'error', 'result': 'Hit your limit'}, 'quota'),
                ({'is_error': True, 'result': 'Authentication expired'}, 'auth')):
            self.assert_category(category, lambda: ClaudeIssueWorker._response(
                response(proposal(), 'chosen-model', session, **overrides), 'chosen-model', session, 0))

    def test_usage_missing_is_unknown_not_zero_or_estimated_cost(self):
        session = str(uuid.uuid4())
        _, usage = ClaudeIssueWorker._response(response(proposal(), 'chosen-model', session,
            usage=None, total_cost_usd=1.23), 'chosen-model', session, 0)
        self.assertIsNone(usage)

    def test_environment_strips_api_keys_routing_and_shell_injection(self):
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'private', 'ANTHROPIC_BASE_URL': 'https://custom',
                                    'CLAUDE_CONFIG_DIR': '/custom', 'NODE_OPTIONS': '--require /private',
                                    'CLAUDE_CODE_USE_BEDROCK': '1', 'BASH_ENV': '/private'}):
            env = ClaudeIssueWorker._environment()
        for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'CLAUDE_CONFIG_DIR',
                    'NODE_OPTIONS', 'CLAUDE_CODE_USE_BEDROCK', 'BASH_ENV'):
            self.assertNotIn(key, env)
        self.assertEqual(env['HOME'], os.environ['HOME'])

    def test_callback_failure_stops_before_inference_and_pre_cancel_is_honored(self):
        worker = FixtureWorker()
        def fail(_):
            raise OSError('persistence failed')
        with self.assertRaises(OSError):
            worker.execute(self.root, on_thread=fail)
        self.assertFalse(any(args[0] == '--print' for args, _, _ in worker.calls))
        worker = FixtureWorker()
        self.assert_category('cancelled', lambda: worker.execute(self.root, cancelled=lambda: True))
        self.assertFalse(worker.persisted)

    def test_real_subprocess_timeout_cancel_output_bound_and_process_cleanup(self):
        binary = self.root / 'fixture'
        binary.write_text('#!/bin/sh\nexec /bin/sleep 20\n'); binary.chmod(0o755)
        worker = ClaudeIssueWorker(str(binary))
        self.assert_category('timeout', lambda: worker._invoke([], self.root, time.monotonic() + .1, lambda: False))
        self.assertIsNone(worker._process)
        begin = time.monotonic()
        self.assert_category('cancelled', lambda: worker._invoke([], self.root, begin + 3, lambda: time.monotonic() > begin + .1))
        self.assertIsNone(worker._process)
        binary.write_text('#!/bin/sh\nexec /usr/bin/yes bounded\n')
        self.assert_category('failed', lambda: worker._invoke([], self.root, time.monotonic() + 3, lambda: False))
        self.assertIsNone(worker._process)

    def test_timeout_and_invalid_session_are_not_silently_restarted(self):
        worker = FixtureWorker()
        self.assert_category('unsupported', lambda: worker.execute(self.root, timeout=float('nan')))
        self.assert_category('unsupported', lambda: worker.execute(self.root, thread_id='other-client-thread'))
        self.assertFalse(worker.calls)

    def test_cancel_method_interrupts_inflight_process(self):
        binary = self.root / 'fixture'
        binary.write_text('#!/bin/sh\nexec /bin/sleep 20\n'); binary.chmod(0o755)
        worker = ClaudeIssueWorker(str(binary))
        failures = []
        def run():
            try:
                worker._invoke([], self.root, time.monotonic() + 3, lambda: False)
            except IssueWorkerError as error:
                failures.append(error.category)
        active = threading.Thread(target=run)
        active.start()
        until = time.monotonic() + 2
        while worker._process is None and time.monotonic() < until:
            time.sleep(.01)
        self.assertIsNotNone(worker._process)
        worker.cancel()
        active.join(timeout=3)
        self.assertFalse(active.is_alive())
        self.assertEqual(failures, ['cancelled'])
        self.assertIsNone(worker._process)

    def test_repeated_concurrent_cleanup_signals_each_process_group_once(self):
        binary = self.root / 'fixture'
        binary.write_text('#!/bin/sh\nexec /bin/sleep 20\n'); binary.chmod(0o755)
        original_killpg = os.killpg
        for _ in range(20):
            worker = ClaudeIssueWorker(str(binary))
            failures, signals = [], []
            def record_signal(pid, sig):
                signals.append((pid, sig))
                return original_killpg(pid, sig)
            def run():
                try:
                    worker._invoke([], self.root, time.monotonic() + 3, lambda: False)
                except BaseException as error:
                    failures.append(error)
            with patch('harness_cli.issues_claude.os.killpg', side_effect=record_signal):
                active = threading.Thread(target=run)
                active.start()
                until = time.monotonic() + 2
                while worker._process is None and time.monotonic() < until:
                    time.sleep(.002)
                process = worker._process
                self.assertIsNotNone(process)
                worker.cancel()
                active.join(timeout=3)
                self.assertFalse(active.is_alive())
                # Simulate another delayed finally after the leader was reaped.
                worker._terminate(process)
            self.assertEqual(len(signals), 1, signals)
            self.assertEqual(len(failures), 1, failures)
            self.assertIsInstance(failures[0], IssueWorkerError)
            self.assertEqual(failures[0].category, 'cancelled')
            self.assertIsNone(worker._process)
