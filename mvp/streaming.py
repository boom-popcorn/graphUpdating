"""Event-time windows and bounded workers for incremental knowledge updates."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import threading
import time
import logging
from uuid import uuid4

from .ontology import OntologyAgent
from .text import TextPerceptionAgent, timestamp
from .io import read_json, write_json
from .behavior import LowSpeedSegments


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class StreamEvent:
    id: str
    timestamp: float
    source: str
    subject: str
    payload: dict
    arrived: float
    broker_arrived: float | None = None

    @classmethod
    def parse(cls, message, message_id=None, arrived=None, broker_timestamp=None):
        if not isinstance(message, dict):
            raise ValueError("message must be an object")
        for key in ("timestamp", "source", "subject"):
            if not isinstance(message.get(key), str) or not message[key].strip():
                raise ValueError(f"message requires {key}")
        source = message["source"]
        if source not in {"AIS", "Radar", "Text"}:
            raise ValueError("source must be AIS, Radar or Text")
        payload = deepcopy(message.get("payload"))
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        confidence = payload.get("confidence", .95)
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("confidence must be finite and in [0,1]")
        payload["confidence"] = confidence
        if source == "Text":
            if payload.get("source") not in TextPerceptionAgent.sources:
                raise ValueError("Text payload requires a supported text source")
            raw = payload.get("rawText")
            if not isinstance(raw, str) or not raw:
                raise ValueError("Text payload requires rawText")
            payload.setdefault("span", [0, len(raw)])
            TextPerceptionAgent._span(raw, payload["span"])
        else:
            for key in ("speedKn", "segmentDistanceNm"):
                if key in payload and (isinstance(payload[key], bool) or not isinstance(payload[key], (int, float))
                                       or not math.isfinite(payload[key]) or payload[key] < 0):
                    raise ValueError(f"{key} must be a nonnegative finite number")
        event_id = message.get("id", message_id)
        if not isinstance(event_id, str) or not event_id:
            raise ValueError("message requires id (or broker message ID)")
        received = time.perf_counter() if arrived is None else arrived
        broker_arrived = received - max(0., time.time() - broker_timestamp) if broker_timestamp is not None else None
        return cls(event_id, timestamp(message["timestamp"]).timestamp(), source,
                   message["subject"], payload, received, broker_arrived)

    def record(self):
        return {**self.payload, "id": self.id, "timestamp": iso(self.timestamp),
                "subject": self.subject,
                "source": self.payload["source"] if self.source == "Text" else self.source}


@dataclass
class Window:
    subject: str
    start: float
    end: float
    deadline: float
    events: dict = field(default_factory=dict)

    def raw(self, area, sensitive):
        records = sorted(self.events.values(), key=lambda e: (e.timestamp, e.id))
        # Bounds and subject identify a round independently of process lifetime.
        round_id = "W-" + digest([self.subject, self.start, self.end])[:24]
        return {"roundId": round_id, "vesselId": self.subject, "areaId": area,
                "areaSensitive": sensitive, "newStateId": "S-" + round_id,
                "streamWindow": {"start": iso(self.start), "end": iso(self.end)},
                "observations": [e.record() for e in records if e.source != "Text"],
                "texts": [e.record() for e in records if e.source == "Text"]}


class EventWindows:
    """Half-open [start,end), per-subject watermarks; idle timers close quiet sources.

    Late messages never mutate a sealed window. Admission is bounded so consumers
    can stop reading from the broker while the graph writer catches up.
    """

    def __init__(self, seconds=10., slide=None, lateness=0., max_events=10000, max_subjects=1000):
        slide = seconds if slide is None else slide
        if (not all(math.isfinite(x) for x in (seconds, slide, lateness)) or
                seconds <= 0 or slide <= 0 or slide > seconds or lateness < 0 or
                abs(seconds / slide - round(seconds / slide)) > 1e-8 or seconds / slide > 100):
            raise ValueError("window/slide must be positive, window a multiple of slide (<=100 overlaps), lateness >=0")
        if max_events <= 0 or max_subjects <= 0:
            raise ValueError("buffer limits must be positive")
        self.seconds, self.slide, self.lateness = seconds, slide, lateness
        self.max_events, self.max_subjects = max_events, max_subjects
        self.windows, self.watermarks, self.closed = {}, {}, {}
        self.pending = {}  # ID -> (event, number of windows still to commit)

    @property
    def full(self):
        return len(self.pending) >= self.max_events

    def add(self, event):
        if event.id in self.pending:
            previous = self.pending[event.id][0]
            if (previous.timestamp, previous.source, previous.subject, previous.payload) != (event.timestamp, event.source, event.subject, event.payload):
                raise ValueError("message ID reused with different content")
            return False
        if self.full:
            raise BufferError("stream buffer full")
        if event.subject not in self.watermarks and len(self.watermarks) >= self.max_subjects:
            raise ValueError("subject limit reached")
        last_start = math.floor(event.timestamp / self.slide) * self.slide
        starts = [last_start - n * self.slide for n in range(round(self.seconds / self.slide))]
        if any(start + self.seconds <= self.closed.get(event.subject, -math.inf) for start in starts):
            raise ValueError("late event targets a sealed window")
        watermark = self.watermarks.get(event.subject, -math.inf)
        self.watermarks[event.subject] = max(watermark, event.timestamp - self.lateness)
        self.pending[event.id] = [event, len(starts)]
        for start in starts:
            end = start + self.seconds
            key = (event.subject, end)
            # Event time controls membership; monotonic time controls idle flushing.
            deadline = event.arrived + self.seconds + self.lateness
            window = self.windows.setdefault(key, Window(event.subject, start, end, deadline))
            window.deadline = max(window.deadline, deadline)
            window.events[event.id] = event
        return True

    def ready(self, now=None, force=False, limit=None):
        now = time.perf_counter() if now is None else now
        result = []
        for key, window in sorted(self.windows.items(), key=lambda item: (item[0][1], item[0][0])):
            if limit is not None and len(result) >= limit:
                break
            if force or window.end <= self.watermarks[window.subject] or now >= window.deadline:
                result.append(self.windows.pop(key))
                self.closed[window.subject] = max(window.end, self.closed.get(window.subject, -math.inf))
        return result

    def committed(self, window):
        ids = []
        for event_id in window.events:
            self.pending[event_id][1] -= 1
            if self.pending[event_id][1] == 0:
                del self.pending[event_id]
                ids.append(event_id)
        return ids


class BackgroundOntology:
    """A single bounded background job, independent from the serialized graph writer."""

    def __init__(self, harness):
        self.harness = harness
        self.agent = OntologyAgent(harness.root / "ontology")
        self.current = self.agent.load_current()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ontology")
        self.lock = threading.Lock()
        self.future = None
        self.history = deque(maxlen=1000)
        self.requests = {}  # Merge newly observed capabilities while a check is busy.
        self.failed_signature = None

    def published(self):
        with self.lock:
            return self.current

    def request(self, delta):
        # Keep only the evidence needed to discover schema capabilities, not an unbounded backlog.
        with self.lock:
            for e in delta.get("evidence", []):
                if e.get("modality") == "text":
                    self.requests["text"] = deepcopy(e)
                    break
            self.requests["threat"] = self.requests.get("threat", False) or delta.get("enableThreatAssessment", False)
            merged = {**delta, "evidence": [self.requests["text"]] if "text" in self.requests else [],
                      "enableThreatAssessment": self.requests.get("threat", False)}
            proposal = self.agent.propose(merged, self.current)
            changes = {k: proposal[k] for k in ("newClasses", "newObjectProperties", "newDataProperties", "newRules")}
            signature = digest(changes)
            if not any(changes.values()):
                return {"status": "unchanged", "baseOntologyVersion": self.current.version}
            if self.future is None and signature != self.failed_signature:
                proposal["createdAt"] = delta["timestamp"]
                proposal["proposalId"] = "EP-" + signature[:16]
                graph = self.harness.graph.snapshot()
                self.future = self.pool.submit(self._evolve, self.current, proposal, graph, signature)
            return {"status": "pending" if signature != self.failed_signature else "failed",
                    "baseOntologyVersion": self.current.version, **changes}

    def _evolve(self, current, proposal, graph, signature):
        started = time.perf_counter()
        try:
            report, candidate = self.agent.validate_ontology(current, proposal, graph)
            if candidate is not None:
                self.agent.publish(candidate, report)
                with self.lock:
                    self.current = candidate
            else:
                with self.lock:
                    self.failed_signature = signature
            outcome = {"status": "published" if candidate else "rejected", "validation": report}
        except Exception as exc:
            with self.lock:
                self.failed_signature = signature
            outcome = {"status": "failed", "error": str(exc)}
        outcome["durationMs"] = (time.perf_counter() - started) * 1000
        with self.lock:
            self.history.append(outcome)

    def poll(self):
        with self.lock:
            if self.future is not None and self.future.done():
                self.future.result()
                self.future = None

    def close(self):
        self.pool.shutdown(wait=True)
        self.poll()


class StreamProcessor:
    def __init__(self, harness, output_dir: Path, window_seconds=10., slide=None,
                 lateness=0., max_events=10000, max_pending=8, area="A-03", sensitive=True,
                 behavior_idle_seconds=30., enable_threat=False):
        if max_pending <= 0:
            raise ValueError("max_pending must be positive")
        self.harness, self.output_dir = harness, output_dir
        if hasattr(harness.graph, "dataset_dir"):
            from .mcp_client import PersistentMCPClientToolbox
            harness.execution_agent.toolbox = PersistentMCPClientToolbox(harness.graph)
        self.windows = EventWindows(window_seconds, slide, lateness, max_events)
        self.ontology = BackgroundOntology(harness)
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="graph-update")
        self.jobs = deque()
        self.max_pending, self.area, self.sensitive = max_pending, area, sensitive
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir = harness.root / "stream_runtime"
        self.journal_dir = self.runtime_dir / "rounds"
        self.journal_dir.mkdir(parents=True, exist_ok=True)
        self.behavior_path = self.runtime_dir / "behavior.json"
        self.behavior = LowSpeedSegments(read_json(self.behavior_path) if self.behavior_path.exists() else {},
                                          behavior_idle_seconds)
        self.enable_threat = enable_threat
        self.backfill = None
        self.deferred = {}
        self.journal_lock = threading.Lock()
        for path in self.journal_dir.glob("*.json"):
            record = read_json(path)
            if record.get("status") in {"pending", "prepared"}:
                self.deferred[record["raw"]["roundId"]] = path
        self.latencies = deque(maxlen=100000)
        self.run_id = uuid4().hex
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.recent_messages = deque(maxlen=40)
        self._last_telemetry = 0.
        self._telemetry_state = "running"
        self._last_telemetry_warning = float("-inf")
        self._telemetry_write_failures = 0
        self.telemetry_context = {}
        self.first_committed = set()
        self.counts = {"received": 0, "accepted": 0, "rejected": 0, "committedWindows": 0, "failedWindows": 0,
                       "backfilledWindows": 0, "failedBackfills": 0}

    @property
    def has_capacity(self):
        return not self.windows.full and len(self.jobs) < self.max_pending

    def ingest(self, message, message_id=None, arrived=None, broker_timestamp=None):
        self.counts["received"] += 1
        event = StreamEvent.parse(message, message_id, arrived, broker_timestamp)
        if self.windows.add(event):
            self.counts["accepted"] += 1
            self.recent_messages.append({"id": event.id, "timestamp": iso(event.timestamp),
                "source": event.source, "subject": event.subject,
                "receivedAt": datetime.now(timezone.utc).isoformat()})
        return event.id

    def reject(self, message, error):
        self.counts["rejected"] += 1
        self._append("dead_letters.jsonl", {"message": message, "error": str(error)})

    def _append(self, filename, record):
        with (self.output_dir / filename).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()

    def _run(self, window, enqueued):
        started = time.perf_counter()
        raw = window.raw(self.area, self.sensitive)
        if self.enable_threat:
            raw["enableThreatAssessment"] = True
        raw["streamInputDigest"] = digest(raw)
        journal_path = self.journal_dir / (raw["roundId"] + ".json")
        plan_id = f"P-{raw['vesselId']}-{raw['roundId']}"
        previous = self.harness.graph.document.get("appliedPlans", {}).get(plan_id)
        if previous:
            if previous.get("streamInputDigest") != raw["streamInputDigest"]:
                raise ValueError("sealed window replay has different content; retain pending messages for recovery")
            report = {"roundId": raw["roundId"], "status": "COMMITTED", "idempotentReplay": True,
                      "executionResult": previous, "metricsMs": {"endToEnd": 0.}}
        else:
            before = deepcopy(self.behavior.state)
            if journal_path.exists():
                record = read_json(journal_path)
                if record["raw"]["streamInputDigest"] != raw["streamInputDigest"]:
                    raise ValueError("prepared window replay has different input")
                raw = record["raw"]
                subject = raw["vesselId"]
                recovered = record["behaviorAfter"].get(subject)
                if recovered and recovered["lastEventTs"] >= self.behavior.state.get(subject, {}).get("lastEventTs", float("-inf")):
                    self.behavior.state[subject] = deepcopy(recovered)
            else:
                raw["behaviorSegment"] = self.behavior.feed(raw, self.ontology.published())
                record = {"status": "prepared", "raw": raw, "behaviorAfter": deepcopy(self.behavior.state)}
                # Journal behavior and original input before committing the graph.
                write_json(journal_path, record)
            try:
                report = self.harness.run_round(raw, published_ontology=self.ontology.published(),
                                                evolution_callback=self.ontology.request)
                if report["status"] == "COMMITTED":
                    self._mark_behavior_alert(raw, report["updatePlan"])
                    write_json(self.behavior_path, self.behavior.state)
                    record["status"] = ("pending" if any(u["status"] == "pending" for u in
                                            report["updatePlan"].get("derivationUpdates", [])) else "complete")
                    record["delta"] = report["deltaSemantics"]
                    record["ontologyVersion"] = report["ontologyVersion"]
                    write_json(journal_path, record)
                    if record["status"] == "pending":
                        with self.journal_lock:
                            self.deferred[raw["roundId"]] = journal_path
                else:
                    self.behavior.state = before
            except BaseException:
                self.behavior.state = before
                raise
        finished = time.perf_counter()
        metrics = report["metricsMs"]
        metrics["queueWait"] = (started - enqueued) * 1000
        metrics["windowWaitMax"] = (enqueued - min(e.arrived for e in window.events.values())) * 1000
        latencies = [(finished - (e.broker_arrived if e.broker_arrived is not None else e.arrived)) * 1000
                     for e in window.events.values()]
        metrics["consumerReceiptToCommitMax"] = max((finished - e.arrived) * 1000 for e in window.events.values())
        metrics["arrivalToCommitMax"] = max(latencies)
        report["stream"] = {"subject": window.subject, "start": iso(window.start), "end": iso(window.end),
                            "messageCount": len(window.events), "messageIds": sorted(window.events),
                            "latencyDefinition": "Redis enqueue (when available) or simulator receipt to commit; includes window/queue waiting"}
        return report, latencies

    def _mark_behavior_alert(self, raw, plan):
        segment = raw.get("behaviorSegment")
        if segment and "R3" in plan.get("ruleHits", []):
            self.behavior.mark_alerted(raw["vesselId"], segment["id"])

    def _backfill(self, path, ontology):
        """Derive on the same writer; never recreate or close historical states."""
        ontology = self.ontology.published()
        record = read_json(path)
        raw = record["raw"]
        primary_id = f"P-{raw['vesselId']}-{raw['roundId']}"
        if primary_id not in self.harness.graph.document.get("appliedPlans", {}):
            return {"status": "awaiting-primary", "roundId": raw["roundId"], "attemptedVersion": ontology.version}
        delta = record.get("delta") or self.harness.semantic_agent.perceive(raw)
        proposal = self.ontology.request(delta)
        if proposal.get("status") in {"pending", "failed"}:
            return {"status": "awaiting-ontology", "roundId": raw["roundId"], "attemptedVersion": ontology.version}
        ontology = self.ontology.published()
        # Crash after primary commit but before its journal completion is recovered here.
        if record["status"] == "prepared":
            for subject, state in record["behaviorAfter"].items():
                if state.get("lastEventTs", float("-inf")) >= self.behavior.state.get(subject, {}).get("lastEventTs", float("-inf")):
                    self.behavior.state[subject] = state
            self._mark_behavior_alert(raw, self.harness.planning_agent.plan(delta, ontology, self.harness.graph.document))
            write_json(self.behavior_path, self.behavior.state)
        plan_id = primary_id + "-DERIVE-v" + ontology.version
        cached_path = self.runtime_dir / "plans" / (raw["roundId"] + "-v" + ontology.version + ".json")
        if cached_path.exists():
            plan = read_json(cached_path)
        else:
            plan = self.harness.planning_agent.plan(delta, ontology, self.harness.graph.document)
            if plan.get("textSummary", {}).get("deferred"):
                return {"status": "awaiting-ontology", "roundId": raw["roundId"], "attemptedVersion": ontology.version}
            state_ids = {i["id"] for i in plan["createIndividuals"] if ontology.is_subclass(i["type"], "State")}
            plan["planId"] = plan_id
            plan["closeStates"] = []
            plan["createIndividuals"] = [i for i in plan["createIndividuals"] if i["id"] not in state_ids]
            plan["assertTypes"] = [i for i in plan["assertTypes"] if i["id"] not in state_ids]
            plan["assertRelations"] = [r for r in plan["assertRelations"]
                                       if r["p"] != "hasState" and r["s"] not in state_ids and r["o"] not in state_ids]
            plan["derivationUpdates"] = [{"evidenceId": e["id"], "roundId": raw["roundId"],
                                           "status": "complete", "ontologyVersion": ontology.version}
                                          for e in delta["evidence"]]
            validation = self.harness.ontology_agent.validate_plan(plan, ontology, self.harness.graph.document, delta)
            if not validation["passed"]:
                raise ValueError(f"backfill plan rejected: {validation['suggestions']}")
            write_json(cached_path, plan)
        result = self.harness.execution_agent.execute(plan)
        if not result["success"]:
            raise RuntimeError(f"backfill execution failed: {result['failure']}")
        self._mark_behavior_alert(raw, plan)
        write_json(self.behavior_path, self.behavior.state)
        record.update(status="complete", derivedWithVersion=ontology.version, derivationPlanId=plan_id)
        write_json(path, record)
        return {"status": "COMMITTED", "roundId": raw["roundId"], "ontologyVersion": ontology.version,
                "updatePlan": plan, "executionResult": result}

    def _poll_backfill(self):
        if self.backfill is None or not self.backfill[1].done():
            return
        round_id, future = self.backfill
        self.backfill = None
        try:
            result = future.result()
            if result["status"] == "COMMITTED":
                self._append("backfills.jsonl", result)
                self.counts["backfilledWindows"] += 1
                with self.journal_lock:
                    self.deferred.pop(round_id, None)
            else:
                with self.journal_lock:
                    path = self.deferred.get(round_id)
                if path:
                    record = read_json(path)
                    record["lastAttemptVersion"] = result["attemptedVersion"]
                    write_json(path, record)
        except Exception as exc:
            self.counts["failedBackfills"] += 1
            self._append("backfills.jsonl", {"roundId": round_id, "status": "FAILED", "error": str(exc)})
            raise

    def _schedule_backfill(self):
        if self.jobs or self.backfill is not None:
            return
        ontology = self.ontology.published()
        with self.journal_lock:
            candidates = list(self.deferred.items())
        for round_id, path in candidates:
            record = read_json(path)
            if record.get("ontologyVersion") == ontology.version or record.get("lastAttemptVersion") == ontology.version:
                continue
            self.backfill = (round_id, self.writer.submit(self._backfill, path, ontology))
            break

    def tick(self, now=None, force=False):
        self.ontology.poll()
        self._poll_backfill()
        acknowledged = []
        while self.jobs and self.jobs[0][1].done():
            window, future = self.jobs.popleft()
            try:
                report, latencies = future.result()
            except Exception as exc:
                self.counts["failedWindows"] += 1
                self._append("rounds.jsonl", {"status": "FAILED", "error": str(exc),
                                               "messageIds": sorted(window.events)})
                raise
            self._append("rounds.jsonl", report)
            self._append("metrics.jsonl", {"roundId": report["roundId"], "status": report["status"],
                                           "runId": self.run_id,
                                           **report["stream"], "metricsMs": report["metricsMs"]})
            if report["status"] != "COMMITTED":
                self.counts["failedWindows"] += 1
                raise RuntimeError(f"stream window did not commit: {report['status']}")
            self.counts["committedWindows"] += 1
            for event_id, latency in zip(window.events, latencies):
                if event_id not in self.first_committed:
                    self.latencies.append(latency)
                    self.first_committed.add(event_id)
            completed_ids = self.windows.committed(window)
            self.first_committed.difference_update(completed_ids)
            acknowledged.extend(completed_ids)
        for window in self.windows.ready(now, force, self.max_pending - len(self.jobs)):
            enqueued = time.perf_counter()
            self.jobs.append((window, self.writer.submit(self._run, window, enqueued)))
        self._schedule_backfill()
        self.write_telemetry()
        return acknowledged

    def write_telemetry(self, force=False, state=None):
        """Atomic, bounded read-only UI snapshot; never expose observation payloads."""
        now = time.perf_counter()
        if not force and now - self._last_telemetry < 1.:
            return
        self._last_telemetry = now
        if state is not None:
            self._telemetry_state = state
        windows = [{"subject": w.subject, "start": iso(w.start), "end": iso(w.end),
                    "messageCount": len(w.events), "status": "collecting",
                    "watermark": iso(self.windows.watermarks[w.subject]),
                    "idleRemainingSeconds": max(0., w.deadline - now)}
                   for w in sorted(self.windows.windows.values(), key=lambda w: (w.end, w.subject))[-10:]]
        windows += [{"subject": w.subject, "start": iso(w.start), "end": iso(w.end),
                     "messageCount": len(w.events),
                     "status": "processing" if future.running() else "queued"}
                    for w, future in self.jobs if not future.done()]
        with self.ontology.lock:
            ontology = {"version": self.ontology.current.version,
                        "busy": self.ontology.future is not None and not self.ontology.future.done(),
                        "history": list(self.ontology.history)[-5:]}
        document = {
            "runId": self.run_id, "startedAt": self.started_at,
            "updatedAt": datetime.now(timezone.utc).isoformat(), "state": self._telemetry_state,
            "summary": {**self.summary(), **self.telemetry_context}, "recentMessages": list(self.recent_messages),
            "activeWindows": windows[-15:], "ontology": ontology,
            "configuration": {"windowSeconds": self.windows.seconds, "slideSeconds": self.windows.slide,
                              "latenessSeconds": self.windows.lateness},
            "telemetryWriteFailures": self._telemetry_write_failures,
        }
        try:
            write_json(self.output_dir / "telemetry.json", document)
        except OSError as exc:
            if not isinstance(exc, PermissionError) and getattr(exc, "winerror", None) not in {5, 32, 33}:
                raise
            self._telemetry_write_failures += 1
            if now - self._last_telemetry_warning >= 30:
                logging.getLogger(__name__).warning(
                    "Cannot replace telemetry.json while it is locked or access is denied; "
                    "keeping the previous UI snapshot and retrying on the next refresh: %s", exc)
                self._last_telemetry_warning = now

    def summary(self):
        values = sorted(self.latencies)
        p95 = values[max(0, math.ceil(.95 * len(values)) - 1)] if values else None
        return {**self.counts, "latencySamples": len(values), "p95ArrivalToCommitMs": p95,
                "targetMs": 10000, "targetMet": bool(values) and p95 <= 10000 and not self.counts["failedWindows"]
                and not self.counts["rejected"] and not self.windows.pending,
                "semanticDerivationComplete": not self.deferred and not self.counts["failedBackfills"],
                "deferredWindows": len(self.deferred),
                "pendingMessages": len(self.windows.pending), "backgroundOntology": list(self.ontology.history),
                "note": "last 100000 messages, arrival to first committed window; per-window maximums are in metrics.jsonl; Redis includes broker backlog and assumes synchronized clocks"}

    def close(self, flush=True):
        try:
            if flush:
                while self.windows.windows or self.jobs:
                    self.tick(force=True)
                    time.sleep(.005)
            # Let an already running writer finish, then drain derived work without
            # sealing/acknowledging open input windows when flush=False.
            for _, future in self.jobs:
                future.result()
            while True:
                future = self.ontology.future
                if future is not None:
                    future.result()
                self.ontology.poll()
                self._poll_backfill()
                if not self.jobs:
                    self._schedule_backfill()
                if self.backfill is None and self.ontology.future is None:
                    break
                if self.backfill is not None:
                    self.backfill[1].result()
        finally:
            self.writer.shutdown(wait=True)
            self.ontology.close()
            toolbox = self.harness.execution_agent.toolbox
            if hasattr(toolbox, "close"):
                toolbox.close()
            failed = self.counts["failedWindows"] or self.counts["failedBackfills"]
            self.write_telemetry(force=True, state="failed" if failed else
                                 "stopped" if self.windows.pending else "completed")
        return self.summary()
