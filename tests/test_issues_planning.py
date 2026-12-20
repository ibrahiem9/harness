import copy
import json
from pathlib import Path
import tempfile
import unittest

from harness_cli.issues_planning import plan, process_followups
from harness_cli.issues_store import IssueStore
from test_issues_store import authorization, setup_project


class PlanWorker:
    def __init__(self, graph, action=None):
        self.graph = graph
        self.action = action
        self.calls = []

    def run(self, worktree, model, sandbox, context, timeout, on_thread, cancelled):
        self.calls.append(json.loads(context))
        assert sandbox == 'read-only'
        on_thread('planning-thread')
        if self.action:
            self.action(worktree)
        return {'thread_id': 'planning-thread', 'status': 'completed', 'summary': json.dumps(self.graph), 'decisions': [],
                'unresolved': [], 'followups': [], 'acceptance': []}


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / 'repo'
        self.graph = setup_project(self.repo)
        self.store = IssueStore(self.root / 'state')

    def tearDown(self):
        self.temp.cleanup()

    def do_plan(self, worker, **extra):
        return plan(self.repo, 'brief.md', 'planned.json', authorization(sandbox='read-only', **extra),
                    store=self.store, worker=worker)

    def test_plan_preserves_exact_brief_and_publishes_portable_graph(self):
        text = 'Intent: greeting\nRejected: hosted API\nPreferred: pure function\nConstraint: offline\nNon-goal: service\n'
        (self.repo / 'brief.md').write_text(text)
        (self.repo / 'unrelated.txt').write_text('preserve')
        worker = PlanWorker(self.graph)
        result = self.do_plan(worker)
        self.assertEqual(json.loads((self.repo / 'planned.json').read_text()), self.graph)
        self.assertEqual(worker.calls[0]['brief']['content'], text)
        self.assertEqual((self.repo / 'unrelated.txt').read_text(), 'preserve')
        self.assertFalse(Path(result['worktree']).exists())
        state = json.loads(Path(result['evidence']).read_text())
        self.assertEqual(state['thread_id'], 'planning-thread')
        self.assertEqual(state['status'], 'published')
        self.assertEqual(state['authorization']['sandbox'], 'read-only')
        with self.assertRaisesRegex(ValueError, 'not be replaced'):
            self.do_plan(worker)
        self.assertEqual(len(worker.calls), 1)

    def test_revised_brief_withholds_graph(self):
        worker = PlanWorker(self.graph, lambda w: (self.repo / 'brief.md').write_text('new intent'))
        with self.assertRaisesRegex(ValueError, 'brief revision changed'):
            self.do_plan(worker)
        self.assertFalse((self.repo / 'planned.json').exists())

    def test_malformed_and_changed_brief_reference(self):
        for mutate in (lambda g: g.update(schema=99),
                       lambda g: g['issues'][0].update(dependencies=['absent']),
                       lambda g: g.update(brief='other.md')):
            graph = copy.deepcopy(self.graph)
            mutate(graph)
            (self.repo / 'other.md').write_text('not the authorized brief')
            with self.assertRaises(ValueError):
                self.do_plan(PlanWorker(graph))
            self.assertFalse((self.repo / 'planned.json').exists())

    def test_output_creation_race_never_overwrites(self):
        def create_output(worktree):
            (self.repo / 'planned.json').write_text('manual result')
        with self.assertRaises(FileExistsError):
            self.do_plan(PlanWorker(self.graph, create_output))
        self.assertEqual((self.repo / 'planned.json').read_text(), 'manual result')

    def test_readonly_violation_withholds_graph_and_retains_inspectable_tree(self):
        def change_code(worktree):
            (worktree / 'unexpected.py').write_text('unexpected = True')
        with self.assertRaisesRegex(ValueError, 'modified its read-only worktree'):
            self.do_plan(PlanWorker(self.graph, change_code))
        self.assertFalse((self.repo / 'planned.json').exists())
        self.assertFalse((self.repo / 'unexpected.py').exists())
        evidence = next((self.store.root / 'plans').glob('*/plan.json'))
        state = json.loads(evidence.read_text())
        self.assertEqual(state['cleanup'], 'planning worktree retained for inspection')
        self.assertTrue((Path(state['worktree']) / 'unexpected.py').exists())

    def test_missing_subscription_authorization_and_oversized_context_never_dispatch(self):
        worker = PlanWorker(self.graph)
        with self.assertRaisesRegex(ValueError, 'subscription-only'):
            self.do_plan(worker, subscription_only=False)
        self.assertEqual(worker.calls, [])
        (self.repo / 'brief.md').write_text('x' * 60001)
        with self.assertRaisesRegex(ValueError, 'context exceeds'):
            self.do_plan(worker)
        self.assertEqual(worker.calls, [])

    def test_credential_brief_never_enters_private_or_portable_evidence(self):
        credential = 'sk-' + 'a' * 32
        (self.repo / 'brief.md').write_text('Do work with ' + credential)
        with self.assertRaisesRegex(ValueError, 'credential-like material withheld'):
            self.do_plan(PlanWorker(self.graph))
        self.assertFalse((self.repo / 'planned.json').exists())
        self.assertFalse((self.store.root / 'plans').exists())

    def test_planning_generation_limit(self):
        graph = copy.deepcopy(self.graph)
        graph['issues'].append({**graph['issues'][0], 'id': 'second'})
        with self.assertRaisesRegex(ValueError, 'issue limit'):
            self.do_plan(PlanWorker(graph), max_issues=1)

    def make_run(self, **auth):
        return self.store.create(self.repo, self.repo / 'issues.json', authorization(**auth))

    def proposal(self, **extra):
        return {**copy.deepcopy(self.graph['issues'][0]), 'id': 'prerequisite', 'title': 'Shared prerequisite',
                'evidence': 'Observed missing reusable greeting parser.', 'parent': 'one',
                'required_for': 'one', **extra}

    def test_followup_prerequisite_within_scope_and_deduplication(self):
        run = self.make_run(followups=True)
        proposal = self.proposal()
        result = process_followups(run, 'one', [proposal])
        self.assertEqual(result['issues']['prerequisite']['status'], 'ready')
        self.assertEqual(result['issues']['one']['status'], 'blocked')
        self.assertEqual(result['graph']['issues'][0]['dependencies'], ['prerequisite'])
        self.assertEqual(result['graph_revision'], run['graph_revision'])
        self.assertEqual(run['graph']['issues'][0]['dependencies'], [])
        again = process_followups(result, 'one', [self.proposal(id='new-cosmetic-id')])
        self.assertEqual(len(again['graph']['issues']), 2)
        self.assertEqual(len(again['followups']), 1)

    def test_scope_expansion_only_blocks_dependent(self):
        run = self.make_run(followups=True)
        result = process_followups(run, 'one', [self.proposal(scope=['outside.py'])])
        self.assertEqual(len(result['graph']['issues']), 1)
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(result['followups'][0]['status'], 'awaiting_authorization')
        self.assertTrue(result['issues']['one']['blocking_decisions'])
        # Repeated rediscovery does not keep appending proposals or blockers.
        again = process_followups(result, 'one', [self.proposal(id='other', scope=['outside.py'])])
        self.assertEqual(len(again['followups']), 1)
        self.assertEqual(len(again['issues']['one']['blocking_decisions']), 1)

    def test_followup_authorization_cycle_and_generation_limit(self):
        run = self.make_run()
        result = process_followups(run, 'one', [self.proposal()])
        self.assertEqual(result['followups'][0]['status'], 'awaiting_authorization')
        self.assertNotIn('prerequisite', result['issues'])
        run = self.make_run(followups=True)
        with self.assertRaisesRegex(ValueError, 'cycle'):
            process_followups(run, 'one', [self.proposal(dependencies=['one'])])
        self.assertEqual(len(run['graph']['issues']), 1)
        run = self.make_run(followups=True, max_issues=1)
        with self.assertRaisesRegex(ValueError, 'limit'):
            process_followups(run, 'one', [self.proposal()])

    def test_bad_provenance_or_no_evidence_is_rejected(self):
        run = self.make_run(followups=True)
        for changes in ({'parent': 'other'}, {'evidence': ''}, {'required_for': 'missing'}):
            with self.assertRaises(ValueError):
                process_followups(run, 'one', [self.proposal(**changes)])
