"""MCP subprocess client; no direct import/call of the server's tool implementation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Timer

from .graph import ToolExecutionError


class MCPClientToolbox:
    def __init__(self, graph, evolution_dir=None):
        self.graph = graph
        self.evolution_dir = evolution_dir
        self.audit = []

    def _server_command(self, keep_open=False):
        command = [sys.executable, "-m", "mvp.mcp_server", "--dataset-dir", str(self.graph.dataset_dir)]
        if keep_open:
            command.append("--keep-open")
        if self.evolution_dir is not None:
            command.extend(["--evolution-dir", str(self.evolution_dir)])
        return command

    def call(self, name, arguments):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "maritime-executor", "version": "1.0.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        ]
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(self._server_command(),
                                       cwd=str(Path(__file__).resolve().parents[1]), stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8",
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            timer = Timer(120, process.kill)
            timer.daemon = True
            timer.start()
            def send(message):
                process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                process.stdin.flush()
            def receive(expected_id):
                while True:
                    line = process.stdout.readline()
                    if not line:
                        errors.seek(0)
                        raise ToolExecutionError("MCP server exited: " + errors.read().decode("utf-8", "replace")[-3000:])
                    response = json.loads(line)
                    if response.get("id") == expected_id:
                        return response
            try:
                send(messages[0])
                init = receive(1)
                if init.get("result", {}).get("protocolVersion") != "2024-11-05":
                    raise ToolExecutionError("MCP initialization failed")
                send(messages[1])
                send(messages[2])
                response = receive(2)
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                timer.cancel()
                process.stdout.close()
        if "error" in response:
            raise ToolExecutionError(response["error"]["message"])
        payload = response.get("result", {})
        if payload.get("isError") or not payload.get("content"):
            raise ToolExecutionError(str(payload))
        return json.loads(payload["content"][0]["text"])

    def execute_plan(self, plan, fail_after_operations=None):
        self.audit = []
        try:
            result = self.call("executePlan", {"plan": plan, "failAfterOperations": fail_after_operations})
            self.audit = result["audit"]
            return result["execution"]
        finally:
            self.graph.refresh()


    def record_review(self, event_id, status, reason, ontology):
        if ontology is None:
            raise ValueError("an ontology model is required for event review")
        try:
            return self.call("recordReview", {"eventId": event_id, "status": status, "reason": reason,
                                               "ontology": ontology.document})
        finally:
            self.graph.refresh()

class PersistentMCPClientToolbox(MCPClientToolbox):
    """One stdio session and Java owner for the streaming process lifetime.

    The server returns the transaction's snapshot, avoiding a second Java process
    trying to open its locked TDB2 directory. Errors leave broker input pending.
    """

    def __init__(self, graph, evolution_dir=None):
        super().__init__(graph, evolution_dir)
        self.process = None
        self.errors = None
        self.sequence = 0

    def _request(self, method, params):
        self.sequence += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.sequence,
                                            "method": method, "params": params}, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            self.errors.seek(0)
            raise ToolExecutionError("persistent MCP server exited: " + self.errors.read().decode("utf-8", "replace")[-3000:])
        response = json.loads(line)
        if response.get("id") != self.sequence or "error" in response:
            raise ToolExecutionError(str(response))
        return response["result"]

    def call(self, name, arguments):
        if self.process is None:
            self.errors = tempfile.TemporaryFile()
            self.process = subprocess.Popen(self._server_command(keep_open=True),
                                            cwd=str(Path(__file__).resolve().parents[1]), stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=self.errors, text=True, encoding="utf-8",
                                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            initializing = True
        else:
            initializing = False
        timer = Timer(120, self.process.kill)
        timer.daemon = True
        timer.start()
        try:
            if initializing:
                result = self._request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                                       "clientInfo": {"name": "maritime-stream", "version": "1.0.0"}})
                if result.get("protocolVersion") != "2024-11-05":
                    raise ToolExecutionError("MCP initialization failed")
                self.process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                self.process.stdin.flush()
            payload = self._request("tools/call", {"name": name, "arguments": arguments})
            if payload.get("isError") or not payload.get("content"):
                raise ToolExecutionError(str(payload))
            return json.loads(payload["content"][0]["text"])
        finally:
            timer.cancel()

    def execute_plan(self, plan, fail_after_operations=None):
        self.audit = []
        result = self.call("executePlan", {"plan": plan, "failAfterOperations": fail_after_operations})
        self.audit = result["audit"]
        self.graph.document = result["snapshot"]
        return result["execution"]

    def close(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
                self.process.wait(timeout=15)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait()
            finally:
                self.process.stdout.close()
                self.errors.close()
                self.process = None


    def record_review(self, event_id, status, reason, ontology):
        if ontology is None:
            raise ValueError("an ontology model is required for event review")
        result = self.call("recordReview", {"eventId": event_id, "status": status, "reason": reason,
                                             "ontology": ontology.document})
        self.graph.document = result.pop("snapshot")
        return result
