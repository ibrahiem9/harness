"""Native issue protocol, auth isolation, completion, and lifecycle fixtures."""
from __future__ import annotations

import copy
import io
from types import SimpleNamespace
import json
import os
from pathlib import Path
import queue
import tempfile
import time
import tomllib
import unittest
from unittest.mock import patch

from harness_cli.issues_worker import (
    FEATURES, IssueWorkerError, NativeIssueWorker, _toml, validate_result,
)

RESULT = {'summary': 'Implemented behavior', 'decisions': [], 'unresolved': [],
          'followups': [], 'acceptance': [
              {'criterion': 'Works', 'satisfied': True, 'evidence': 'Behavioral test passed'}]}


def config():
    return {'model_provider': 'openai', 'chatgpt_base_url': 'https://chatgpt.com/backend-api/',
            'features': {**{key: False for key in FEATURES}, 'skip_host_skill_discovery': True, 'code_mode_host': True}, 'mcp_servers': {}, 'plugins': {},
            'shell_environment_policy': {'inherit': 'none', 'set': {}}}


class Protocol:
    def __init__(self, worker, settings):
        self.worker = worker
        self.config = settings
        self.events = queue.Queue()
        self.requests = []
        self.responded = []

    def notify(self, *args):
        pass

    def respond(self, *args, **kwargs):
        self.responded.append((args, kwargs))

    def request(self, method, params, timeout=15):
        self.requests.append((method, copy.deepcopy(params)))
        self.worker.calls.append((method, copy.deepcopy(params)))
        if method == 'config/read':
            return {'config': self.config}
        if method == 'skills/list':
            disabled = {item['path'] for item in self.config.get('skills', {}).get('config', []) if not item['enabled']}
            return {'data': [{'cwd': str(Path.cwd()), 'errors': [], 'skills': [
                {'path': path + '/SKILL.md', 'enabled': path + '/SKILL.md' not in disabled}
                for path in self.worker.skill_paths]}]}
        if method == 'account/read':
            return self.worker.account
        if method == 'account/rateLimits/read':
            return self.worker.quota
        if method == 'environment/status':
            return self.worker.environment_status
        if method == 'environment/info':
            return self.worker.environment_info
        if method == 'command/exec':
            if self.worker.probe_failure and self.worker.probe_failure in params['command'][-1]:
                return {'exitCode': 1, 'stdout': '', 'stderr': 'runtime unavailable'}
            if self.worker.execution_probe is not None:
                return self.worker.execution_probe
            text = str(Path.cwd()) + '\n' if params['command'] == ['/bin/pwd'] else (
                'harness-python-ready\n' if 'python3' in params['command'][-1] else 'true\n')
            return {'exitCode': 0, 'stdout': text, 'stderr': ''}
        if method in {'thread/start', 'thread/resume'}:
            tid = params.get('threadId') or 'new-thread-' + str(self.worker.sequence)
            self.worker.sequence += 1
            started = {'thread': {'id': tid, 'environments': self.worker._environment_selection(Path(params['cwd']))}, 'modelProvider': 'openai', 'model': params['model'],
                       'cwd': params['cwd'], 'approvalPolicy': params['approvalPolicy'],
                       'approvalsReviewer': 'user', 'sandbox': {
                           'type': 'workspaceWrite' if self.config['permissions'][params['permissions']]['extends'] == ':workspace' else 'readOnly',
                           'networkAccess': False, 'writableRoots': []},
                       'activePermissionProfile': {'id': params['permissions']},
                       'runtimeWorkspaceRoots': params['runtimeWorkspaceRoots']}
            started.update(self.worker.thread_override)
            return started
        if method == 'turn/start':
            self.worker.callback_before_inference = bool(self.worker.persisted)
            for event in self.worker.events:
                self.events.put(copy.deepcopy(event))
            return {'turn': {'id': 'turn-1'}}
        raise AssertionError(method)


class FixtureWorker(NativeIssueWorker):
    def __init__(self):
        super().__init__('fixture-codex')
        self.calls = []
        self.opened = []
        self.closed = 0
        self.sequence = 1
        self.persisted = []
        self.skill_paths = []
        self.environment_status = {'status': 'ready'}
        self.environment_info = {'cwd': Path.cwd().as_uri(), 'shell': {'name': 'zsh', 'path': '/bin/zsh'}}
        self.execution_probe = None
        self.probe_failure = None
        self.callback_before_inference = False
        self.initial_config = config()
        self.account = {'account': {'type': 'chatgpt'}, 'requiresOpenaiAuth': True}
        self.quota = {'ordinaryUsageAllowed': True, 'rateLimits': {}}
        self.thread_override = {}
        self.events = self.completed()

    @staticmethod
    def completed(result=RESULT):
        return [{'method': 'item/completed', 'params': {'item': {
                    'type': 'agentMessage', 'phase': 'final_answer', 'text': json.dumps(result)}}},
                {'method': 'turn/completed', 'params': {'turn': {
                    'id': 'turn-1', 'status': 'completed', 'items': []}}}]

    def _capabilities(self):
        self.version = 'codex-cli fixture'

    def _open(self, worktree, overrides):
        settings = copy.deepcopy(self.initial_config)
        # Codex recursively merges tables; empty mcp_servers={} is insufficient.
        for table in ('mcp_servers', 'plugins'):
            for name, value in overrides.get(table, {}).items():
                settings.setdefault(table, {}).setdefault(name, {}).update(value)
        settings['shell_environment_policy']['set'].update(overrides.get('shell_environment_policy.set', {}))
        for key, value in overrides.items():
            if key.startswith('permissions.'):
                settings.setdefault('permissions', {})[key.split('.', 1)[1]] = value
        if 'skills.config' in overrides:
            settings['skills'] = {'config': overrides['skills.config']}
        rpc = Protocol(self, settings)
        self.opened.append((rpc, overrides))
        return rpc

    def _close(self):
        self.closed += 1

    def execute(self, **kwargs):
        options = {'worktree': Path.cwd(), 'model': 'chosen-model', 'sandbox': 'workspace-write',
                   'context': 'Perform this issue', 'timeout': 2, 'on_thread': self.persisted.append}
        options.update(kwargs)
        return self.run(**options)


class NativeIssueWorkerTests(unittest.TestCase):
    def test_usage_is_measured_when_available_and_missing_stays_unknown(self):
        worker = FixtureWorker()
        self.assertIsNone(worker.execute()['usage'])
        counts = {'inputTokens': 10, 'cachedInputTokens': 2, 'outputTokens': 3,
                  'reasoningOutputTokens': 1, 'totalTokens': 13}
        worker.events = [{'method': 'thread/tokenUsage/updated', 'params': {
            'tokenUsage': {'last': counts}}}] + worker.completed()
        measured = worker.execute()['usage']
        self.assertEqual(measured, {'source': 'provider', 'scope': 'last_turn', **counts})
        worker.events[0]['params']['tokenUsage']['last']['inputTokens'] = True
        self.assertIsNone(worker.execute()['usage'])

    def assert_category(self, worker, category, **kwargs):
        with self.assertRaises(IssueWorkerError) as error:
            worker.execute(**kwargs)
        self.assertEqual(error.exception.category, category)
        return error.exception

    def test_fresh_threads_and_same_attempt_continuation_persist_before_inference(self):
        worker = FixtureWorker()
        first = worker.execute()
        second = worker.execute()
        repair = worker.execute(thread_id=second['thread_id'])
        self.assertNotEqual(first['thread_id'], second['thread_id'])
        self.assertEqual(repair['thread_id'], second['thread_id'])
        self.assertEqual([x[0] for x in worker.calls].count('thread/start'), 2)
        self.assertEqual([x[0] for x in worker.calls].count('thread/resume'), 1)
        self.assertTrue(worker.callback_before_inference)
        starts = [params for method, params in worker.calls if method == 'thread/start']
        self.assertTrue(all(p['allowProviderModelFallback'] is False for p in starts))
        self.assertTrue(all(p['ephemeral'] is False for p in starts))
        self.assertEqual(first['status'], 'completed')
        self.assertEqual(first['acceptance'], RESULT['acceptance'])
        self.assertGreaterEqual(worker.closed, 6)

    def test_identity_checkpoint_failure_prevents_inference(self):
        worker = FixtureWorker()
        def fail(_):
            raise OSError('disk full')
        self.assert_category(worker, 'failed', on_thread=fail)
        self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_normal_credential_store_requires_chatgpt_without_reading_auth_files(self):
        for category in ('file', 'keyring', 'auto'):
            worker = FixtureWorker()
            worker.initial_config['cli_auth_credentials_store'] = category
            with patch.object(Path, 'read_text', side_effect=AssertionError('Do not read auth.json')):
                self.assertEqual(worker.execute()['metadata']['auth'], 'chatgpt')
        for account in ({'account': None, 'requiresOpenaiAuth': True},
                        {'account': {'type': 'apiKey'}, 'requiresOpenaiAuth': True},
                        {'account': {'type': 'chatgpt'}, 'requiresOpenaiAuth': False}):
            worker = FixtureWorker(); worker.account = account
            self.assert_category(worker, 'auth')
            self.assertNotIn('thread/start', [method for method, _ in worker.calls])

    def test_custom_provider_endpoint_and_catalog_fail_before_thread_or_inference(self):
        for override, category in [
            ({'model_provider': 'paid-router'}, 'auth'),
            ({'chatgpt_base_url': 'https://custom.example'}, 'auth'),
            ({'model_providers': {'openai': {'base_url': 'https://custom.example'}}}, 'auth'),
            ({'model_providers': {'openai': {'env_key': 'API_KEY'}}}, 'auth'),
            ({'model_catalog_json': '/tmp/custom.json'}, 'unsupported'),
        ]:
            worker = FixtureWorker(); worker.initial_config.update(override)
            self.assert_category(worker, category)
            self.assertNotIn('thread/start', [method for method, _ in worker.calls])

    def test_named_integrations_are_disabled_despite_recursive_config_merging(self):
        worker = FixtureWorker()
        worker.initial_config['shell_environment_policy']['set'] = {'OPENAI_API_KEY': 'secret'}
        worker.initial_config.update({'mcp_servers': {'paid.api': {'enabled': True, 'command': 'paid'}},
                                      'plugins': {'custom@provider': {'enabled': True}}})
        worker.execute()
        overrides = worker.opened[1][1]
        self.assertEqual(overrides['mcp_servers'], {'paid.api': {'enabled': False}})
        self.assertEqual(overrides['shell_environment_policy.set'], {'OPENAI_API_KEY': '', **worker._runtime_environment()})
        self.assertEqual(overrides['plugins'], {'custom@provider': {'enabled': False}})
        encoded = 'mcp_servers = ' + _toml(overrides['mcp_servers'])
        self.assertEqual(tomllib.loads(encoded)['mcp_servers'], overrides['mcp_servers'])
        self.assertFalse(worker.opened[1][0].config['mcp_servers']['paid.api']['enabled'])
        self.assertTrue(all(overrides['features.' + key] is False for key in FEATURES))
        self.assertEqual(overrides['shell_environment_policy.inherit'], 'none')
        profile = overrides['permissions.' + worker.profile]
        self.assertFalse(profile['network']['enabled'])
        self.assertEqual(profile['filesystem'][':root'], 'deny')
        self.assertEqual(profile['filesystem'][str(Path.cwd())]['.'], 'write')
        self.assertEqual(profile['filesystem'][':workspace_roots']['.'], 'read')
        self.assertEqual(profile['filesystem'][':workspace_roots']['**/auth.json'], 'deny')

    def test_effective_child_must_keep_all_requested_permission_and_model_fields(self):
        overrides = [
            {'modelProvider': 'paid'}, {'model': 'fallback'}, {'cwd': '/elsewhere'},
            {'runtimeWorkspaceRoots': ['/outside']},
            {'approvalPolicy': 'never'}, {'approvalsReviewer': 'auto_review'},
            {'sandbox': {'type': 'dangerFullAccess'}},
            {'sandbox': {'type': 'workspaceWrite', 'networkAccess': True}},
            {'sandbox': {'type': 'workspaceWrite', 'networkAccess': False,
                         'writableRoots': ['/outside']}},
            {'thread': {'id': 'different'}},
        ]
        for override in overrides:
            worker = FixtureWorker(); worker.thread_override = override
            self.assert_category(worker, 'unsupported', thread_id='original')
            self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_granular_named_profile_keeps_write_permission_despite_legacy_readonly_projection(self):
        worker = FixtureWorker()
        worker.thread_override = {'sandbox': {'type': 'readOnly', 'networkAccess': False}}
        self.assertEqual(worker.execute()['status'], 'completed')
        for method, params in worker.calls:
            if method in {'thread/start', 'thread/resume', 'turn/start'}:
                self.assertEqual(params['permissions'], worker.profile)
                self.assertNotIn('sandbox', params)
                self.assertNotIn('sandboxPolicy', params)

    def test_native_execution_host_is_enabled_without_external_integrations(self):
        worker = FixtureWorker()
        self.assertEqual(worker.execute()['status'], 'completed')
        overrides = worker.opened[-1][1]
        self.assertTrue(overrides['features.code_mode_host'])
        self.assertTrue(all(overrides['features.' + key] is False for key in FEATURES))
        starts = [params for method, params in worker.calls if method == 'thread/start']
        self.assertIn('Global skill catalogs', starts[0]['developerInstructions'])

    def test_ambient_skills_are_disabled_by_exact_reported_skill_file_path(self):
        worker = FixtureWorker()
        worker.skill_paths = ['/unrelated/host/planning', str(Path.cwd() / '.agents/skills/project')]
        worker.execute()
        overrides = worker.opened[-1][1]
        self.assertEqual(overrides['skills.config'], [
            {'path': '/unrelated/host/planning/SKILL.md', 'enabled': False}])
        parsed = tomllib.loads('skills.config = ' + _toml(overrides['skills.config']))
        self.assertEqual(parsed['skills']['config'], overrides['skills.config'])

    def test_cancellation_requests_native_turn_interruption_before_process_group_cleanup(self):
        worker = NativeIssueWorker('fixture')
        calls = []
        class RPC:
            def request(self, method, params, timeout):
                calls.append((method, params, timeout))
        worker._active_rpc = RPC()
        worker._active_thread = 'thread'
        worker._active_turn = 'turn'
        worker._process = SimpleNamespace(pid=12345, stdin=io.StringIO(), stdout=io.StringIO(),
                                         wait=lambda timeout: calls.append(('wait', timeout)))
        with patch('harness_cli.issues_worker.os.killpg', side_effect=lambda *args: calls.append(('killpg', args))):
            worker.cancel()
        self.assertEqual(calls[0], ('turn/interrupt', {'threadId': 'thread', 'turnId': 'turn'}, 1))
        self.assertEqual(calls[1][0], 'killpg')
        self.assertIsNone(worker._process)

    def test_preflight_runs_readonly_local_command_under_exact_profile_before_inference(self):
        worker = FixtureWorker()
        result = worker.execute()
        methods = [method for method, _ in worker.calls]
        self.assertLess(methods.index('command/exec'), methods.index('turn/start'))
        commands = [params for method, params in worker.calls if method == 'command/exec']
        self.assertEqual(len(commands), 3)
        self.assertEqual(commands[0]['command'], ['/bin/pwd'])
        self.assertIn('git rev-parse', commands[1]['command'][-1])
        self.assertIn('python3', commands[2]['command'][-1])
        for command in commands:
            self.assertEqual(command['permissionProfile'], worker.profile)
            self.assertEqual(command['timeoutMs'], 5000)
            self.assertEqual(command['outputBytesCap'], 2048)
            self.assertEqual(command['env']['GIT_CONFIG_GLOBAL'], '/dev/null')
            self.assertEqual(command['env']['GIT_CONFIG_NOSYSTEM'], '1')
        self.assertEqual(result['metadata']['execution_environment'], 'local')
        for method, params in worker.calls:
            if method in {'thread/start', 'turn/start'}:
                self.assertEqual(params['environments'], worker._environment_selection(Path.cwd()))
        self.assertNotIn('environment/add', methods)

    def test_git_and_python_probe_failures_prevent_inference_independently(self):
        for command in ('git rev-parse', 'python3'):
            worker = FixtureWorker(); worker.probe_failure = command
            self.assert_category(worker, 'unsupported')
            self.assertNotIn('thread/start', [method for method, _ in worker.calls])
            self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_runtime_environment_avoids_personal_git_config_and_apple_shims(self):
        environment = NativeIssueWorker._runtime_environment()
        self.assertEqual(environment['GIT_CONFIG_GLOBAL'], '/dev/null')
        self.assertEqual(environment['GIT_CONFIG_SYSTEM'], '/dev/null')
        self.assertEqual(environment['GIT_CONFIG_NOSYSTEM'], '1')
        self.assertEqual(environment['PYTHONNOUSERSITE'], '1')
        self.assertEqual(environment['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertNotIn('TMPDIR', environment)
        if environment.get('DEVELOPER_DIR'):
            self.assertEqual(environment['PATH'].split(':')[0],
                str(Path(environment['DEVELOPER_DIR']) / 'usr/bin'))
            profile = NativeIssueWorker._profile(Path.cwd(), 'read-only')
            self.assertEqual(profile['filesystem'][environment['DEVELOPER_DIR']], 'read')
            self.assertEqual(profile['filesystem'][':tmpdir'], 'deny')
            self.assertEqual(profile['filesystem'][':slash_tmp'], 'deny')

    def test_unavailable_remote_or_broken_local_executor_prevents_any_inference(self):
        for field, value in [
            ('environment_status', {'status': 'disconnected'}),
            ('environment_info', {'cwd': 'https://remote.example/project'}),
            ('environment_info', {'cwd': 'file:///outside'}),
            ('execution_probe', {'exitCode': 1, 'stdout': '', 'stderr': 'unavailable'}),
            ('execution_probe', {'exitCode': 0, 'stdout': '', 'stderr': ''}),
        ]:
            worker = FixtureWorker(); setattr(worker, field, value)
            self.assert_category(worker, 'unsupported')
            self.assertNotIn('thread/start', [method for method, _ in worker.calls])
            self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_thread_cannot_change_to_remote_or_disabled_execution_environment(self):
        for environments in ([], [{'environmentId': 'remote', 'cwd': str(Path.cwd()),
                                   'runtimeWorkspaceRoots': [str(Path.cwd())]}]):
            worker = FixtureWorker()
            worker.thread_override = {'thread': {'id': 'thread', 'environments': environments}}
            self.assert_category(worker, 'unsupported')
            self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_readonly_planning_has_no_write_profile_and_wrong_active_profile_is_refused(self):
        worker = FixtureWorker()
        self.assertEqual(worker.execute(sandbox='read-only')['status'], 'completed')
        profile = worker.opened[-1][1]['permissions.' + worker.profile]
        self.assertEqual(profile['extends'], ':read-only')
        self.assertEqual(profile['filesystem'][':workspace_roots']['.'], 'read')
        worker = FixtureWorker()
        worker.thread_override = {'activePermissionProfile': {'id': ':danger-full-access'}}
        self.assert_category(worker, 'unsupported')
        self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_streamed_quota_event_pauses_before_any_claimed_completion(self):
        for params in ({'rateLimits': {'primary': {'usedPercent': 100}}},
                       {'ordinaryUsageAllowed': False}, {'ordinaryUsageAllowed': None}):
            worker = FixtureWorker()
            worker.events = [{'method': 'account/rateLimits/updated', 'params': params}] + worker.completed()
            self.assert_category(worker, 'quota')

    def test_paid_provider_environment_is_not_inherited(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'secret', 'DEEPSEEK_API_KEY': 'secret',
                                     'OPENAI_BASE_URL': 'https://paid', 'HTTP_PROXY': 'https://paid',
                                     'CODEX_HOME': '/normal/keyring-identity'}):
            env = NativeIssueWorker._environment()
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('DEEPSEEK_API_KEY', env)
        self.assertNotIn('OPENAI_BASE_URL', env)
        self.assertNotIn('HTTP_PROXY', env)
        self.assertEqual(env['CODEX_HOME'], '/normal/keyring-identity')

    def test_quota_exhaustion_stops_without_retry_credit_or_inference(self):
        for quota in ({'ordinaryUsageAllowed': False, 'rateLimits': {}},
                      {'rateLimits': {'primary': {'usedPercent': 100, 'resetsAt': 123}}},
                      {'rateLimits': {'rateLimitReachedType': 'usageLimit'}}):
            worker = FixtureWorker(); worker.quota = quota
            self.assert_category(worker, 'quota')
            self.assertNotIn('thread/start', [method for method, _ in worker.calls])
            self.assertFalse(any('consume' in method or 'Credits' in method for method, _ in worker.calls))
            self.assertEqual([m for m, _ in worker.calls].count('account/rateLimits/read'), 1)

    def test_unknown_allowance_and_failed_quota_read_refuse_inference(self):
        for quota in ({}, {'ordinaryUsageAllowed': None}):
            worker = FixtureWorker(); worker.quota = quota
            self.assert_category(worker, 'quota')
            self.assertNotIn('turn/start', [method for method, _ in worker.calls])
        worker = FixtureWorker()
        original = Protocol.request
        def unavailable(protocol, method, params, timeout=15):
            if method == 'account/rateLimits/read':
                raise RuntimeError('Rate-limit protocol unavailable')
            return original(protocol, method, params, timeout)
        with patch.object(Protocol, 'request', unavailable):
            self.assert_category(worker, 'unsupported')
        self.assertNotIn('turn/start', [method for method, _ in worker.calls])

    def test_unknown_quota_reset_is_recorded_without_inference_of_reset(self):
        worker = FixtureWorker()
        self.assertIsNone(worker.execute()['quota']['reset_at'])

    def test_approval_pause_does_not_grant_native_or_background_permissions(self):
        worker = FixtureWorker()
        worker.events = [{'id': 3, 'method': 'item/commandExecution/requestApproval', 'params': {}}]
        self.assert_category(worker, 'approval')
        response = worker.opened[-1][0].responded[0]
        self.assertIn('error', response[1])
        self.assertNotIn('result', response[1])

    def test_failed_interrupted_turn_and_auth_or_quota_event_are_not_success(self):
        for status in ('failed', 'interrupted', 'inProgress'):
            worker = FixtureWorker()
            worker.events = [{'method': 'turn/completed', 'params': {
                'turn': {'id': 'turn-1', 'status': status, 'items': []}}}]
            self.assert_category(worker, 'failed')
        for info, category in [('usageLimitExceeded', 'quota'), ('unauthorized', 'auth')]:
            worker = FixtureWorker(); worker.events = [{'method': 'error', 'params': {'error': {'codexErrorInfo': info}}}]
            self.assert_category(worker, category)

    def test_agent_done_process_exit_and_malformed_final_do_not_verify_success(self):
        worker = FixtureWorker(); worker.events = [EOFError('process exited')]
        self.assert_category(worker, 'failed')
        worker = FixtureWorker(); worker.events = [{'method': 'turn/completed', 'params': {
            'turn': {'id': 'turn-1', 'status': 'completed', 'items': [
                {'type': 'agentMessage', 'text': 'done'}]}}}]
        self.assert_category(worker, 'failed')

    def test_lifecycle_omits_tool_outputs_and_is_bounded(self):
        worker = FixtureWorker()
        worker.events = [{'method': 'item/completed', 'params': {'item': {
            'type': 'commandExecution', 'aggregatedOutput': 'private credential and command output'}}} for _ in range(250)] + worker.completed()
        result = worker.execute()
        self.assertEqual(len(result['lifecycle']), 200)
        self.assertNotIn('private credential', json.dumps(result['lifecycle']))

    def test_lifecycle_callback_streams_only_bounded_sanitized_facts(self):
        worker = FixtureWorker()
        recorded = []
        worker.on_event = recorded.append
        worker.events = [{'method': 'item/completed', 'params': {'item': {
            'type': 'commandExecution', 'aggregatedOutput': 'private output'}}} for _ in range(250)] + worker.completed()
        result = worker.execute()
        self.assertEqual(recorded, result['lifecycle'])
        self.assertEqual(len(recorded), 200)
        self.assertNotIn('private output', json.dumps(recorded))
        recorded[0]['changed_by_consumer'] = True
        self.assertNotIn('changed_by_consumer', result['lifecycle'][0])

    def test_lifecycle_checkpoint_failure_prevents_successful_completion(self):
        worker = FixtureWorker()
        recorded = []
        def checkpoint(event):
            recorded.append(event)
            if event['event'] == 'item/completed':
                raise OSError('private state storage unavailable')
        worker.on_event = checkpoint
        self.assert_category(worker, 'failed')
        self.assertEqual([event['event'] for event in recorded], ['thread/started', 'item/completed'])
        self.assertGreater(worker.closed, 1)

    def test_cancellation_and_timeout_always_cleanup(self):
        worker = FixtureWorker()
        self.assert_category(worker, 'cancelled', cancelled=lambda: True)
        self.assertGreater(worker.closed, 0)
        worker = FixtureWorker(); worker.events = []
        started = time.monotonic()
        self.assert_category(worker, 'timeout', timeout=.15)
        self.assertLess(time.monotonic() - started, 2)
        self.assertGreater(worker.closed, 1)

    def test_credential_like_or_invalid_result_is_withheld(self):
        for result in ({}, dict(RESULT, summary='Bearer supersecrettoken'),
                       dict(RESULT, acceptance=[{'criterion': 'Works', 'satisfied': 'yes', 'evidence': 'test'}])):
            with self.assertRaises(IssueWorkerError):
                validate_result(result)

    def test_missing_binary_and_unsupported_protocol_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 'codex'
            binary.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo codex-cli 0.0.0; exit 0; fi\nexit 0\n')
            binary.chmod(0o700)
            with self.assertRaises(IssueWorkerError) as error:
                NativeIssueWorker(str(binary))._capabilities()
            self.assertEqual(error.exception.category, 'unsupported')


if __name__ == '__main__':
    unittest.main()
