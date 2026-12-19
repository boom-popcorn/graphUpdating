from __future__ import annotations

import json
import re
import os
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from typing import Any

from .io import read_json


ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "web"
from .run_jobs import RunJobs, JobConflict
JOBS = RunJobs(ROOT)


def tail_jsonl(path: Path, count: int = 20, max_bytes: int = 256 * 1024) -> list[dict]:
    """Bound reads on large logs; ignore an unfinished trailing JSONL write."""
    if not path.is_file():
        return []
    with path.open("rb") as stream:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(max(0, size - max_bytes))
        data = stream.read(max_bytes)
    if size > max_bytes:
        data = data.partition(b"\n")[2]
    lines = data.split(b"\n")[:-1]  # only complete newline-terminated records
    result = []
    for line in reversed(lines):
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                result.append(value)
        except (ValueError, UnicodeDecodeError):
            continue
        if len(result) >= count:
            break
    return list(reversed(result))


def stream_metrics() -> dict:
    configured = Path(os.environ.get("MARITIME_STREAM_OUTPUT", "reports/stream-local"))
    output = configured if configured.is_absolute() else ROOT / configured
    warnings = []

    def optional_json(name):
        path = output / name
        if not path.is_file():
            return {}
        try:
            value = read_json(path)
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, UnicodeDecodeError):
            warnings.append(f"{name} 暂不可读，等待下次刷新")
            return {}

    telemetry = optional_json("telemetry.json")
    summary = optional_json("summary.json")
    live = telemetry.get("state") == "running"
    if telemetry:
        # Runtime counters belong to the current run; never mix an old final
        # summary with a newly running process in the same configured directory.
        final_summary = summary
        summary = telemetry.get("summary", {})
        # A final CLI summary can enrich the runtime counters (transport/broker
        # checks), provided it was produced after this run started.
        try:
            final_is_current = ((output / "summary.json").stat().st_mtime >=
                                datetime.fromisoformat(telemetry["startedAt"]).timestamp())
        except (OSError, ValueError, KeyError, TypeError):
            final_is_current = False
        if not live and final_is_current:
            summary = {**summary, **final_summary}
    updated_at = telemetry.get("updatedAt")
    age = None
    if updated_at:
        try:
            age = max(0., (datetime.now(timezone.utc) - datetime.fromisoformat(updated_at)).total_seconds())
        except (ValueError, TypeError):
            warnings.append("运行状态时间无效")
    status = ("stale" if age is None or age > 5 else "running") if live else (
        telemetry.get("state", "archived") if summary else "empty")
    try:
        windows = tail_jsonl(output / "metrics.jsonl")
        if telemetry.get("runId"):
            windows = [w for w in windows if w.get("runId") == telemetry["runId"]]
    except OSError:
        windows = []
        warnings.append("窗口指标暂不可读")
    dictionary = telemetry.get("ontology", {})
    if not dictionary:
        history = summary.get("backgroundOntology", [])[-5:]
        dictionary = {"history": history, "busy": False,
                      "version": next((h.get("validation", {}).get("ontologyVersion")
                                       for h in reversed(history) if h.get("status") == "published"), None)}
    configuration = telemetry.get("configuration") or {key: summary[key] for key in
                     ("windowSeconds", "slideSeconds", "latenessSeconds") if key in summary}
    return {"summary": summary, "recentWindows": windows,
            "recentMessages": telemetry.get("recentMessages", []),
            "activeWindows": telemetry.get("activeWindows", []),
            "ontology": dictionary, "configuration": configuration,
            "session": {"status": status, "runId": telemetry.get("runId"),
                        "outputDir": str(output.resolve()), "updatedAt": updated_at,
                        "ageSeconds": age, "warnings": warnings,
                        "historical": status in {"archived", "completed", "stopped", "failed"}}}


class Handler(BaseHTTPRequestHandler):
    server_version = "MaritimeKnowledgeDemo/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        print("[demo] " + format % args)

    def _send(self, status: int, payload: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, status: int, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, payload, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == '/api/cases':
            self._json(200, JOBS.cases()); return
        if path == '/api/runs/current':
            self._json(200, JOBS.current()); return
        if path == '/api/runs':
            from .hermes_view import list_runs
            self._json(200, list_runs(ROOT)); return
        match = re.fullmatch(r'/api/runs/([^/]+)(?:/(events|business|lanes))?', path)
        if match:
            from .hermes_view import run_path, read_run
            from .run_events import read_events
            try:
                run_id, resource = match.groups()
                directory = run_path(ROOT, run_id)
                if not directory.is_dir(): raise FileNotFoundError('运行不存在')
                if resource == 'events':
                    query = parse_qs(urlparse(self.path).query)
                    after = max(0, int(query.get('after', ['0'])[0]))
                    limit = max(1, min(200, int(query.get('limit', ['200'])[0])))
                    value = read_events(directory, after, limit)
                elif resource == 'lanes':
                    from .dual_lane import state
                    value = state(directory, ROOT)
                elif resource == 'business':
                    from .business_view import from_directory
                    value = from_directory(directory, ROOT)
                else:
                    value = read_run(ROOT, run_id)
                self._json(200, value)
            except FileNotFoundError as exc:
                self._json(404, {'error': str(exc)})
            except (ValueError, OSError) as exc:
                self._json(400, {'error': str(exc)})
            return
        if path in {"/", "/index.html"}:
            page = (WEB_ROOT / "index.html").read_bytes()
            self._send(200, page, "text/html; charset=utf-8")
            return
        assets = {"/stream.css": ("stream.css", "text/css; charset=utf-8"),
                  "/playback.js": ("playback.js", "text/javascript; charset=utf-8"),
                  "/playback.css": ("playback.css", "text/css; charset=utf-8"),
                  "/hermes.css": ("hermes.css", "text/css; charset=utf-8"),
                  "/hermes.js": ("hermes.js", "text/javascript; charset=utf-8"),
                  "/observer.js": ("observer.js", "text/javascript; charset=utf-8"),
                  "/narrative-case.json": ("narrative-case.json", "application/json; charset=utf-8"),
                  "/stream.js": ("stream.js", "text/javascript; charset=utf-8"),
                  "/guide-stream.png": ("guide-stream.png", "image/png"),
                  "/guide-playback.png": ("guide-playback.png", "image/png"),
                  "/guide": ("操作指南.html", "text/html; charset=utf-8")}
        if path in assets:
            filename, content_type = assets[path]
            self._send(200, (WEB_ROOT / filename).read_bytes(), content_type)
            return
        if path in {"/api/hermes/runs", "/api/hermes/run"}:
            from .hermes_view import list_runs, read_run
            try:
                query = parse_qs(urlparse(self.path).query)
                value = list_runs(ROOT) if path.endswith('/runs') else read_run(ROOT, query.get('id', [''])[0])
                self._json(200, value)
            except FileNotFoundError as exc:
                self._json(404, {"error": str(exc)})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except OSError:
                self._json(500, {"error": "本地产物暂不可读"})
            return
        if path == "/api/stream-metrics":
            self._json(200, stream_metrics())
            return
        if path == "/api/health":
            jar = ROOT / "hermit" / "target" / "hermit-validator.jar"
            self._json(200, {"ok": jar.is_file(), "reasoner": "HermiT" if jar.is_file() else None})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            # Local web commands cannot be triggered from a foreign web origin.
            origin = self.headers.get('Origin')
            if origin and origin != 'http://' + self.headers.get('Host', ''):
                self._json(403, {'error': '不接受外部网页发起的操作'}); return
            if path in {'/api/run', '/api/runs'}:
                self._json(202, JOBS.start(self._read_body())); return
            match = re.fullmatch(r'/api/runs/([^/]+)/review', path)
            if match:
                self._json(202, JOBS.review(match.group(1), self._read_body())); return
            self._json(404, {"error": "not found"})
        except JobConflict as exc:
            self._json(409, {'error': str(exc)})
        except (ValueError, UnicodeDecodeError) as exc:
            self._json(400, {"error": str(exc), "type": type(exc).__name__})
        except Exception as exc:
            traceback.print_exc()
            self._json(500, {"error": str(exc), "type": type(exc).__name__})

    def _read_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if not 0 <= length <= 1024 * 1024:
            raise ValueError("request body must be at most 1 MiB")
        body = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(body, dict):
            raise ValueError("request body must be a JSON object")
        return body


def main() -> None:
    port = int(os.environ.get("MARITIME_DEMO_PORT", "8765"))
    address = ("127.0.0.1", port)
    print(f"Maritime knowledge graph demo: http://{address[0]}:{address[1]}")
    ThreadingHTTPServer(address, Handler).serve_forever()


if __name__ == "__main__":
    main()

