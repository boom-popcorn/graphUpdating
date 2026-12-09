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
        self.assertEqual(self.stage3.body('done: {"a": {"b": 2}}')['a']['b'], 2)
        self.assertEqual(self.stage3.body('```json\n{"a": 3}\n```')['a'], 3)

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

    def test_rejected_review_becomes_next_round_delta_feedback(self):
        trace = [{"kind": "tool_result", "name": "mcp__stage3__recordReview", "result": {
            "content": [{"type": "text", "text": '{"event":"E-1","status":"rejected","reason":"insufficient evidence"}'}]}}]
        review = self.stage3.review_feedback(trace)
        next_delta = self.stage3.feedback_delta({"vesselId": "V-017"}, review)
        self.assertEqual(next_delta["feedback"]["status"], "rejected")
        self.assertEqual(next_delta["feedback"]["eventId"], "E-1")

    def test_run_agent_filters_allow_list_and_falls_back(self):
        tool_defs = [{"function": {"name": "mcp__stage3__queryState"}},
                     {"function": {"name": "mcp__stage3__publishApproved"}}]
        registry = Mock()
        registry.get_definitions.return_value = tool_defs
        agent_cls = Mock()
        agent_cls.side_effect = RuntimeError("offline")
        result = self.stage3.run_agent(agent_cls, registry, ["stage3"], "semantic", "p", "s",
                                       {"queryState"}, fallback=lambda: {"modalities": ["AIS", "radar"]})
        self.assertTrue(result["fallbackUsed"])
        self.assertEqual(result["output"]["modalities"], ["AIS", "radar"])
        self.assertEqual(registry.get_definitions.call_count, 0)

    def test_tool_allow_list_excludes_other_roles_and_admin_tools(self):
        definitions = [{"function": {"name": "mcp__stage3__queryState"}},
                       {"function": {"name": "mcp__stage3__executePlan"}},
                       {"function": {"name": "mcp__stage3__publishApproved"}}]
        selected = self.stage3.filter_tools(definitions, {"queryState"})
        self.assertEqual([item["function"]["name"] for item in selected], ["mcp__stage3__queryState"])


if __name__ == "__main__":
    unittest.main()
