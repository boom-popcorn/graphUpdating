import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from mvp.dual_lane import DualLane, call, state, write_decision
from mvp.io import read_json
from mvp.run_events import atomic_json
from mvp.agents import SemanticPerceptionAgent
import mvp.mcp_server as mcp_server
from mvp.mcp_server import Server

ROOT = Path(__file__).resolve().parents[1]


class DualLaneTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        atomic_json(self.directory / "run_session.json", {"runId": "contract", "startedAt": "2026-12-16T00:00:00+00:00"})
        self.lane = DualLane(self.directory, ROOT)

    def test_human_publication_tool_is_not_model_visible(self):
        names = {tool["name"] for tool in self.lane.server.dispatch("tools/list", {})["tools"]}
        self.assertNotIn("publishApproved", names)

    def test_prepare_requires_the_checked_model_proposal(self):
        with self.assertRaisesRegex(ValueError, "没有通过模型生成"):
            self.lane.prepare({"evidence": []}, {"planId": "plan"})
        self.assertFalse((self.directory / "pending_writes.json").exists())
        self.assertFalse((self.directory / "review_request.json").exists())

    def test_same_model_proposal_is_staged_with_candidate_plan_and_no_preapproval_writes(self):
        class Model:
            name = "deepseek"
            model = "test-model"
            last_generation = {"rawModelOutput": '{"test":"raw proposal"}', "model": "test-model"}

            def generate(self, context):
                return {"baseOntologyVersion": context["ontology"]["versionId"],
                        "rationale": "Represent the observed event type for this evidence round.",
                        "operators": [{"kind": "ontology", "operation": "addClass",
                                       "id": "EvidenceBoundEvent", "parent": "Event"}]}

        raw = read_json(ROOT / "data/observations_disguised.json")
        raw["texts"] = read_json(ROOT / "data/texts_R001.json")["texts"]
        delta = SemanticPerceptionAgent().perceive(raw)
        with patch.object(mcp_server, "CompatibleModel", Model):
            generated = call(self.lane.server, "generateCandidate", {
                "deltaSemantics": delta, "ontologyVersion": "00"})
            checked = call(self.lane.server, "checkConsistency", {
                "proposalId": generated["proposalId"], "document": generated["document"]})
        self.assertTrue(checked["consistent"])
        self.assertTrue(checked["hermitResultUsed"])
        atomic_json(self.directory / "run_session.json", {
            "runId": "contract", "startedAt": "2026-12-16T00:00:00+00:00",
            "proposalId": generated["proposalId"]})
        saved = read_json(self.lane.service._path(generated["proposalId"]))
        from mvp.ontology import OntologyModel
        candidate = OntologyModel(saved["candidate"])
        event_id = "EV-CANDIDATE-ROUND-1"
        evidence = delta["evidence"][0]
        plan = {
            "planId": "P-CANDIDATE-ROUND-1", "baseOntologyVersion": candidate.version,
            "createIndividuals": [{"id": event_id, "type": "EvidenceBoundEvent", "properties": {}}],
            "assertTypes": [{"id": event_id, "type": "EvidenceBoundEvent"}],
            "assertRelations": [{"s": event_id, "p": "hasSubject", "o": "V-017"}],
            "closeStates": [], "expectedSubgraph": ["V-017", event_id],
            "evidenceRecords": delta["evidence"],
            "attachEvidence": [{"event": event_id, "evidence": evidence["id"]}],
            "textFacts": delta.get("textFacts", []), "ruleHits": [], "threatSummary": {}}
        self.lane.prepare(delta, plan)
        pending = read_json(self.directory / "pending_writes.json")
        self.assertEqual(pending["proposalId"], generated["proposalId"])
        self.assertEqual(len(pending["items"]), 1)
        self.assertEqual(pending["items"][0]["plan"], plan)
        self.assertEqual(pending["items"][0]["validation"]["ontologyVersion"], candidate.version)
        snapshot = self.lane.graph.snapshot()
        self.assertNotIn(event_id, snapshot["nodes"])
        self.assertEqual(self.lane.service.agent.load_current().version, "00")
        lanes = __import__("mvp.dual_lane", fromlist=["state"]).state(self.directory, ROOT)
        self.assertEqual(lanes["proposalId"], generated["proposalId"])
        self.assertTrue(lanes["modelOutput"])
        # R1 is explicitly activated by this test reviewer; it must derive a type
        # on a planned individual, rather than relying on model-declared hits.
        pending['items'][0]['plan']['createIndividuals'].append({
            'id': 'S-RULE', 'type': 'State', 'properties': {'speed': 0.7}})
        pending['items'][0]['plan']['assertRelations'].append({
            's': 'V-017', 'p': 'hasState', 'o': 'S-RULE'})
        pending['items'][0]['plan']['expectedSubgraph'].append('S-RULE')
        atomic_json(self.directory / 'pending_writes.json', pending)

        write_decision(self.directory, {"proposalId": generated["proposalId"], "status": "approved",
                                        "reviewer": "integration reviewer", "reason": "candidate plan reviewed",
                                        "activateRules": []})
        with self.assertRaisesRegex(ValueError, '封存'):
            write_decision(self.directory, {"proposalId": generated["proposalId"], "status": "approved",
                                           "reviewer": "integration reviewer", "reason": "candidate plan reviewed",
                                           "activateRules": ["R1"]})
        self.lane.administer(True)
        completed = DualLane(self.directory, ROOT)
        self.assertEqual(completed.service.agent.load_current().version, candidate.version)
        self.assertIn(event_id, completed.graph.snapshot()["nodes"])
        self.assertIn('LoiteringState', completed.graph.snapshot()['nodes']['S-RULE']['types'])
        self.assertEqual(read_json(self.directory / 'rule_inference.json')['ruleHits'], ['R1'])
        self.assertEqual(read_json(self.directory / 'rule_inference.json')['builtinRules'], ['R1'])
        self.assertEqual(read_json(self.directory / 'rule_inference.json')['humanActivatedRules'], [])
        self.lane.administer(True)
        self.assertEqual(completed.service.agent.load_current().version, candidate.version)
        self.assertEqual(read_json(self.directory / "pending_writes.json")["status"], "COMMITTED")
        rows = __import__("mvp.run_events", fromlist=["read_events"]).read_events(self.directory)["events"]
        kinds = [item["kind"] for item in rows]
        self.assertLess(kinds.index("review_decision"), kinds.index("ontology_published"))
        self.assertLess(kinds.index("ontology_published"), kinds.index("graph_updated"))

    def test_authoritative_proposal_id_is_required_before_review(self):
        atomic_json(self.directory / "run_session.json", {"runId": "contract", "proposalId": "EP-" + "a" * 32})
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.lane.prepare({"evidence": []}, {"planId": "plan"})
        self.assertFalse((self.directory / "pending_writes.json").exists())


if __name__ == "__main__":
    unittest.main()
