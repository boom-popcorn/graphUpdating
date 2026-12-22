import unittest
from copy import deepcopy
from pathlib import Path
from mvp.io import read_json
from mvp.ontology import OntologyModel
from mvp.rule_runtime import infer, compile_rule, builtin_rules


class RuleRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.doc = read_json(Path(__file__).resolve().parents[1] / 'ontology/00/ontology.json')
        self.model = OntologyModel(self.doc)
        self.graph = {'nodes': {'v': {'types': ['FishingVessel']},
                                's': {'types': ['State'], 'properties': {'speed': 0.7}}},
                      'relations': [{'s': 'v', 'p': 'hasState', 'o': 's'}]}
        self.plan = {'createIndividuals': [], 'assertTypes': [], 'assertRelations': []}

    def test_only_explicit_activation_executes(self):
        self.assertEqual(infer(self.model, self.graph, self.plan, [])['ruleHits'], [])
        r = infer(self.model, self.graph, self.plan, ['R1'])
        self.assertEqual(r['ruleHits'], ['R1'])
        self.assertIn({'id': 's', 'type': 'LoiteringState'}, r['assertTypes'])
        self.assertEqual(r['proof'][0]['rule'], 'R1')
        self.assertEqual(self.graph['nodes']['s']['types'], ['State'])

    def test_builtin_authority_is_limited_to_unchanged_initial_rules(self):
        self.assertEqual(builtin_rules(self.model), ['R1'])
        self.doc['rules']['new'] = {'swrl': 'State(?s) -> LoiteringState(?s)', 'executionStatus': 'draft'}
        self.assertEqual(builtin_rules(OntologyModel(self.doc)), ['R1'])
        self.doc['rules']['R1']['swrl'] = 'State(?s) -> LoiteringState(?s)'
        self.assertEqual(builtin_rules(OntologyModel(self.doc)), [])

    def test_false_condition_and_planned_individual(self):
        self.graph['nodes']['s']['properties']['speed'] = 8
        self.assertEqual(infer(self.model, self.graph, self.plan, ['R1'])['ruleHits'], [])
        self.plan['createIndividuals'] = [{'id': 's2', 'type': 'State', 'properties': {'speed': 0.7}}]
        self.plan['assertRelations'] = [{'s': 'v', 'p': 'hasState', 'o': 's2'}]
        self.assertIn({'id': 's2', 'type': 'LoiteringState'},
                      infer(self.model, self.graph, self.plan, ['R1'])['assertTypes'])

    def test_unsupported_heads_and_unbound_variables_rejected(self):
        for swrl in ['State(?s) -> speed(?s, 1)', 'State(?s) -> LoiteringState(?new)',
                     'swrlb:lessThan(?x, 5) -> LoiteringState(?x)']:
            with self.assertRaises(ValueError):
                compile_rule({'swrl': swrl}, self.model)

    def test_string_comparison_and_fixed_point(self):
        self.doc['dataProperties']['pattern'] = {'domain': 'State', 'datatype': 'string'}
        self.doc['rules']['R2'] = {'swrl': 'State(?s) ^ pattern(?s, "circling") -> LoiteringState(?s)'}
        self.doc['rules']['R3'] = {'swrl': 'LoiteringState(?s) -> State(?s)'}
        graph = deepcopy(self.graph)
        graph['nodes']['s']['properties'] = {'pattern': 'circling'}
        r = infer(OntologyModel(self.doc), graph, self.plan, ['R3', 'R2'])
        self.assertEqual(r['ruleHits'], ['R2', 'R3'])

    def test_string_equal_is_case_sensitive(self):
        self.doc['dataProperties']['trajectoryPattern'] = {'domain': 'State', 'datatype': 'string'}
        self.doc['rules']['R2'] = {'swrl': 'State(?s) ^ trajectoryPattern(?s, ?p) ^ swrlb:stringEqual(?p, "circling") -> LoiteringState(?s)'}
        model = OntologyModel(self.doc)
        body, head = compile_rule(model.rules['R2'], model)
        self.assertEqual(head, [('LoiteringState', ['?s'])])
        matched = deepcopy(self.graph)
        matched['nodes']['s']['properties'] = {'trajectoryPattern': 'circling'}
        self.assertIn({'id': 's', 'type': 'LoiteringState'},
                      infer(model, matched, self.plan, ['R2'])['assertTypes'])
        mismatched = deepcopy(self.graph)
        mismatched['nodes']['s']['properties'] = {'trajectoryPattern': 'Circling'}
        self.assertEqual(infer(model, mismatched, self.plan, ['R2'])['ruleHits'], [])

    def test_inclusive_numeric_boundaries(self):
        self.doc['rules']['R2'] = {'swrl': 'State(?s) ^ speed(?s, ?x) ^ swrlb:greaterThanOrEqual(?x, 0.7) ^ swrlb:lessThanOrEqual(?x, 0.7) -> LoiteringState(?s)'}
        self.assertEqual(infer(OntologyModel(self.doc), self.graph, self.plan, ['R2'])['ruleHits'], ['R2'])

    def test_typed_literal_comparison(self):
        self.doc['rules']['Typed'] = {'swrl': 'State(?s) ^ speed(?s, ?x) ^ swrlb:greaterThanOrEqual(?x, "0.6"^^xsd:decimal) -> LoiteringState(?s)'}
        result = infer(OntologyModel(self.doc), self.graph, self.plan, ['Typed'])
        self.assertEqual(result['ruleHits'], ['Typed'])
        self.assertEqual(result['proof'][0]['assertion']['type'], 'LoiteringState')


    def test_relation_conclusion_compiles_and_infers(self):
        self.doc['rules']['R_link'] = {
            'swrl': 'FishingVessel(?v) ^ hasState(?v, ?s) ^ SensitiveArea(?a) -> dependsOn(?s, ?a)'}
        graph = deepcopy(self.graph)
        graph['nodes']['a'] = {'types': ['SensitiveArea']}
        model = OntologyModel(self.doc)
        body, head = compile_rule(model.rules['R_link'], model)
        self.assertEqual(head, [('dependsOn', ['?s', '?a'])])
        result = infer(model, graph, self.plan, ['R_link'])
        self.assertEqual(result['ruleHits'], ['R_link'])
        self.assertIn({'s': 's', 'p': 'dependsOn', 'o': 'a'}, result['assertRelations'])
        self.assertEqual(result['proof'][0]['assertion'], {'s': 's', 'p': 'dependsOn', 'o': 'a'})

    def test_relation_conclusion_requires_two_bound_individuals(self):
        for swrl in ['FishingVessel(?v) -> dependsOn(?v, ?new)',
                     'FishingVessel(?v) -> dependsOn(?v)']:
            with self.assertRaises(ValueError):
                compile_rule({'swrl': swrl}, self.model)


if __name__ == '__main__':
    unittest.main()
