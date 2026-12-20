"""Common adapter responses cannot bypass the controller's result boundary."""
import copy
import math
import os
import unittest
from unittest.mock import patch

from harness_cli.issues_contract import (
    IssueWorkerError, MAX_ENVELOPE, validate_envelope, validate_result,
)
from harness_cli.issues_worker import IssueWorkerError as NativeError


def response(**extra):
    return {'summary': 'Implemented behavior', 'decisions': [], 'unresolved': [],
            'followups': [], 'acceptance': [
                {'criterion': 'Works', 'satisfied': True, 'evidence': 'Behavioral test'}],
            'status': 'completed', 'thread_id': 'saved-session', **extra}


class ContractTests(unittest.TestCase):
    def rejects(self, value, session='saved-session'):
        with self.assertRaises(IssueWorkerError) as error:
            validate_envelope(value, session)
        self.assertEqual(error.exception.category, 'failed')

    def test_valid_response_preserves_optional_evidence_and_import_compatibility(self):
        value = response(metadata={'adapter': 'fixture'}, usage={'input_tokens': 12},
                         quota=None, lifecycle=[{'event': 'completed'}])
        self.assertIs(validate_envelope(value, 'saved-session'), value)
        self.assertIs(NativeError, IssueWorkerError)

    def test_missing_or_changed_checkpoint_and_incomplete_status_fail(self):
        for session in (None, '', 'different-session'):
            self.rejects(response(), session)
        for value in (response(status='failed'), response(thread_id=None),
                      response(unexpected='field')):
            self.rejects(value)
        for field in response():
            value = response()
            del value[field]
            self.rejects(value)

    def test_malformed_core_is_rejected_independent_of_adapter(self):
        for value in (response(summary=''), response(decisions='no'),
                      response(unresolved=[False]), response(followups=[{}]),
                      response(acceptance=[{'criterion': 'Works', 'satisfied': 1, 'evidence': 'test'}])):
            self.rejects(value)

    def test_optional_fields_are_bounded_json_and_never_credentials(self):
        for field in ('metadata', 'usage', 'quota'):
            self.rejects(response(**{field: []}))
        for value in (response(lifecycle=['raw output']),
                      response(metadata={'amount': math.nan}),
                      response(metadata={'amount': object()}),
                      response(metadata={'raw': 'Bearer supersecrettoken'}),
                      response(metadata={'raw': 'x' * MAX_ENVELOPE})):
            self.rejects(value)
        with patch.dict(os.environ, {'FIXTURE_API_KEY': 'private-fixture-credential'}):
            self.rejects(response(usage={'raw': 'private-fixture-credential'}))

    def test_core_schema_validates_followup_structure(self):
        proposal = {'id': 'next', 'title': 'Next', 'rationale': 'Needed',
                    'dependencies': [], 'acceptance': ['Works'], 'scope': ['src'],
                    'context': [], 'verification': [['python3', '-m', 'unittest']],
                    'evidence': 'Observed missing behavior', 'parent': 'current',
                    'required_for': None}
        value = response(followups=[proposal])
        validate_envelope(value, 'saved-session')
        for field, replacement in (('verification', ['shell']), ('scope', [1]),
                                   ('required_for', False), ('title', None)):
            invalid = copy.deepcopy(value)
            invalid['followups'][0][field] = replacement
            self.rejects(invalid)
        with self.assertRaises(IssueWorkerError):
            validate_result({key: value for key, value in response().items() if key != 'thread_id'})
