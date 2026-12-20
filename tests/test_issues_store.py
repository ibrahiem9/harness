import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from harness_cli.issues_store import IssueStore, digest, repository, validate


def setup_project(root):
    root.mkdir(exist_ok=True)
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    subprocess.run(['git', '-C', str(root), 'config', 'user.email', 'test@example.test'], check=True)
    subprocess.run(['git', '-C', str(root), 'config', 'user.name', 'Test'], check=True)
    (root / 'brief.md').write_text('Build greeting. Keep it simple.')
    graph = {'schema': 1, 'brief': 'brief.md', 'issues': [
        {'id': 'one', 'title': 'Greeting', 'rationale': 'brief', 'dependencies': [],
         'scope': ['hello.py', 'test_hello.py'], 'context': [], 'acceptance': ['Returns hello'],
         'verification': [['python3', '-m', 'unittest', 'test_hello']]}]}
    (root / 'issues.json').write_text(json.dumps(graph))
    subprocess.run(['git', '-C', str(root), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(root), 'commit', '-qm', 'initial'], check=True)
    return graph


def authorization(**extra):
    return {'subscription_only': True, 'github_publish': False, 'sandbox': 'workspace-write',
            'model': 'fixture-model', 'max_attempts': 2, 'max_issues': 10, 'worker_timeout': 30,
            'verification_timeout': 10, 'run_timeout': 120, 'followups': False,
            'final_review': True, **extra}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / 'project'
        self.graph = setup_project(self.repo)
        self.store = IssueStore(self.root / 'state')

    def tearDown(self):
        self.temp.cleanup()

    def test_roundtrip_identity_and_existing_state_separation(self):
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization())
        self.assertEqual(IssueStore(self.root / 'state').get(run['id']), run)
        self.assertEqual(run['graph_revision'], digest(self.graph))
        worktree = self.root / 'linked'
        subprocess.run(['git', '-C', str(self.repo), 'worktree', 'add', '--detach', str(worktree)], check=True, capture_output=True)
        self.assertEqual(repository(worktree)['id'], repository(self.repo)['id'])
        self.assertNotEqual(repository(self.root / 'project')['id'], digest(str(self.root)))
        self.assertEqual(self.store.get(run['id']), run)
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)

    def test_graph_failures(self):
        for mutate, message in [
            (lambda g: g.update(schema=2), 'schema'),
            (lambda g: g['issues'].append(copy.deepcopy(g['issues'][0])), 'duplicate'),
            (lambda g: g['issues'][0].update(dependencies=['absent']), 'missing'),
            (lambda g: g['issues'][0].update(dependencies=['one']), 'cycle'),
            (lambda g: g.update(brief='../outside.md'), 'traversal'),
            (lambda g: g['issues'][0].update(verification=[]), 'verification')]:
            graph = copy.deepcopy(self.graph)
            mutate(graph)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validate(graph, self.repo)

    def test_authorization_and_locks(self):
        run = self.store.create(self.repo, self.repo / 'issues.json', authorization())
        with self.assertRaisesRegex(ValueError, 'immutable'):
            self.store.edit(run['id'], lambda r: r['authorization'].update(sandbox='danger-full-access'))
        with self.store.lock(run['project']['id']):
            with self.assertRaisesRegex(ValueError, 'another controller'):
                with self.store.lock(run['project']['id']):
                    pass
        with self.assertRaisesRegex(ValueError, 'invalid state'):
            self.store.edit(run['id'], lambda r: r.update(status='magic'))
