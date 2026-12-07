"""Reproducible produce/consume benchmark against a real Redis Streams server.

Uses a new stream, consumer group, dataset and report directory on every run.
It does not install/start Redis or touch existing streams/datasets.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from mvp.io import read_json, write_json
from mvp.redis_stream import RedisStream

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--rate", type=float, default=30)
    parser.add_argument("--subjects", type=int, default=3)
    parser.add_argument("--window-seconds", type=float, default=10)
    parser.add_argument("--slide-seconds", type=float, default=2)
    parser.add_argument("--lateness-seconds", type=float, default=1)
    parser.add_argument("--max-events", type=int, default=10000)
    parser.add_argument("--max-pending", type=int, default=8)
    parser.add_argument("--label", default=None, help="optional fresh directory name, must not already exist")
    args = parser.parse_args()
    name = args.label or ("redis-" + time.strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    if Path(name).name != name or name in {".", ".."}:
        parser.error("label must be a directory name")
    report_dir, dataset = ROOT / "reports" / name, ROOT / "storage" / name
    if report_dir.exists() or dataset.exists():
        parser.error("benchmark output/dataset already exists; use a new label")
    broker = RedisStream(args.redis_url, "benchmark:" + name, group="benchmark", consumer="bench-1")
    broker.ensure_group()
    info = broker.client.info("server")
    report_dir.mkdir(parents=True)
    environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    consumer = None
    try:
        with (report_dir / "consumer.log").open("w", encoding="utf-8") as log:
            consumer_seconds = args.duration + 2 * args.window_seconds + args.lateness_seconds + 8
            consumer = subprocess.Popen([sys.executable, str(ROOT / "run_stream.py"), "consume",
                "--redis-url", args.redis_url, "--stream", broker.stream, "--group", broker.group,
                "--consumer", broker.consumer, "--duration", str(consumer_seconds),
                "--window-seconds", str(args.window_seconds), "--slide-seconds", str(args.slide_seconds),
                "--lateness-seconds", str(args.lateness_seconds), "--max-events", str(args.max_events),
                "--max-pending", str(args.max_pending), "--dataset-dir", str(dataset),
                "--output-dir", str(report_dir)], cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if consumer.poll() is not None:
                    raise RuntimeError("consumer failed to start; see consumer.log")
                if '"READY"' in (report_dir / "consumer.log").read_text(encoding="utf-8"):
                    break
                time.sleep(.05)
            else:
                raise TimeoutError("consumer startup timed out")
            producer = subprocess.run([sys.executable, str(ROOT / "run_stream.py"), "produce",
                "--redis-url", args.redis_url, "--stream", broker.stream, "--duration", str(args.duration),
                "--rate", str(args.rate), "--subjects", str(args.subjects)], cwd=ROOT, env=environment,
                capture_output=True, text=True, encoding="utf-8", timeout=args.duration + 30)
            (report_dir / "producer.log").write_text(producer.stdout + producer.stderr, encoding="utf-8")
            producer.check_returncode()
            produced = json.loads(producer.stdout)["published"]
            consumer.wait(timeout=consumer_seconds + 30)
            if consumer.returncode:
                raise RuntimeError("consumer failed; see consumer.log")
        summary = read_json(report_dir / "summary.json")
        summary.update(redisVersion=info["redis_version"], producerDurationSeconds=args.duration,
                       requestedRate=args.rate, subjects=args.subjects, produced=produced,
                       brokerPending=broker.client.xpending(broker.stream, broker.group)["pending"],
                       brokerEntries=broker.client.xlen(broker.stream),
                       brokerDeadLetters=broker.client.xlen(broker.stream + ":dead"))
        summary["targetMet"] = (summary["targetMet"] and summary["received"] == produced
                                and summary["brokerPending"] == 0 and summary["brokerDeadLetters"] == 0)
        write_json(report_dir / "summary.json", summary)
        print(json.dumps({"report": str(report_dir), **summary}, ensure_ascii=False, indent=2))
        return 0 if summary["targetMet"] else 2
    finally:
        if consumer is not None and consumer.poll() is None:
            consumer.terminate()
            consumer.wait(timeout=15)
        broker.close()


if __name__ == "__main__":
    raise SystemExit(main())
