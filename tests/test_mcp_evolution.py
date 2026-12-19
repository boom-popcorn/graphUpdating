import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mvp.mcp_server as mcp_server

from mvp.evolution import EvolutionService
from mvp.io import read_json
from mvp.mcp_server import Server

ROOT = Path(__file__).resolve().parents[1]


class SnapshotGraph:
    keep_open = False

    def snapshot(self):
        return read_json(ROOT / "data" / "initial_graph.json")


class EvolutionMCPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = EvolutionService(Path(self.temp.name), ROOT)
        self.server = Server(SnapshotGraph(), self.service)
        self.server.dispatch("initialize", {})

    def tearDown(self):
        self.temp.cleanup()

    def call(self, name, arguments):
        result = self.server.dispatch("tools/call", {"name": name, "arguments": arguments})
        self.assertFalse(result.get("isError"), result)
        return json.loads(result["content"][0]["text"])

    def test_model_tools_are_separate_from_publication(self):
        names = {tool["name"] for tool in self.server.dispatch("tools/list", {})["tools"]}
        self.assertTrue({"listOntology", "listOperators", "getProposal", "generateCandidate", "checkConsistency"} <= names)
        self.assertNotIn("publishApproved", names)

    def test_candidate_generation_fails_closed_without_model_credentials(self):
        names = ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL",
                 "MARITIME_LLM_API_KEY", "MARITIME_LLM_URL", "MARITIME_LLM_MODEL")
        with patch.dict(os.environ, {name: "" for name in names}):
            result = self.server.dispatch("tools/call", {"name": "generateCandidate", "arguments": {
                "deltaSemantics": {"modalities": ["trajectory"], "unknownSemantics": [{"observationIds": ["EV-1"]}]},
                "ontologyVersion": "00"}})
        self.assertTrue(result["isError"])
        self.assertIn("Configure", result["content"][0]["text"])
        self.assertEqual(list((Path(self.temp.name) / "proposals").glob("*.json")), [])

    def test_checked_document_must_match_the_saved_deepseek_proposal(self):
        class Model:
            name = "deepseek"
            model = "test-model"
            last_generation = {"rawModelOutput": '{"test":"proposal"}', "model": "test-model"}

            def generate(self, context):
                return {"baseOntologyVersion": context["ontology"]["versionId"],
                        "rationale": "Add the evidence-supported event type.",
                        "operators": [{"kind": "ontology", "operation": "addClass",
                                       "id": "ObservedEventCandidate", "parent": "Event"}]}

        with patch.object(mcp_server, "CompatibleModel", Model):
            candidate = self.call("generateCandidate", {
                "deltaSemantics": {"modalities": ["trajectory", "text"],
                                   "unknownSemantics": [{"observationIds": ["EV-1"]}]},
                "ontologyVersion": "00"})
            record = self.call("getProposal", {"proposalId": candidate["proposalId"]})
            self.assertEqual(record["provider"], "deepseek")
            self.assertTrue(record["generation"]["rawModelOutput"])
            tampered = dict(candidate["document"], rationale="Different document")
            rejected = self.server.dispatch("tools/call", {"name": "checkConsistency", "arguments": {
                "proposalId": candidate["proposalId"], "document": tampered}})
            self.assertTrue(rejected["isError"])
            report = self.call("checkConsistency", {"proposalId": candidate["proposalId"],
                                                       "document": candidate["document"]})
            self.assertTrue(report["consistent"])
            self.assertTrue(report["hermitResultUsed"])
            saved = self.call("getProposal", {"proposalId": candidate["proposalId"]})
            self.assertEqual(saved["provider"], "deepseek")
            self.assertEqual(saved["id"], report["proposalId"])

    def test_check_requires_the_generated_proposal_id(self):
        with self.assertRaisesRegex(ValueError, "proposalId"):
            self.server.dispatch("tools/call", {"name": "checkConsistency", "arguments": {
                "document": {"operators": []}}})


if __name__ == "__main__":
    unittest.main()
