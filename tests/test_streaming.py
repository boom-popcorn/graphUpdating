from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from mvp.harness import Harness
from mvp.io import read_json
from mvp.streaming import EventWindows, StreamEvent, StreamProcessor, Window

ROOT = Path(__file__).resolve().parents[1]


def event(event_id="one", seconds=101., subject="V-100", source="AIS", arrived=0.):
    from mvp.streaming import iso
    payload = {"speedKn": .8, "confidence": .95}
    if source == "Text":
        payload = {"source": "PublicReport", "rawText": "举报：疑似非法捕捞，请核查该船。", "confidence": .9}
    return StreamEvent.parse({"id": event_id, "timestamp": iso(seconds), "source": source,
                              "subject": subject, "payload": payload}, arrived=arrived)


class WindowTests(unittest.TestCase):
    def test_out_of_order_sources_group_by_subject_and_event_time(self):
        windows = EventWindows(lateness=2)
        windows.add(event("ais", 108))
        windows.add(event("text", 102, source="Text"))
        windows.add(event("radar", 103, subject="V-101", source="Radar"))
        ready = windows.ready(now=20)
        self.assertEqual(len(ready), 2)
        first = next(w for w in ready if w.subject == "V-100")
        self.assertEqual(set(first.events), {"ais", "text"})
        self.assertEqual((first.start, first.end), (100., 110.))
        self.assertEqual(len(first.raw("A-03", True)["texts"]), 1)

    def test_watermark_and_idle_timeout_do_not_reopen_closed_windows(self):
        windows = EventWindows()
        windows.add(event("old", 101, arrived=0))
        self.assertEqual(windows.ready(now=8), [])
        windows.add(event("next", 111, arrived=1))
        ready = windows.ready(now=1)
        self.assertEqual([w.end for w in ready], [110])
        with self.assertRaisesRegex(ValueError, "sealed"):
            windows.add(event("late", 105))
        self.assertEqual(windows.ready(now=10), [])
        self.assertEqual(len(windows.ready(now=11)), 1)

    def test_overlap_ack_waits_for_all_windows_and_buffers_are_bounded(self):
        windows = EventWindows(seconds=10, slide=5, max_events=1)
        windows.add(event(seconds=101))
        self.assertTrue(windows.full)
        with self.assertRaises(BufferError):
            windows.add(event("two"))
        ready = windows.ready(now=100)
        self.assertEqual([(w.start, w.end) for w in ready], [(95, 105), (100, 110)])
        self.assertEqual(windows.committed(ready[0]), [])
        self.assertEqual(windows.committed(ready[1]), ["one"])
        self.assertFalse(windows.full)

    def test_duplicate_message_content_is_checked(self):
        windows = EventWindows()
        self.assertTrue(windows.add(event()))
        self.assertFalse(windows.add(event()))
        with self.assertRaisesRegex(ValueError, "different content"):
            windows.add(event(seconds=102))

    def test_idle_deadline_extends_from_latest_arrival_even_for_old_event_time(self):
        windows = EventWindows(lateness=1)
        windows.add(event("first", 108, arrived=0))
        self.assertEqual(windows.windows[("V-100", 110)].deadline, 11)
        windows.add(event("delayed", 101, arrived=8))
        self.assertEqual(windows.windows[("V-100", 110)].deadline, 19)
        self.assertEqual(windows.ready(now=11), [])
        windows.add(event("tail", 109, arrived=18))
        self.assertEqual(windows.ready(now=19), [])
        self.assertEqual(len(windows.ready(now=29)), 1)

    def test_bad_messages_and_configuration_fail_before_buffering(self):
        for options in ({"seconds": 0}, {"seconds": 10, "slide": 3}, {"lateness": -1}, {"seconds": float("nan")}):
            with self.assertRaises(ValueError):
                EventWindows(**options)
        e = event()
        for payload in ({"speedKn": float("nan")}, {"confidence": 2}, {"speedKn": True}):
            with self.assertRaises(ValueError):
                StreamEvent.parse({"id": "bad", "timestamp": "2026-01-01T00:00:00Z",
                                   "source": "AIS", "subject": e.subject, "payload": payload})


class StreamingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "ontology" / "00", self.root / "ontology" / "00")
        self.harness = Harness(self.root, read_json(ROOT / "data" / "initial_graph.json"))
        self.processor = StreamProcessor(self.harness, self.root / "reports")

    def tearDown(self):
        self.processor.close(flush=False)
        self.temp.cleanup()

    def window(self, number=0, source="Radar", subject="V-100"):
        # Modern times keep the reference graph's initial state's chronology valid.
        start = 1900000000. + number * 10
        e = event(f"input-{number}-{source}-{subject}", start + 1, subject, source, time.perf_counter())
        return Window(subject, start, start + 10, time.perf_counter(), {e.id: e})

    def test_slow_hermit_does_not_block_commit_and_skips_unchanged_schema(self):
        entered, release = threading.Event(), threading.Event()
        original = self.processor.ontology.agent.validate_ontology

        def slow(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release reasoner")
            return original(*args)

        try:
            with patch.object(self.processor.ontology.agent, "validate_ontology", side_effect=slow) as validation:
                report, _ = self.processor._run(self.window(), time.perf_counter())
                self.assertTrue(entered.wait(1))
                self.assertFalse(release.is_set())
                self.assertEqual(report["status"], "COMMITTED")
                self.assertEqual(report["ontologyVersion"], "00")
                second, _ = self.processor._run(self.window(1), time.perf_counter())
                self.assertEqual(second["status"], "COMMITTED")
                release.set()
                self.processor.ontology.future.result(timeout=20)
                self.processor.ontology.poll()
                third, _ = self.processor._run(self.window(2), time.perf_counter())
                self.assertEqual(third["ontologyVersion"], "01")
                self.assertEqual(third["evolutionProposal"]["status"], "unchanged")
                self.assertEqual(validation.call_count, 1)
        finally:
            release.set()

    def test_multi_subject_sparse_updates_close_only_latest_state(self):
        for n in range(3):
            report, _ = self.processor._run(self.window(n), time.perf_counter())
            self.assertEqual(report["status"], "COMMITTED")
        other, _ = self.processor._run(self.window(3, subject="V-101"), time.perf_counter())
        self.assertEqual(other["status"], "COMMITTED")
        graph = self.harness.graph.document
        ids = [r["o"] for r in graph["relations"] if r["s"] == "V-100" and r["p"] == "hasState"]
        self.assertEqual(len(ids), 3)
        self.assertIsNotNone(graph["nodes"][ids[0]]["validTo"])
        self.assertIsNotNone(graph["nodes"][ids[1]]["validTo"])
        self.assertIsNone(graph["nodes"][ids[2]]["properties"]["validTo"])
        self.assertIsNone(graph["nodes"]["S-017-0"]["validTo"])

    def test_text_only_window_preserves_evidence_before_schema_publication(self):
        report, _ = self.processor._run(self.window(source="Text"), time.perf_counter())
        self.assertEqual(report["status"], "COMMITTED")
        self.assertEqual(len(self.harness.graph.document["evidence"]), 1)
        self.assertEqual(report["updatePlan"]["closeStates"], [])
        self.assertNotIn("deferred", report["updatePlan"]["textSummary"])
        self.assertEqual(self.harness.graph.document["evidence"][next(iter(self.harness.graph.document["evidence"]))]["derivationStatus"], "pending")
        self.processor.ontology.future.result(timeout=20)
        self.processor.ontology.poll()
        next_report, _ = self.processor._run(self.window(1, "Text"), time.perf_counter())
        self.assertEqual(next_report["status"], "COMMITTED")
        self.assertNotIn("deferred", next_report["updatePlan"]["textSummary"])

    def test_exact_window_replay_and_conflicting_replay(self):
        window = self.window()
        report, _ = self.processor._run(window, time.perf_counter())
        self.assertEqual(report["status"], "COMMITTED")
        before = deepcopy(self.harness.graph.document)
        again, _ = self.processor._run(window, time.perf_counter())
        self.assertTrue(again["idempotentReplay"])
        self.assertEqual(self.harness.graph.document, before)

    def test_backfill_failure_keeps_pending_and_retry_commits_on_same_writer(self):
        window = self.window(source="Text")
        report, _ = self.processor._run(window, time.perf_counter())
        self.processor.ontology.future.result(timeout=20)
        self.processor.ontology.poll()
        path = next(iter(self.processor.deferred.values()))
        before = self.harness.graph.snapshot()
        original = self.harness.execution_agent.execute
        with patch.object(self.harness.execution_agent, "execute", side_effect=lambda plan: original(plan, fail_after_operations=0)):
            with self.assertRaisesRegex(RuntimeError, "backfill execution failed"):
                self.processor._backfill(path, self.processor.ontology.published())
        self.assertEqual(self.harness.graph.document, before)
        self.assertEqual(read_json(path)["status"], "pending")
        # Idle scheduling dispatches through the graph writer, not the ontology worker.
        self.processor._schedule_backfill()
        self.processor.backfill[1].result(timeout=20)
        self.processor._poll_backfill()
        self.assertFalse(self.processor.deferred)
        self.assertEqual(self.processor.counts["backfilledWindows"], 1)
        self.assertEqual(read_json(path)["status"], "complete")
        window.events["extra"] = event("extra", window.start + 2, arrived=time.perf_counter())
        with self.assertRaisesRegex(ValueError, "different content"):
            self.processor._run(window, time.perf_counter())

    def test_metrics_include_waiting_and_failed_windows_are_not_acknowledged(self):
        window = self.window()
        e = next(iter(window.events.values()))
        e = StreamEvent(e.id, e.timestamp, e.source, e.subject, e.payload, time.perf_counter() - 2)
        window.events[e.id] = e
        _, latencies = self.processor._run(window, time.perf_counter())
        self.assertGreaterEqual(latencies[0], 2000)
        self.processor.windows.add(event("failure", 1900000051, arrived=time.perf_counter()))
        with patch.object(self.harness, "run_round", return_value={"roundId": "fail", "status": "REJECTED", "metricsMs": {}}):
            self.processor.tick(force=True)
            while not self.processor.jobs[0][1].done():
                time.sleep(.005)
            with self.assertRaises(RuntimeError):
                self.processor.tick()
        self.assertIn("failure", self.processor.windows.pending)
        self.assertFalse(self.processor.summary()["targetMet"])

    def test_legacy_schema_backfill_is_versioned_idempotent_and_does_not_change_state(self):
        from mvp.ontology import OntologyModel
        from mvp.text import TEXT_CLASSES, TEXT_RELATIONS, TEXT_DATA_PROPERTIES, TEXT_RULES
        old = deepcopy(self.processor.ontology.current.document)
        for section, keys in (("classes", TEXT_CLASSES), ("objectProperties", TEXT_RELATIONS),
                              ("dataProperties", TEXT_DATA_PROPERTIES), ("rules", TEXT_RULES)):
            for key in keys:
                old[section].pop(key, None)
        self.processor.ontology.current = OntologyModel(old)
        window = self.window(source="Text")
        report, _ = self.processor._run(window, time.perf_counter())
        self.assertTrue(report["updatePlan"]["textSummary"]["deferred"])
        evidence_id = next(iter(window.events))
        self.assertEqual(self.harness.graph.document["evidence"][evidence_id]["derivationStatus"], "pending")
        self.processor.ontology.future.result(timeout=20)
        self.processor.ontology.poll()
        state_before = deepcopy(self.harness.graph.document["nodes"]["S-017-0"])
        path = next(iter(self.processor.deferred.values()))
        result = self.processor._backfill(path, self.processor.ontology.published())
        self.assertEqual(result["status"], "COMMITTED")
        self.assertIn("-DERIVE-v01", result["updatePlan"]["planId"])
        self.assertEqual(result["updatePlan"]["closeStates"], [])
        self.assertFalse(any(r["p"] == "hasState" for r in result["updatePlan"]["assertRelations"]))
        self.assertEqual(self.harness.graph.document["nodes"]["S-017-0"], state_before)
        self.assertIn(evidence_id, self.harness.graph.document["nodes"])
        self.assertEqual(self.harness.graph.document["evidence"][evidence_id]["derivationStatus"], "complete")
        before = self.harness.graph.snapshot()
        replay = self.processor._backfill(path, self.processor.ontology.published())
        self.assertTrue(replay["executionResult"]["idempotentReplay"])
        self.assertEqual(self.harness.graph.document, before)

    def test_cross_window_r3_at_600_seconds_emits_once_and_snapshot_restores(self):
        from mvp.behavior import LowSpeedSegments
        # Publish R2/R3 first; the other tests exercise the asynchronous publication.
        first = self.window()
        first_event = next(iter(first.events.values()))
        first_event.payload.update(segmentDistanceNm=.001, sensorMetadata={"receiver": "shore-1"})
        report, _ = self.processor._run(first, time.perf_counter())
        registered = self.harness.graph.document["evidence"][first_event.id]
        self.assertEqual(registered["speedKn"], .8)
        self.assertEqual(registered["segmentDistanceNm"], .001)
        self.assertEqual(registered["sensorMetadata"], {"receiver": "shore-1"})
        self.processor.ontology.future.result(timeout=20)
        self.processor.ontology.poll()
        alerts = []
        for n in range(1, 63):
            window = self.window(n)
            result, _ = self.processor._run(window, time.perf_counter())
            self.assertEqual(result["status"], "COMMITTED")
            if "R3" in result["updatePlan"]["ruleHits"]:
                alerts.append((n, result))
        self.assertEqual([n for n, _ in alerts], [60])
        candidate = next(i for i in alerts[0][1]["updatePlan"]["createIndividuals"] if i["type"] == "SuspectedIllegalFishingActivity")
        self.assertEqual(candidate["properties"]["durationSeconds"], 600)
        self.assertEqual(candidate["properties"]["observationCount"], 61)
        endpoint = next(e for e in alerts[0][1]["deltaSemantics"]["evidence"] if e["id"] == first_event.id)
        self.assertEqual(endpoint, first_event.record())
        self.assertEqual({k: v for k, v in self.harness.graph.document["evidence"][first_event.id].items()
                          if k not in {"derivations", "derivationStatus"}}, first_event.record())
        snapshot = read_json(self.processor.behavior_path)
        restored = LowSpeedSegments(snapshot)
        raw = self.window(63).raw("A-03", True)
        segment = restored.feed(raw, self.processor.ontology.published())
        self.assertTrue(segment["alerted"])
        self.assertEqual(segment["durationSeconds"], 630)

    def test_failed_round_does_not_advance_behavior(self):
        before = deepcopy(self.processor.behavior.state)
        with patch.object(self.harness, "run_round", return_value={"roundId": "fail", "status": "REJECTED", "metricsMs": {}}):
            self.processor._run(self.window(), time.perf_counter())
        self.assertEqual(self.processor.behavior.state, before)

    def test_publication_during_perception_still_marks_pinned_old_version_pending(self):
        current = self.processor.ontology.published()
        window = self.window()
        delta = self.harness.semantic_agent.perceive(window.raw("A-03", True))
        proposal = self.harness.ontology_agent.propose(delta, current)
        validation, updated = self.harness.ontology_agent.validate_ontology(current, proposal, self.harness.graph.document)
        self.assertTrue(validation["consistent"])
        original = self.processor.ontology.request

        def publish_before_request(delta):
            self.processor.ontology.current = updated
            return original(delta)

        with patch.object(self.processor.ontology, "request", side_effect=publish_before_request):
            report, _ = self.processor._run(window, time.perf_counter())
        self.assertEqual(report["ontologyVersion"], "00")
        self.assertTrue(all(u["status"] == "pending" for u in report["updatePlan"]["derivationUpdates"]))
        self.assertEqual(len(self.processor.deferred), 1)


class ConsumerDrainTests(unittest.TestCase):
    def test_duration_stops_reading_but_drains_windows_jobs_and_acks(self):
        from unittest.mock import Mock
        from run_stream import consume
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            clock = [0.]
            processor = Mock()
            processor.windows = SimpleNamespace(windows={})
            processor.jobs = []
            processor.has_capacity = True
            processor.ingest.return_value = "event-1"
            processor.summary.return_value = {"targetMet": True, "pendingMessages": 0}
            broker = Mock()
            broker.read.return_value = ("1000-0", {"event": "{}"})
            phase = [0]

            def tick():
                phase[0] += 1
                if phase[0] == 1:
                    clock[0] = .5
                elif phase[0] == 2:
                    # Just before expiry: window is open and nothing can commit.
                    clock[0] = 2.
                elif phase[0] == 3:
                    processor.windows.windows.clear()
                    processor.jobs.append("writing")
                else:
                    processor.jobs.clear()
                    return ["event-1"]
                return []

            def ingest(*args, **kwargs):
                processor.windows.windows["open"] = True
                return "event-1"

            processor.tick.side_effect = tick
            processor.ingest.side_effect = ingest
            # Second read times out just as the finite input period expires.
            broker.read.side_effect = [broker.read.return_value, None]
            args = SimpleNamespace(redis_url="redis://localhost", stream="test", group="test", consumer="test",
                                   duration=1., dataset_dir=None, output_dir=root, window_seconds=10.,
                                   slide_seconds=2., lateness_seconds=1.)
            with patch("mvp.redis_stream.RedisStream", return_value=broker), \
                    patch("run_stream.create_processor", return_value=(processor, root / "graph.json")), \
                    patch("run_stream.time.perf_counter", side_effect=lambda: clock[0]), \
                    patch("run_stream.time.sleep"):
                self.assertEqual(consume(args), 0)
            self.assertEqual(broker.read.call_count, 2)
            self.assertEqual(processor.tick.call_count, 4)
            broker.ack.assert_called_once_with(["1000-0"])
            processor.close.assert_called_once_with(flush=False)
            self.assertFalse(processor.windows.windows)
            self.assertFalse(processor.jobs)
            self.assertTrue(read_json(root / "summary.json")["targetMet"])


class BehaviorTests(unittest.TestCase):
    def test_overlap_switch_idle_area_and_distance_accounting(self):
        from mvp.behavior import LowSpeedSegments
        from mvp.ontology import OntologyModel
        tracker = LowSpeedSegments(idle_seconds=30)
        ontology = OntologyModel.load(ROOT / "ontology/00/ontology.json")

        def raw(records, end, sensitive=True):
            from mvp.streaming import iso
            return {"vesselId": "V-100", "areaId": "A-03", "areaSensitive": sensitive,
                    "observations": records, "streamWindow": {"end": iso(end)}}

        points = [event(str(n), 1900000000 + n * 10).record() for n in range(4)]
        for point in points:
            point["segmentDistanceNm"] = .01
        first = tracker.feed(raw(points[:2], 1900000011), ontology)
        second = tracker.feed(raw(points[:3], 1900000021), ontology)
        self.assertEqual(first["sampleCount"], 2)
        self.assertEqual(second["sampleCount"], 3)
        self.assertAlmostEqual(second["distanceNm"], .02)
        fast = deepcopy(points[3]); fast["speedKn"] = 8
        self.assertIsNone(tracker.feed(raw([fast], 1900000031), ontology))
        later = event("new", 1900000040).record()
        self.assertEqual(tracker.feed(raw([later], 1900000041), ontology)["durationSeconds"], 0)
        self.assertIsNone(tracker.feed(raw([], 1900000080), ontology))
        outside = event("outside", 1900000090).record()
        self.assertIsNone(tracker.feed(raw([outside], 1900000091, False), ontology))


@unittest.skipUnless((ROOT / "jena/target/jena-store.jar").is_file(), "build jena/build.ps1 first")
class PersistentStreamTests(unittest.TestCase):
    def test_reuses_mcp_process_rolls_back_and_releases_database(self):
        from mvp.jena import JenaGraphStore
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copytree(ROOT / "ontology/00", root / "ontology/00")
            initial = read_json(ROOT / "data/initial_graph.json")
            harness = Harness(root, initial, dataset_dir=root / "dataset")
            processor = StreamProcessor(harness, root / "reports")
            try:
                e = event(seconds=1900000001, arrived=time.perf_counter())
                first = Window(e.subject, 1900000000, 1900000010, 0, {e.id: e})
                report, _ = processor._run(first, time.perf_counter())
                self.assertEqual(report["status"], "COMMITTED")
                client = harness.execution_agent.toolbox
                pid = client.process.pid
                before = harness.graph.snapshot()
                plan = deepcopy(report["updatePlan"])
                plan["planId"] += "-failure"
                result = client.execute_plan(plan, fail_after_operations=0)
                self.assertFalse(result["success"])
                self.assertEqual(harness.graph.document, before)
                self.assertEqual(client.process.pid, pid)
                self.assertEqual(client.call("queryState", {"vesselId": e.subject})["states"], [first.raw("A-03", True)["newStateId"]])
            finally:
                processor.close(flush=False)
            before = harness.graph.snapshot()  # close also drains successful background derivations.
            reopened = JenaGraphStore(initial, root / "dataset")
            self.assertEqual(reopened.document, before)


class RedisAdapterTests(unittest.TestCase):
    def test_pending_recovery_and_dead_letter_before_ack(self):
        from mvp.redis_stream import RedisStream
        from unittest.mock import Mock
        client = Mock()
        client.xreadgroup.side_effect = [
            [("events", [("100-0", {"event": "{}"})])], [("events", [])],
            [("events", [("200-0", {"event": "{}"})])],
        ]
        module = SimpleNamespace(Redis=SimpleNamespace(from_url=Mock(return_value=client)), ResponseError=RuntimeError)
        with patch.dict("sys.modules", {"redis": module}):
            broker = RedisStream("redis://localhost/0", "events")
            broker.ensure_group()
            self.assertEqual(broker.read()[0], "100-0")
            self.assertIsNone(broker.read())
            self.assertEqual(broker.read()[0], "200-0")
            self.assertEqual(client.xreadgroup.call_args_list[0].args[2], {"events": "0-0"})
            self.assertEqual(client.xreadgroup.call_args_list[1].args[2], {"events": "100-0"})
            self.assertEqual(client.xreadgroup.call_args_list[2].args[2], {"events": ">"})
            client.reset_mock()
            broker.reject("200-0", {"event": "bad"}, ValueError("invalid"))
            self.assertEqual([call[0] for call in client.method_calls], ["xadd", "xack"])
            broker.close()


if __name__ == "__main__":
    unittest.main()
