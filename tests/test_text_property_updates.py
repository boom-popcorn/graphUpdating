import unittest
from pathlib import Path
from copy import deepcopy
from mvp.io import read_json
from mvp.ontology import OntologyModel, OntologyAgent
from mvp.graph import GraphStore, ActionExecutionAgent
from scripts.run_stage3_hermes import bind_plan_inputs

class TextPropertyTests(unittest.TestCase):
    def test_grounded_update_of_existing_vessel(self):
        root=Path(__file__).resolve().parents[1]
        doc=read_json(root/'ontology/00/ontology.json')
        doc['dataProperties']['callSign']={'domain':'Plat','datatype':'string'}
        model=OntologyModel(doc)
        graph=read_json(root/'data/initial_graph.json')
        delta={'vesselId':'V-017','evidence':[{'id':'e','subject':'V-017'}],
               'textFacts':[{'subject':'V-017','predicate':'callSign','value':'TEST','evidence':'e'}]}
        plan={'planId':'test','baseOntologyVersion':'00','createIndividuals':[], 'assertTypes':[],
              'assertRelations':[],'closeStates':[],'expectedSubgraph':[]}
        bound=bind_plan_inputs(plan,delta,model,graph)
        agent=OntologyAgent(root/'ontology')
        self.assertTrue(agent.validate_plan(bound,model,graph,delta)['passed'])
        forged=deepcopy(bound)
        forged['updateProperties'][0]['properties']['callSign']='FORGED'
        self.assertFalse(agent.validate_plan(forged,model,graph,delta)['passed'])
        store=GraphStore(graph)
        result=ActionExecutionAgent(store).execute(bound)
        self.assertTrue(result['success'])
        self.assertEqual(store.snapshot()['nodes']['V-017']['properties']['callSign'],'TEST')
        self.assertEqual(ActionExecutionAgent(store).execute(bound)['updatedProperties'],0)
