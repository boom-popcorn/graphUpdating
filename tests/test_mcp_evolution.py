import json
import tempfile
import unittest
from pathlib import Path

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
        self.server = Server(SnapshotGraph(), EvolutionService(Path(self.temp.name), ROOT))
        self.server.dispatch("initialize", {})

    def tearDown(self):
        self.temp.cleanup()

    def call(self, name, arguments):
        response = self.server.dispatch("tools/call", {"name": name, "arguments": arguments})
        self.assertFalse(response.get("isError"), response)
        return json.loads(response["content"][0]["text"])

    def test_discovery_and_candidate_check_are_separate(self):
        names = {tool["name"] for tool in self.server.dispatch("tools/list", {})["tools"]}
        self.assertTrue({"listOntology", "listOperators", "getProposal", "generateCandidate", "checkConsistency"} <= names)
        self.assertNotIn("publishApproved", names)
        candidate = self.call("generateCandidate", {
            "deltaSemantics": {"source": "CommunicationMonitor", "changes": [{"field": "encryptedFrequency"}]},
            "ontologyVersion": "00",
        })
        self.assertEqual(candidate["validationSummary"]["hermitResultUsed"], False)
        record = self.call("getProposal", {"proposalId": candidate["proposalId"]})
        self.assertEqual(record["status"], "GENERATED")
        report = self.call("checkConsistency", {"proposalId": candidate["proposalId"], "document": candidate["document"]})
        self.assertTrue(report["consistent"])
        self.assertTrue(report["hermitResultUsed"])

    def test_conflicting_graph_is_rejected_by_hermit(self):
        candidate = self.call("generateCandidate", {
            "deltaSemantics": {"scenario": "communication"}, "ontologyVersion": "00",
        })
        graph = read_json(ROOT / "data" / "initial_graph.json")
        graph["relations"].append({"s": "V-017", "p": "invalidAreaLink", "o": "A-03"})
        document = candidate["document"]
        document["operators"].append({"kind": "ontology", "operation": "addObjectProperty",
                                       "id": "invalidAreaLink", "domain": "Plat", "range": "State"})
        report = self.call("checkConsistency", {
            "proposalId": candidate["proposalId"], "document": document, "graph": graph,
        })
        self.assertFalse(report["consistent"])
        self.assertTrue(report["hermitResultUsed"])
        self.assertTrue(report["violatedConstraints"])


if __name__ == "__main__":
    unittest.main()
