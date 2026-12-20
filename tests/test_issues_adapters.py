"""Shared controller acceptance with distinct scripted adapter transports.

No model is contacted. Codex traverses native RPC completion/session parsing;
Claude traverses native stream parsing and Harness repository proposals. These
fixtures establish shared control behavior, not live provider compatibility.
"""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from harness_cli.issues import Controller
from harness_cli.issues_claude import ClaudeIssueWorker
from harness_cli.issues_contract import IssueWorkerError
from harness_cli.issues_store import IssueStore
from test_issues_store import authorization, setup_project
from test_issues_worker import FixtureWorker as CodexFixture, Protocol as CodexProtocol


class Scenario:
    def __init__(self, mode='pass'):
        self.mode = mode
        self.calls = []
        self.on_inference = None

    def implementation(self, context):
        data = json.loads(context)
        issue = data['issue']
        key = issue['id']
        self.calls.append((key, data))
        wrong = self.mode == 'false_success' or self.mode == 'repair' and len(self.calls) == 1
        if key == 'one':
            files = {'hello.py': "def greeting(): return '" + ('wrong' if wrong else 'hello') + "'\n",
                     'test_hello.py': "import unittest\nfrom hello import greeting\nclass Test(unittest.TestCase):\n def test_greeting(self): self.assertEqual(greeting(), 'hello')\n"}
        else:
            assert 'one' in data['prerequisites']
            files = {'extra.py': 'from hello import greeting\ndef loud(): return greeting().upper()\n',
                     'test_extra.py': "import unittest\nfrom extra import loud\nclass Test(unittest.TestCase):\n def test_loud(self): self.assertEqual(loud(), 'HELLO')\n"}
        result = {'summary': 'Implemented ' + key, 'decisions': [], 'unresolved': [], 'followups': [],
                  'acceptance': [{'criterion': criterion, 'satisfied': True, 'evidence': 'Implementation ready for controller checks'}
                                 for criterion in issue['acceptance']]}
        return files, result

    def started(self):
        if self.on_inference:
            callback, self.on_inference = self.on_inference, None
            callback()


class NativeTransport(CodexProtocol):
    def request(self, method, params, timeout=15):
        if method == 'turn/start':
            context = params['input'][0]['text'].split('\nReturn the required JSON issue result.')[0]
            files, result = self.worker.scenario.implementation(context)
            self.worker.sessions.append(params['threadId'])
            for path, content in files.items():
                (self.worker.worktree / path).write_text(content)
            self.worker.scenario.started()
            if self.worker.scenario.mode == 'interrupt':
                self.events.put({'method': 'error', 'params': {'error': {'message': 'fixture interruption'}}})
            else:
                for event in self.worker.completed(result):
                    self.events.put(event)
            return {'turn': {'id': 'turn-1'}}
        return super().request(method, params, timeout)


class NativeAcceptanceWorker(CodexFixture):
    def __init__(self, scenario, session_root):
        super().__init__()
        self.scenario = scenario
        self.sessions = []

    def _prepare(self, worktree, model, sandbox):
        self.worktree = worktree
        if self.scenario.mode == 'auth':
            self.account = {'account': None, 'requiresOpenaiAuth': True}
        settings = copy.deepcopy(self.initial_config)
        settings['permissions'] = {self.profile: self._profile(worktree, sandbox)}
        rpc = NativeTransport(self, settings)
        self._account(rpc)
        if self.scenario.mode == 'quota':
            self.quota = {'ordinaryUsageAllowed': False, 'rateLimits': {}}
        return rpc, {'adapter': 'codex', 'fixture_transport': True}


class ClaudeAcceptanceWorker(ClaudeIssueWorker):
    def __init__(self, scenario, session_root):
        super().__init__('fixture-claude', session_root=session_root)
        self.scenario = scenario
        self.proposals = []
        self.sessions = []

    def _preflight(self, cwd, deadline, cancelled):
        if self.scenario.mode in {'auth', 'quota'}:
            raise IssueWorkerError(self.scenario.mode, 'Fixture unavailable account')
        self.version = 'claude fixture transport'
        return {'available': True, 'fixture_transport': True}

    def _invoke(self, args, cwd, deadline, cancelled, prompt=''):
        model = args[args.index('--model') + 1]
        session = args[-1]
        if not self.proposals:
            files, result = self.scenario.implementation(prompt)
            self.sessions.append(session)
            self.proposals = [{'action': 'patch', 'arguments': {'path': path, 'content': content}, 'result': None}
                              for path, content in files.items()]
            self.proposals.append({'action': 'finish', 'arguments': {}, 'result': result})
        self.scenario.started()
        if self.scenario.mode == 'interrupt' and len(self.proposals) == 1:
            self.proposals = []
            raise IssueWorkerError('failed', 'Fixture transport interrupted after patch')
        proposal = self.proposals.pop(0)
        events = [{'type': 'system', 'subtype': 'init', 'session_id': session, 'model': model,
                   'tools': [], 'mcp_servers': [], 'plugins': [], 'skills': []},
                  {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': session,
                   'structured_output': proposal, 'usage': {'input_tokens': 10, 'output_tokens': 5},
                   'modelUsage': {model: {}}}]
        return 0, '\n'.join(json.dumps(event) for event in events)


class AcceptanceMixin:
    worker_type = None
    adapter = None

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'project'
        graph = setup_project(self.repo)
        graph['issues'].append({**graph['issues'][0], 'id': 'two', 'title': 'Loud greeting',
                                'dependencies': ['one'], 'scope': ['extra.py', 'test_extra.py'],
                                'verification': [['python3', '-m', 'unittest', 'test_extra']]})
        (self.repo / 'issues.json').write_text(json.dumps(graph))
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-qm', 'acceptance graph'], check=True)
        self.store = IssueStore(self.root / 'state')

    def run_scenario(self, mode='pass'):
        self.scenario = Scenario(mode)
        self.worker = self.worker_type(self.scenario, self.root / 'sessions')
        self.controller = Controller(self.store, self.worker)
        self.run = self.store.create(self.repo, self.repo / 'issues.json', authorization(worker=self.adapter))
        return self.controller.execute(self.run['id'])

    def test_implementation_chain_uses_controller_checks(self):
        result = self.run_scenario()
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))
        self.assertEqual([key for key, _ in self.scenario.calls], ['one', 'two'])
        self.assertNotEqual(*self.worker.sessions)
        for issue in result['issues'].values():
            self.assertEqual(issue['status'], 'done')
            self.assertEqual(issue['result']['verification'][0]['exit_code'], 0)
        self.assertFalse((self.repo / 'hello.py').exists())

    def test_failed_check_repairs_same_session(self):
        result = self.run_scenario('repair')
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))
        attempts = result['issues']['one']['attempts']
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0]['verification'][0]['exit_code'], 0)
        self.assertEqual(attempts[1]['verification'][0]['exit_code'], 0)
        self.assertEqual(self.worker.sessions[0], self.worker.sessions[1])
        self.assertTrue(self.scenario.calls[1][1]['previous_failure']['verification'])

    def test_false_completion_blocks_dependency(self):
        result = self.run_scenario('false_success')
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['issues']['one']['status'], 'failed')
        self.assertEqual(result['issues']['two']['status'], 'blocked')
        self.assertEqual([key for key, _ in self.scenario.calls], ['one', 'one'])

    def test_interruption_requires_reconciliation_before_restart(self):
        result = self.run_scenario('interrupt')
        self.assertEqual(result['status'], 'paused')
        before = len(self.scenario.calls)
        result = Controller(self.store, self.worker).execute(self.run['id'], resume=True)
        self.assertIn('reconciliation', result['reason'])
        self.assertEqual(len(self.scenario.calls), before)
        self.scenario.mode = 'pass'
        self.controller.reconcile(self.run['id'], 'one', 'retry', 'Inspected partial implementation; retry authorized')
        result = self.controller.execute(self.run['id'], resume=True)
        self.assertEqual(result['status'], 'awaiting_final_review', result.get('reason'))

    def test_unavailable_auth_and_quota_do_not_start_or_unblock(self):
        for mode in ('auth', 'quota'):
            with self.subTest(mode=mode):
                result = self.run_scenario(mode)
                self.assertEqual(result['status'], 'paused')
                self.assertEqual(self.scenario.calls, [])
                self.assertEqual(result['issues']['one']['status'], 'ready')
                self.assertNotEqual(result['issues']['two']['status'], 'done')
                self.assertIsNone(result['issues']['one']['attempts'][-1]['thread_id'])

    def test_inflight_cancel_prevents_publication(self):
        self.scenario = Scenario()
        self.worker = self.worker_type(self.scenario, self.root / 'sessions')
        self.controller = Controller(self.store, self.worker)
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization(worker=self.adapter))
        self.scenario.on_inference = lambda: self.controller.control(run['id'], 'cancel')
        result = self.controller.execute(run['id'])
        self.assertEqual(result['status'], 'cancelled')
        self.assertFalse(any(issue['status'] == 'done' for issue in result['issues'].values()))
        self.assertEqual(len(self.scenario.calls), 1)
        self.assertEqual(self.controller.execute(run['id'], resume=True)['status'], 'cancelled')


class CodexAdapterAcceptance(AcceptanceMixin, unittest.TestCase):
    worker_type = NativeAcceptanceWorker
    adapter = 'codex'


class ClaudeAdapterAcceptance(AcceptanceMixin, unittest.TestCase):
    worker_type = ClaudeAcceptanceWorker
    adapter = 'claude'
