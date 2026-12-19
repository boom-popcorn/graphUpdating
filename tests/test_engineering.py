from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from mvp import web_server
from mvp.agents import DecisionPlanningAgent
from mvp.graph import ActionExecutionAgent, GraphStore
from mvp.harness import Harness
from mvp.io import read_json, write_json, write_text
from mvp.ontology import OntologyModel
from mvp.playback import PlaybackSession
from run_demo import export_ontology, run


ROOT = Path(__file__).resolve().parents[1]


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "ontology" / "00", self.root / "ontology" / "00")
        self.initial = read_json(ROOT / "data" / "initial_graph.json")
        self.raw = read_json(ROOT / "data" / "observations_R001.json")
        self.harness = Harness(self.root, self.initial)

    def prepared(self):
        delta = self.harness.semantic_agent.perceive(self.raw)
        agent = self.harness.ontology_agent
        current = agent.load_current()
        report, ontology = agent.validate_ontology(current, agent.propose(delta, current), self.initial)
        self.assertTrue(report["consistent"])
        plan = self.harness.planning_agent.plan(delta, ontology, self.initial)
        return delta, ontology, plan


class ReplanningTests(ScenarioTest):
    def test_type_and_evidence_repairs_preserve_unrelated_decisions(self):
        delta, ontology, plan = self.prepared()
        plan["createIndividuals"][1]["type"] = "UnknownEvent"
        plan["assertTypes"][1]["type"] = "UnknownEvent"
        plan["attachEvidence"] = [{"event": "E-017", "evidence": "missing"}]
        plan["evidenceRecords"] = []
        plan["operatorNote"] = "retain this decision"
        before = deepcopy(plan)
        validation = self.harness.ontology_agent.validate_plan(plan, ontology, self.initial, delta)
        self.assertFalse(validation["passed"])
        # Regeneration is forbidden: repairs must apply to the actual rejected plan.
        with patch.object(DecisionPlanningAgent, "plan", side_effect=AssertionError("unexpected regeneration")):
            repaired = self.harness.planning_agent.replan(plan, validation, delta, ontology, self.initial)
        self.assertEqual(plan, before)
        self.assertEqual(repaired["operatorNote"], "retain this decision")
        self.assertEqual(repaired["closeStates"], plan["closeStates"])
        self.assertEqual(repaired["assertRelations"], plan["assertRelations"])
        self.assertEqual(repaired["replanAttempt"], 2)
        self.assertEqual(len(repaired["attachEvidence"]), 6)
        self.assertEqual(len(repaired["evidenceRecords"]), 6)
        self.assertEqual({item["action"] for item in repaired["replanRepairs"]}, {"restoreEventType", "restoreEvidence"})
        self.assertTrue(self.harness.ontology_agent.validate_plan(repaired, ontology, self.initial, delta)["passed"])

    def test_missing_evidence_is_restored_from_matching_observations_only(self):
        delta, ontology, plan = self.prepared()
        plan["attachEvidence"] = []
        validation = self.harness.ontology_agent.validate_plan(plan, ontology, self.initial, delta)
        repaired = self.harness.planning_agent.replan(plan, validation, delta, ontology, self.initial)
        self.assertTrue(self.harness.ontology_agent.validate_plan(repaired, ontology, self.initial, delta)["passed"])
        delta["evidence"] = []
        unrepaired = self.harness.planning_agent.replan(plan, validation, delta, ontology, self.initial)
        self.assertEqual(unrepaired["attachEvidence"], [])
        self.assertFalse(self.harness.ontology_agent.validate_plan(unrepaired, ontology, self.initial, delta)["passed"])

    def test_no_suggestion_does_not_silently_repair_a_plan(self):
        delta, ontology, plan = self.prepared()
        plan["createIndividuals"][1]["type"] = "UnknownEvent"
        repaired = self.harness.planning_agent.replan(plan, {"suggestions": []}, delta, ontology, self.initial)
        self.assertEqual(repaired["createIndividuals"], plan["createIndividuals"])
        self.assertEqual(repaired["replanRepairs"], [])

    def test_missing_registration_and_combined_missing_links_are_repaired(self):
        delta, ontology, base = self.prepared()
        for combined in (False, True):
            with self.subTest(combined=combined):
                plan = deepcopy(base)
                plan["evidenceRecords"] = []
                if combined:
                    plan["createIndividuals"][1]["type"] = "UnknownEvent"
                    plan["attachEvidence"] = []
                validation = self.harness.ontology_agent.validate_plan(plan, ontology, self.initial, delta)
                self.assertFalse(validation["checks"]["provenanceCheck"])
                repaired = self.harness.planning_agent.replan(plan, validation, delta, ontology, self.initial)
                self.assertTrue(self.harness.ontology_agent.validate_plan(repaired, ontology, self.initial, delta)["passed"])

    def test_report_retains_rejected_plan_and_its_feedback(self):
        report = self.harness.run_round(self.raw, demo_mode="plan_rejected")
        history = report["planHistory"]
        self.assertEqual(len(history), 2)
        self.assertFalse(history[0]["validation"]["passed"])
        self.assertTrue(history[1]["validation"]["passed"])
        self.assertEqual(history[0]["plan"]["createIndividuals"][1]["type"], "UndeclaredEventType")
        self.assertTrue(history[1]["plan"]["replanRepairs"])


class ReviewTests(unittest.TestCase):
    def test_arbitrary_multilevel_event_subclass_uses_current_ontology(self):
        ontology = OntologyModel({"classes": {"Event": None, "NewEvent": "Event", "CustomEvent": "NewEvent", "State": None}})
        graph = GraphStore({"nodes": {"custom": {"types": ["CustomEvent"]}, "state": {"types": ["State"]}}})
        executor = ActionExecutionAgent(graph, ontology)
        result = executor.record_review("custom", "confirmed", "verified")
        self.assertTrue(result["eventRetained"])
        self.assertEqual(graph.document["nodes"]["custom"]["properties"]["reviewStatus"], "confirmed")
        before = graph.snapshot()
        for event, status in (("state", "confirmed"), ("absent", "confirmed"), ("custom", "invalid")):
            with self.assertRaises(ValueError):
                executor.record_review(event, status, "invalid")
        self.assertEqual(graph.snapshot(), before)


class PlaybackTests(ScenarioTest):
    def test_all_eight_stages_write_only_at_execution_and_finish_once(self):
        session = PlaybackSession(self.harness, self.raw)
        self.assertEqual(session.snapshot()["step"], 0)
        statuses = ["OBSERVATIONS_RECEIVED", "PERCEIVED", "ONTOLOGY_VALIDATED", "PLANNED",
                    "PLAN_VALIDATED", "READY_TO_EXECUTE", "COMMITTED", "FEEDBACK"]
        for step, status in enumerate(statuses, 1):
            state = session.advance()
            self.assertEqual(state["step"], step)
            self.assertEqual(state["status"], status)
            if step < 7:
                self.assertEqual(self.harness.graph.document, self.initial)
        self.assertTrue(state["complete"])
        self.assertEqual(len(state["graph"]["commits"]), 1)
        self.assertEqual(session.advance()["step"], 8)
        self.assertEqual(len(self.harness.graph.document["commits"]), 1)
        self.assertTrue(self.harness.execution_agent.record_review("E-017", "confirmed", "checked")["eventRetained"])

    def test_ontology_rejection_stops_at_step_three(self):
        session = PlaybackSession(self.harness, self.raw, "ontology_conflict")
        for _ in range(3):
            state = session.advance()
        self.assertTrue(state["terminal"])
        self.assertEqual(state["status"], "REJECTED")
        self.assertEqual(session.advance()["step"], 3)
        self.assertEqual(self.harness.graph.document, self.initial)
        self.assertFalse((self.root / "ontology" / "01").exists())

    def test_replanning_revalidates_at_step_six(self):
        session = PlaybackSession(self.harness, self.raw, "plan_rejected")
        for _ in range(5):
            state = session.advance()
        self.assertEqual(state["status"], "PLAN_REJECTED")
        self.assertEqual(self.harness.graph.document, self.initial)
        repaired = session.advance()
        self.assertEqual(repaired["status"], "REPLANNED")
        self.assertTrue(repaired["report"]["planValidation"]["passed"])
        self.assertTrue(repaired["report"]["updatePlan"]["replanRepairs"])
        self.assertEqual(session.advance()["status"], "COMMITTED")
        self.assertTrue(session.advance()["complete"])

    def test_execution_failure_rolls_back_and_finishes(self):
        session = PlaybackSession(self.harness, self.raw, "execution_rollback")
        for _ in range(7):
            state = session.advance()
        self.assertEqual(state["status"], "EXECUTION_FAILED")
        self.assertTrue(state["report"]["executionResult"]["rolledBack"])
        self.assertEqual(state["graph"], self.initial)
        self.assertTrue(session.advance()["complete"])
        self.assertEqual(session.advance()["step"], 8)

    def test_invalid_mode_is_rejected_before_advancing(self):
        with self.assertRaises(ValueError):
            PlaybackSession(self.harness, self.raw, "unknown")


class AtomicIOTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_json_and_text_roundtrip_and_replace(self):
        path = self.root / "nested" / "result.json"
        write_json(path, {"中文": [1, 2]})
        self.assertEqual(read_json(path), {"中文": [1, 2]})
        write_json(path, {"new": True})
        self.assertEqual(read_json(path), {"new": True})
        write_text(path, "海上\n更新\n")
        self.assertEqual(path.read_bytes(), "海上\n更新\n".encode())
        self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_serialization_failure_preserves_existing_file(self):
        path = self.root / "result.json"
        write_json(path, {"old": True})
        before = path.read_bytes()
        with self.assertRaises(TypeError):
            write_json(path, {"notSerializable": object()})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_replace_and_fsync_failure_preserve_file_and_cleanup(self):
        path = self.root / "result.txt"
        write_text(path, "old")
        for operation in ("os.replace", "os.fsync"):
            with self.subTest(operation=operation):
                with patch("mvp.io." + operation, side_effect=OSError("injected")):
                    with self.assertRaises(OSError):
                        write_text(path, "new")
                self.assertEqual(path.read_text(), "old")
                self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_concurrent_writers_use_unique_staging_files(self):
        path = self.root / "result.json"
        barrier = threading.Barrier(4)
        from mvp.io import os
        fsync = os.fsync
        def synchronized_flush(descriptor):
            fsync(descriptor)
            barrier.wait(timeout=10)
        values = [{"writer": i, "payload": str(i) * 10000} for i in range(4)]
        with patch("mvp.io.os.fsync", side_effect=synchronized_flush):
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda value: write_json(path, value), values))
        self.assertIn(read_json(path), values)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_replace_retries_sharing_violation_then_publishes_complete_json(self):
        from mvp.io import os
        path = self.root / "telemetry.json"
        write_json(path, {"old": True})
        replace = os.replace
        attempts = []

        def temporarily_locked(source, target):
            attempts.append(source)
            if len(attempts) <= 2:
                self.assertEqual(read_json(path), {"old": True})
                raise PermissionError(13, "WinError 5: reader holds destination")
            return replace(source, target)

        with patch("mvp.io.os.replace", side_effect=temporarily_locked), patch("mvp.io.time.sleep") as sleep:
            write_json(path, {"new": [1, 2, 3]})
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(read_json(path), {"new": [1, 2, 3]})
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_persistent_permission_error_is_bounded_and_preserves_business_file(self):
        path = self.root / "graph.json"
        write_json(path, {"old": True})
        with patch("mvp.io.os.replace", side_effect=PermissionError(13, "locked")) as replace, \
                patch("mvp.io.time.sleep") as sleep:
            with self.assertRaises(PermissionError):
                write_json(path, {"new": True})
        self.assertEqual(replace.call_count, 7)
        self.assertEqual(sleep.call_count, 6)
        self.assertEqual(read_json(path), {"old": True})
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "Windows file sharing semantics")
    def test_real_windows_reader_releases_destination_during_retry(self):
        from mvp.io import time
        path = self.root / "telemetry.json"
        write_json(path, {"old": True})
        opened = threading.Event()
        release = threading.Event()

        def reader():
            with path.open('r', encoding='utf-8') as stream:
                stream.read()
                opened.set()
                release.wait(timeout=2)

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            self.assertTrue(opened.wait(timeout=2))
            # A real Windows sharing violation, without mocking os.replace.
            sleep = time.sleep

            def unlock_on_retry(delay):
                release.set()
                thread.join(timeout=2)
                sleep(delay)

            with patch('mvp.io.time.sleep', side_effect=unlock_on_retry):
                write_json(path, {"new": True})
            self.assertTrue(release.is_set())
            self.assertEqual(read_json(path), {"new": True})
            self.assertEqual(list(self.root.glob('*.tmp')), [])
        finally:
            release.set()
            thread.join(timeout=2)


class CLITests(ScenarioTest):
    def test_unpublished_directories_are_not_exported(self):
        unpublished = self.root / "ontology" / "03"
        unpublished.mkdir()
        (unpublished / "ontology.json").write_text("{}", encoding="utf-8")
        destination = self.root / "export"
        export_ontology(self.root / "ontology", destination)
        self.assertTrue((destination / "00" / "ontology.json").is_file())
        self.assertFalse((destination / "03").exists())

    def test_incomplete_version_index_fails_before_export(self):
        from mvp.io import write_json
        write_json(self.root / "ontology" / "versions.json", {
            "latestVersion": "02", "versions": [{"versionId": "02", "path": "02/ontology.ttl"}],
        })
        destination = self.root / "export"
        with self.assertRaisesRegex(ValueError, "incomplete"):
            export_ontology(self.root / "ontology", destination)
        self.assertFalse(destination.exists())

    def test_all_modes_export_reports_and_only_published_versions(self):
        output = self.root / "reports"
        for mode, status, version in (("standard", "COMMITTED", "01"),
                                      ("ontology_conflict", "REJECTED", "00"),
                                      ("plan_rejected", "COMMITTED", "01"),
                                      ("execution_rollback", "EXECUTION_FAILED", "01")):
            with self.subTest(mode=mode), contextlib.redirect_stdout(io.StringIO()):
                report = run(ROOT / "data" / "observations_R001.json", output, mode)
                saved = read_json(output / "round_R-001.json")
                self.assertEqual(saved, report)
                self.assertEqual(saved["status"], status)
                self.assertEqual(saved["ontologyVersion"], version)
                index = read_json(output / "ontology" / "versions.json")
                self.assertEqual(index["latestVersion"], version)
                self.assertEqual((output / "ontology" / "01").exists(), version == "01")
                self.assertIn("incrementalWrites,", (output / "metrics.csv").read_text())
                if status != "COMMITTED":
                    self.assertEqual(read_json(output / "graph_after_R-001.json"), self.initial)


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web_server.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection(*self.server.server_address, timeout=10)
        self.addCleanup(conn.close)
        data = body if isinstance(body, str) else json.dumps(body) if body is not None else None
        conn.request(method, path, data, headers or {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        return response.status, json.loads(raw) if raw else None

    def test_health_reports_jar_presence_without_starting_java(self):
        with patch("mvp.ontology.subprocess.run", side_effect=AssertionError("Java must not run")):
            status, body = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["reasoner"], "HermiT")

    def test_run_endpoint_requires_confirmed_model_cost(self):
        with patch.object(web_server.JOBS, 'start', side_effect=ValueError('请先确认 DeepSeek 模型调用及 token 费用')) as start:
            status, body = self.request("POST", "/api/run", {})
        self.assertEqual(status, 400)
        self.assertIn('费用', body['error'])
        start.assert_called_once_with({})

    def test_legacy_mutation_endpoints_are_removed(self):
        for path in ('/api/review', '/api/ontology-review', '/api/evolution', '/api/evolution/propose',
                     '/api/evolution/review', '/api/legacy-run-disabled', '/ontology-proposals'):
            with self.subTest(path=path):
                method = 'POST' if path.startswith('/api/') and path not in ('/api/evolution',) else 'GET'
                status, _ = self.request(method, path, {} if method == 'POST' else None)
                self.assertEqual(status, 404)

    def test_foreign_origin_cannot_start_a_paid_run(self):
        with patch.object(web_server.JOBS, 'start') as start:
            status, body = self.request('POST', '/api/run', {'caseId': 'narrative', 'confirmedCost': True},
                                        {'Origin': 'https://foreign.test', 'Content-Type': 'application/json'})
        self.assertEqual(status, 403)
        self.assertIn('外部网页', body['error'])
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
