import json
import unittest
from pathlib import Path
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]


class Stage3HelpersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import run_stage3_hermes as stage3
        cls.stage3 = stage3

    def test_body_accepts_plain_and_explanatory_json(self):
        self.assertEqual(self.stage3.body('{"a": 1}')['a'], 1)

    def test_schema_feedback_identifies_nested_evidence_array(self):
        from mvp.mcp_server import PLAN, validate
        plan = {'planId': 'p', 'createIndividuals': [], 'assertTypes': [],
                'assertRelations': [], 'closeStates': [], 'expectedSubgraph': [],
                'attachEvidence': [{'event': 'event', 'evidence': ['e1', 'e2']}]}
        problems = self.stage3.all_schema_problems(plan, PLAN, validate)
        self.assertTrue(any('$.attachEvidence[0].evidence' in p and 'string' in p
                            for p in problems))

    def test_planning_preserves_source_records_and_expands_only_explicit_ids(self):
        delta = {'evidence': [{'id': 'e1', 'source': 'AIS'}],
                 'textFacts': [{'predicate': 'name', 'value': '原文', 'span': [0, 2]}]}
        raw = {'evidenceRecords': [{'id': 'invented'}],
               'textFacts': [], 'attachEvidence': [{'event': 'ev', 'evidence': ['e1', 'unknown']}]}
        bound = self.stage3.bind_plan_inputs(raw, delta)
        self.assertEqual(bound['evidenceRecords'], delta['evidence'])
        self.assertEqual(bound['textFacts'], delta['textFacts'])
        self.assertEqual(bound['attachEvidence'], [
            {'event': 'ev', 'evidence': 'e1'}, {'event': 'ev', 'evidence': 'unknown'}])
        self.assertEqual(bound['expectedSubgraph'], [])
        self.assertEqual(raw['evidenceRecords'], [{'id': 'invented'}])

    def test_zero_operator_proposal_is_valid(self):
        from mvp.evolution import validate_document
        validate_document({'baseOntologyVersion': '00',
                           'rationale': 'Existing schema covers this round.',
                           'operators': []})

    def test_require_evolution_is_opt_in(self):
        import os
        self.assertNotEqual(os.environ.get('HERMES_STAGE3_REQUIRE_EVOLUTION'), '1')

    def test_plan_aliases_are_normalized(self):
        delta = {'evidence': [{'id': 'EV-AIS-1'}], 'textFacts': []}
        raw = {'createIndividuals': [{'id': 'OBS-EV-AIS-1', 'type': 'Event'}],
               'assertRelations': [
                   {'s': 'OBS-EV-AIS-1', 'p': 'hasEvidence', 'o': 'EV-AIS-1'},
                   {'s': 'OBS-EV-AIS-1', 'p': 'validFromInstant', 'o': 'T1'}],
               'attachEvidence': [], 'expectedSubgraph': []}
        bound = self.stage3.bind_plan_inputs(raw, delta)
        self.assertEqual(bound['assertRelations'], [{'s': 'OBS-EV-AIS-1', 'p': 'hasInstant', 'o': 'T1'}])
        self.assertIn({'event': 'OBS-EV-AIS-1', 'evidence': 'EV-AIS-1'}, bound['attachEvidence'])
        self.assertEqual(self.stage3.body('done: {"a": {"b": 2}}')['a']['b'], 2)
        self.assertEqual(self.stage3.body('```json\n{"a": 3}\n```')['a'], 3)

    def test_illegal_domain_duplicates_are_dropped_only_when_legal_copy_exists(self):
        from mvp.ontology import OntologyModel
        ontology = OntologyModel({
            'classes': {'State': 'TemporalEntity', 'CirclingState': 'State',
                        'Event': None, 'FishingEvent': 'Event',
                        'Plat': None, 'FishingVessel': 'Plat'},
            'dataProperties': {'trajectoryPattern': {'domain': 'State', 'datatype': 'string'}},
            'objectProperties': {'hasState': {'domain': 'Plat', 'range': 'State'}},
        })
        raw = {
            'createIndividuals': [
                {'id': 'S-1', 'type': 'CirclingState', 'properties': {'trajectoryPattern': 'circling'}},
                {'id': 'EV-1', 'type': 'FishingEvent', 'properties': {'trajectoryPattern': 'circling'}},
                {'id': 'EV-2', 'type': 'FishingEvent', 'properties': {'trajectoryPattern': 'straight'}},
            ],
            'assertRelations': [
                {'s': 'V-1', 'p': 'hasState', 'o': 'S-1'},
                {'s': 'EV-1', 'p': 'hasState', 'o': 'S-1'},
            ],
            'attachEvidence': [], 'expectedSubgraph': [],
        }
        graph = {'nodes': {'V-1': {'types': ['FishingVessel']}}}
        bound = self.stage3.bind_plan_inputs(raw, {'textFacts': []}, ontology, graph)
        nodes = {n['id']: n for n in bound['createIndividuals']}
        self.assertIn('trajectoryPattern', nodes['S-1']['properties'])
        self.assertNotIn('trajectoryPattern', nodes['EV-1']['properties'])
        self.assertIn('trajectoryPattern', nodes['EV-2']['properties'])
        self.assertEqual(bound['assertRelations'], [{'s': 'V-1', 'p': 'hasState', 'o': 'S-1'}])

    def test_calls_pairs_tool_result_to_call_name(self):
        messages = [
            {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
                "name": "mcp__stage3__queryState", "arguments": '{"vesselId":"V-017"}'}}]},
            {"role": "tool", "tool_call_id": "c1", "content": '{"states":["S-017-0"]}'},
        ]
        trace = self.stage3.calls(messages)
        self.assertEqual(trace[1]["name"], "mcp__stage3__queryState")
        self.assertEqual(trace[1]["result"]["states"], ["S-017-0"])

    def test_result_json_unwraps_mcp_content(self):
        value = {"content": [{"type": "text", "text": json.dumps({"status": "rejected"})}]}
        self.assertEqual(self.stage3.result_json(value)["status"], "rejected")

    def test_model_failure_stops_without_a_fallback_result(self):
        registry = Mock()
        agent_cls = Mock(side_effect=RuntimeError("model unavailable"))
        with self.assertRaisesRegex(RuntimeError, "model unavailable"):
            self.stage3.run_agent(agent_cls, registry, ["stage3"], "semantic", "p", "s", {"queryState"})
        self.assertEqual(registry.get_definitions.call_count, 0)

    def test_tool_allow_list_excludes_other_roles_and_admin_tools(self):
        definitions = [{"function": {"name": "mcp__stage3__queryState"}},
                       {"function": {"name": "mcp__stage3__executePlan"}},
                       {"function": {"name": "mcp__stage3__publishApproved"}}]
        selected = self.stage3.filter_tools(definitions, {"queryState"})
        self.assertEqual([item["function"]["name"] for item in selected], ["mcp__stage3__queryState"])


if __name__ == "__main__":
    unittest.main()
