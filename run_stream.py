"""Live paced simulator and Redis Streams consumer/producer."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import queue
import threading
import time

from mvp.harness import Harness
from mvp.io import read_json, write_json
from mvp.streaming import StreamProcessor

ROOT = Path(__file__).resolve().parent


def message(index, subjects=1):
    source = ("AIS", "Radar", "Text")[index % 3]
    payload = {"confidence": .95}
    if source == "Text":
        payload.update(source="PublicReport", rawText="举报：疑似非法捕捞，请核查该船。")
    else:
        payload.update(speedKn=.8, segmentDistanceNm=.001)
    return {"timestamp": datetime.now(timezone.utc).isoformat(), "source": source,
            "subject": f"V-{17 + (index // 3) % subjects:03d}", "payload": payload}


def create_processor(args):
    # Never publish into the repository's reference ontology.
    state = args.dataset_dir if args.dataset_dir else args.state_dir
    state.mkdir(parents=True, exist_ok=True)
    ontology = state / "ontology"
    if not (ontology / "00" / "ontology.json").exists():
        shutil.copytree(ROOT / "ontology" / "00", ontology / "00", dirs_exist_ok=True)
    checkpoint = state / "stream_graph.json"
    document = read_json(checkpoint) if args.dataset_dir is None and checkpoint.exists() else read_json(ROOT / "data" / "initial_graph.json")
    harness = Harness(state, document, dataset_dir=args.dataset_dir)
    processor = StreamProcessor(harness, args.output_dir, args.window_seconds, args.slide_seconds,
                           args.lateness_seconds, args.max_events, args.max_pending, args.area,
                           behavior_idle_seconds=args.behavior_idle_seconds,
                           enable_threat=args.enable_threat)
    processor.telemetry_context = {"transport": "redis-streams" if args.mode == "consume" else "paced-in-process",
                                   "storage": "jena-tdb2" if args.dataset_dir else "memory-with-checkpoint"}
    return processor, checkpoint


def simulate(args):
    processor, checkpoint = create_processor(args)
    started = time.perf_counter()
    inbox = queue.Queue(maxsize=args.max_events)
    stop, done = threading.Event(), threading.Event()
    generated = {"produced": 0, "dropped": 0}

    def generate():
        index = 0
        try:
            while not stop.is_set() and time.perf_counter() - started < args.duration:
                if time.perf_counter() < started + index / args.rate:
                    stop.wait(.001)
                    continue
                item = (message(index, args.subjects), f"sim-{time.time_ns()}-{index}", time.perf_counter())
                generated["produced"] += 1
                try:
                    inbox.put_nowait(item)
                except queue.Full:
                    generated["dropped"] += 1
                index += 1
        finally:
            done.set()

    producer = threading.Thread(target=generate, name="paced-sources", daemon=True)
    producer.start()
    failed = True
    try:
        while not done.is_set() or not inbox.empty() or processor.windows.windows or processor.jobs:
            processor.tick()
            if processor.has_capacity:
                try:
                    event, event_id, arrived = inbox.get_nowait()
                    try:
                        processor.ingest(event, event_id, arrived)
                    except ValueError as exc:
                        processor.reject(event, exc)
                    continue
                except queue.Empty:
                    pass
            time.sleep(.002)
        failed = False
    finally:
        stop.set()
        producer.join(timeout=2)
        processor.close(flush=False)
        processor.harness.graph.save(checkpoint)
        summary = processor.summary()
        summary.update(transport="paced-in-process", requestedRate=args.rate, **generated,
                       generationDurationSeconds=args.duration, subjects=args.subjects,
                       windowSeconds=args.window_seconds, slideSeconds=args.slide_seconds or args.window_seconds,
                       storage="jena-tdb2" if args.dataset_dir else "memory-with-checkpoint",
                       completion="failed" if failed else "drained")
        summary["targetMet"] = summary["targetMet"] and not generated["dropped"] and not failed
        write_json(args.output_dir / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["targetMet"] else 2


def consume(args):
    from mvp.redis_stream import RedisStream
    broker = RedisStream(args.redis_url, args.stream, args.group, args.consumer)
    broker.ensure_group()
    processor, checkpoint = create_processor(args)
    mappings = {}
    started = time.perf_counter()
    completion = "failed"
    print(json.dumps({"status": "READY", "stream": args.stream, "consumer": args.consumer}), flush=True)
    try:
        while True:
            receiving = args.duration <= 0 or time.perf_counter() - started < args.duration
            if not receiving and not processor.windows.windows and not processor.jobs:
                break
            acknowledged = processor.tick()
            if acknowledged:
                # Memory mode persists the commit before XACK, too.
                if args.dataset_dir is None:
                    processor.harness.graph.save(checkpoint)
                for event_id in acknowledged:
                    broker.ack(sorted(mappings.pop(event_id, set())))
            if not receiving:
                # Drain accepted messages at their natural deadlines. Reading new
                # input here could extend a finite consumer indefinitely.
                time.sleep(.01)
                continue
            if not processor.has_capacity:
                time.sleep(.01)
                continue
            entry = broker.read()
            if entry is None:
                continue
            entry_id, fields = entry
            try:
                event = json.loads(fields["event"])
                event_id = processor.ingest(event, entry_id, broker_timestamp=int(entry_id.split("-")[0]) / 1000)
                mappings.setdefault(event_id, set()).add(entry_id)
            except (ValueError, TypeError, KeyError) as exc:
                processor.reject({"brokerId": entry_id, "fields": fields}, exc)
                broker.reject(entry_id, fields, exc)
        completion = "duration-elapsed"
    except KeyboardInterrupt:
        completion = "interrupted"
    finally:
        # Finite runs have naturally drained. An interrupt/failure leaves open
        # windows unacknowledged; never force partial commits on shutdown.
        processor.close(flush=False)
        processor.harness.graph.save(checkpoint)
        summary = processor.summary()
        summary.update(transport="redis-streams", stream=args.stream, group=args.group, consumer=args.consumer,
                       storage="jena-tdb2" if args.dataset_dir else "memory-with-checkpoint",
                       completion=completion, elapsedSeconds=time.perf_counter() - started,
                       windowSeconds=args.window_seconds, slideSeconds=args.slide_seconds or args.window_seconds,
                       latenessSeconds=args.lateness_seconds)
        summary["targetMet"] = summary["targetMet"] and completion != "failed"
        write_json(args.output_dir / "summary.json", summary)
        broker.close()
    return 0


def produce(args):
    from mvp.redis_stream import RedisStream
    broker = RedisStream(args.redis_url, args.stream, args.group, args.consumer)
    started, count = time.perf_counter(), 0
    try:
        while time.perf_counter() - started < args.duration:
            if time.perf_counter() >= started + count / args.rate:
                broker.publish(message(count, args.subjects))
                count += 1
            else:
                time.sleep(.001)
    finally:
        broker.close()
    print(json.dumps({"published": count, "durationSeconds": args.duration, "rate": args.rate}))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("simulate", "consume", "produce"))
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    parser.add_argument("--stream", default="maritime:events")
    parser.add_argument("--group", default="kg-update")
    parser.add_argument("--consumer", default="local-1")
    parser.add_argument("--duration", type=float, default=None, help="seconds; consumer default runs until Ctrl+C")
    parser.add_argument("--rate", type=float, default=20., help="total messages per second across subjects")
    parser.add_argument("--subjects", type=int, default=1)
    parser.add_argument("--window-seconds", type=float, default=10.)
    parser.add_argument("--slide-seconds", type=float, default=None, help="defaults to window length; smaller enables overlap")
    parser.add_argument("--lateness-seconds", type=float, default=1.)
    parser.add_argument("--behavior-idle-seconds", type=float, default=30., help="reset a low-speed segment after this observation gap")
    parser.add_argument("--enable-threat", action="store_true", help="derive R7-R9 from supplied annotations and text")
    parser.add_argument("--max-events", type=int, default=10000)
    parser.add_argument("--max-pending", type=int, default=8)
    parser.add_argument("--area", default="A-03")
    parser.add_argument("--dataset-dir", type=Path, help="Jena dataset (optionally via MARITIME_FUSEKI_URL)")
    parser.add_argument("--state-dir", type=Path, default=ROOT / "storage" / "stream-local")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports" / "stream-local")
    args = parser.parse_args()
    if args.duration is None:
        args.duration = 0 if args.mode == "consume" else 30.
    if args.rate <= 0 or args.subjects <= 0 or (args.mode != "consume" and args.duration <= 0):
        parser.error("rate/subjects/duration must be positive (consumer duration=0 means continuous)")
    raise SystemExit({"simulate": simulate, "consume": consume, "produce": produce}[args.mode](args))


if __name__ == "__main__":
    main()
