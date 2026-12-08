from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

from .harness import Harness
from .io import read_json, with_text_input


ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = ROOT / "web"
LOCK = threading.RLock()
CURRENT: dict[str, Any] = {"harness": None, "report": None, "temp": None}


def evolution_service():
    from .evolution import EvolutionService
    configured = Path(os.environ.get("MARITIME_EVOLUTION_DIR", "storage/evolution-review"))
    return EvolutionService(configured if configured.is_absolute() else ROOT / configured, ROOT)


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


def _run(mode: str = "standard", include_text: bool = True, scenario_name: str = "narrative") -> dict[str, Any]:
    with LOCK:
        temp = tempfile.TemporaryDirectory(prefix="maritime_demo_ui_")
        try:
            working = Path(temp.name)
            (working / "ontology").mkdir()
            shutil.copytree(ROOT / "ontology" / "00", working / "ontology" / "00")
            graph = read_json(ROOT / "data" / "initial_graph.json")
            dataset = os.environ.get("MARITIME_DATASET_DIR")
            dataset_dir = Path(dataset).resolve() if dataset else None
            if dataset_dir is not None and (dataset_dir / "ontology" / "00").is_dir():
                from run_demo import export_ontology
                export_ontology(dataset_dir / "ontology", working / "ontology")
            harness = Harness(working, graph, dataset_dir=dataset_dir)
            initial_graph = harness.graph.snapshot()
            scenario = read_json(ROOT / "data" / "observations_R001.json")
            if scenario_name not in {"narrative", "disguised", "insufficient"}:
                raise ValueError("unsupported scenario")
            if scenario_name != "narrative":
                scenario = read_json(ROOT / "data" / f"observations_{scenario_name}.json")
                if not include_text:
                    scenario.pop("texts", None)
            elif include_text:
                scenario = with_text_input(scenario, ROOT / "data" / "texts_R001.json")
            report = harness.run_round(scenario, demo_mode=mode)
            report["storage"] = {"backend": "jena-tdb2" if dataset_dir else "memory",
                                 "transport": "mcp-stdio" if dataset_dir else "local",
                                 "fusekiUrl": getattr(harness.graph, "fuseki_url", None) or None}
            if dataset_dir is not None:
                from run_demo import export_ontology
                export_ontology(working / "ontology", dataset_dir / "ontology")
        except Exception:
            temp.cleanup()
            raise
        old_temp = CURRENT.get("temp")
        CURRENT["harness"] = harness
        CURRENT["report"] = report
        CURRENT["temp"] = temp
        if old_temp:
            old_temp.cleanup()
        return {
            "report": report,
            "graph": harness.graph.snapshot(),
            "initialGraph": initial_graph,
            "mode": mode,
        }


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
        if path in {"/", "/index.html"}:
            page = (WEB_ROOT / "index.html").read_bytes()
            self._send(200, page, "text/html; charset=utf-8")
            return
        assets = {"/stream.css": ("stream.css", "text/css; charset=utf-8"),
                  "/ontology-proposals": ("evolution.html", "text/html; charset=utf-8"),
                  "/evolution.js": ("evolution.js", "text/javascript; charset=utf-8"),
                  "/stream.js": ("stream.js", "text/javascript; charset=utf-8"),
                  "/guide-stream.png": ("guide-stream.png", "image/png"),
                  "/guide-playback.png": ("guide-playback.png", "image/png"),
                  "/guide": ("操作指南.html", "text/html; charset=utf-8")}
        if path in assets:
            filename, content_type = assets[path]
            self._send(200, (WEB_ROOT / filename).read_bytes(), content_type)
            return
        if path == "/api/stream-metrics":
            self._json(200, stream_metrics())
            return
        if path == "/api/evolution":
            try:
                self._json(200, evolution_service().list())
            except Exception as exc:
                self._json(500, {"error": str(exc)})
            return
        if path == "/api/health":
            jar = ROOT / "hermit" / "target" / "hermit-validator.jar"
            self._json(200, {"ok": jar.is_file(), "reasoner": "HermiT" if jar.is_file() else None})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            if path == "/api/evolution/propose":
                from .evolution import CompatibleModel, FixtureModel
                body = self._read_body()
                provider_name = body.get("provider", "fixture")
                if provider_name not in {"fixture", "model"}:
                    raise ValueError("provider must be fixture or model")
                conflict = body.get("conflict", False)
                if not isinstance(conflict, bool):
                    raise ValueError("conflict must be boolean")
                provider = CompatibleModel() if provider_name == "model" else FixtureModel(body.get("scenario", "communication"), conflict)
                graph = read_json(ROOT / "data" / "initial_graph.json")
                # Demonstration assertion deliberately conflicts with State/Env disjointness.
                if provider_name == "fixture" and conflict:
                    graph.setdefault("relations", []).append({"s": "V-017", "p": "invalidAreaLink", "o": "A-03"})
                delta = body.get("deltaSemantics", {"scenario": body.get("scenario", "communication")})
                if not isinstance(delta, dict):
                    raise ValueError("deltaSemantics must be an object")
                self._json(200, evolution_service().submit(delta, graph, provider, body.get("maxAttempts", 3)))
                return
            if path == "/api/evolution/review":
                body = self._read_body()
                self._json(200, evolution_service().review(body.get("id"), body.get("status"),
                           body.get("reviewer"), body.get("reason"), body.get("document")))
                return
            if path == "/api/run":
                body = self._read_body()
                mode = body.get("mode", "standard")
                include_text = body.get("includeText", True)
                if not isinstance(include_text, bool):
                    raise ValueError("includeText must be a boolean")
                if not isinstance(mode, str):
                    raise ValueError("mode must be a string")
                if mode not in {"standard", "ontology_conflict", "plan_rejected", "execution_rollback"}:
                    self._json(400, {"error": "unsupported demo mode"})
                    return
                scenario_name = body.get("scenario", "narrative")
                if scenario_name not in ("narrative", "disguised", "insufficient"):
                    raise ValueError("unsupported scenario")
                self._json(200, _run(mode, include_text, scenario_name))
                return
            if path == "/api/ontology-review":
                body = self._read_body()
                with LOCK:
                    harness = CURRENT.get("harness")
                    if harness is None:
                        self._json(409, {"error": "run a case before ontology review"})
                        return
                    result = harness.ontology_agent.record_expert_review(
                        body.get("version"), body.get("status"), body.get("reviewer"), body.get("reason"))
                    CURRENT["report"]["ontologyValidation"]["expertReview"] = result
                    if hasattr(harness.graph, "dataset_dir"):
                        from run_demo import export_ontology
                        export_ontology(harness.root / "ontology", harness.graph.dataset_dir / "ontology")
                    self._json(200, result)
                return
            if path == "/api/review":
                body = self._read_body()
                for field in ("eventId", "status", "reason"):
                    if field in body and not isinstance(body[field], str):
                        raise ValueError(f"{field} must be a string")
                with LOCK:
                    harness = CURRENT.get("harness")
                    if harness is None:
                        self._json(409, {"error": "run the case before reviewing its event"})
                        return
                    result = harness.execution_agent.record_review(
                        body.get("eventId", "E-017"),
                        body.get("status", "confirmed"),
                        body.get("reason", "reviewed in presentation demo"),
                    )
                    self._json(200, {"review": result, "graph": harness.graph.document})
                return
            self._json(404, {"error": "not found"})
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

