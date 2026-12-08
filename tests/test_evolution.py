import json
import shutil
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from mvp.evolution import EvolutionService, FixtureModel, CompatibleModel, example, validate_document
from mvp.io import read_json

ROOT = Path(__file__).resolve().parents[1]


class EvolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.service = EvolutionService(self.directory, ROOT)
        self.graph = read_json(ROOT / 'data' / 'initial_graph.json')

    def tearDown(self):
        self.temp.cleanup()

    def submit(self, scenario='communication', **kwargs):
        return self.service.submit({'changes': scenario}, self.graph, FixtureModel(scenario, **kwargs))

    def test_three_scenarios_review_before_publication_and_restart(self):
        for scenario in ('communication', 'identity', 'units'):
            record = self.submit(scenario)
            self.assertEqual(record['status'], 'PENDING_REVIEW')
            before = self.service.agent.load_current().version
            self.assertNotEqual(record['candidate']['versionId'], before)
            self.assertTrue(record['validation']['hermitResultUsed'])
            reviewed = self.service.review(record['id'], 'approved', 'expert', 'checked')
            self.assertEqual(reviewed['status'], 'PUBLISHED')
            reopened = EvolutionService(self.directory, ROOT)
            self.assertEqual(reopened.agent.load_current().version, reviewed['publishedVersion'])
        normalized = self.service.normalize({'speedMps': 5.144444444444445})
        self.assertAlmostEqual(normalized['normalized']['speed'], 10)
        self.assertEqual(normalized['raw']['speedMps'], 5.144444444444445)
        self.assertEqual(self.graph, read_json(ROOT / 'data' / 'initial_graph.json'))

    def test_real_hermit_conflict_feedback_and_repair(self):
        self.graph['relations'].append({'s': 'V-017', 'p': 'invalidAreaLink', 'o': 'A-03'})
        record = self.submit(conflict=True)
        self.assertEqual(len(record['attempts']), 2)
        self.assertFalse(record['attempts'][0]['validation']['consistent'])
        self.assertTrue(record['attempts'][0]['validation']['hermitResultUsed'])
        self.assertEqual(record['status'], 'PENDING_REVIEW')

    def test_repair_exhaustion_and_invalid_json_are_not_published(self):
        class Invalid:
            name = 'invalid'
            def generate(self, context):
                return {'shell': 'run something'}
        record = self.service.submit({}, self.graph, Invalid(), 3)
        self.assertEqual(record['status'], 'NEEDS_HUMAN')
        self.assertEqual(len(record['attempts']), 3)
        with self.assertRaises(ValueError):
            self.service.review(record['id'], 'approved', 'expert', 'checked')
        self.assertEqual(self.service.agent.load_current().version, '00')

    def test_rejection_and_modified_candidate_need_new_approval(self):
        record = self.submit()
        revised = deepcopy(record['document'])
        revised['rationale'] = 'Expert corrected explanation'
        result = self.service.review(record['id'], 'modified', 'expert', 'corrected', revised)
        self.assertEqual(result['status'], 'PENDING_REVIEW')
        self.assertEqual(self.service.agent.load_current().version, '00')
        rejected = self.service.review(record['id'], 'rejected', 'expert', 'insufficient evidence')
        self.assertEqual(rejected['reviewStatus'], 'rejected')
        self.assertEqual(self.service.agent.load_current().version, '00')
        with self.assertRaises(ValueError):
            self.service.review(record['id'], 'approved', 'expert', 'checked')

    def test_stale_candidate_cannot_publish(self):
        first, second = self.submit(), self.submit('units')
        self.service.review(first['id'], 'approved', 'expert', 'checked')
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.service.review(second['id'], 'approved', 'expert', 'checked')

    def test_schema_blocks_paths_and_unknown_actions(self):
        candidate = example('communication', '00')
        candidate['operators'][0]['id'] = '../escape'
        with self.assertRaises(ValueError):
            validate_document(candidate)
        with self.assertRaises(ValueError):
            self.service.review('../escape', 'approved', 'expert', 'reason')

    def test_invalid_units_and_rule_references_rejected(self):
        class Static:
            name = 'static'
            def generate(inner, context):
                candidate = example('units', '00')
                candidate['operators'][1]['targetUnit'] = 'm/s'
                return candidate
        record = self.service.submit({}, self.graph, Static(), 1)
        self.assertEqual(record['status'], 'NEEDS_HUMAN')
        self.assertIn('unit mismatch', str(record['attempts']))

    def test_publication_failure_can_retry_approved_intent(self):
        record = self.submit()
        publish = self.service.agent.publish
        with patch.object(self.service.agent, 'publish', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                self.service.review(record['id'], 'approved', 'expert', 'checked')
        recovered = self.service.review(record['id'], 'approved', 'expert', 'retry')
        self.assertEqual(recovered['status'], 'PUBLISHED')
        self.assertEqual(len(recovered['reviews']), 1)

    def test_model_adapter_sends_schema_and_feedback(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, limit):
                return json.dumps({'choices': [{'message': {'content': json.dumps(example('units', '00'))}}]}).encode()
        with patch.dict('os.environ', {'MARITIME_LLM_URL': 'http://localhost:8081/v1/chat/completions', 'MARITIME_LLM_MODEL': 'local'}):
            with patch('mvp.evolution.urlopen', return_value=Response()) as request:
                result = CompatibleModel().generate({'attempts': [{'violatedConstraints': ['example conflict']}]})
                validate_document(result)
                payload = json.loads(request.call_args.args[0].data)
                self.assertEqual(payload['response_format']['type'], 'json_schema')
                self.assertIn('example conflict', payload['messages'][1]['content'])


if __name__ == '__main__':
    unittest.main()
