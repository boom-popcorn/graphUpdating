"""Read-only graph / evolution-only MCP endpoint for the Hermes phase-2 run."""
from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from pathlib import Path

from .evolution import CompatibleModel, EvolutionService
from .io import read_json
from .mcp_server import Server

ROOT = Path(__file__).resolve().parents[1]


class EvidenceGraph:
    keep_open = False

    def __init__(self, document):
        self.document = deepcopy(document)

    def snapshot(self):
        return deepcopy(self.document)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evolution-dir", type=Path, required=True)
    parser.add_argument("--graph-file", type=Path, required=True)
    args = parser.parse_args()
    # Fail before discovery if the real generator was not configured.
    CompatibleModel()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    server = Server(EvidenceGraph(read_json(args.graph_file)),
                    EvolutionService(args.evolution_dir, ROOT),
                    require_model=True, evolution_only=True)
    for line in sys.stdin:
        request = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ValueError("invalid JSON-RPC request")
            if "id" not in request:
                continue
            result = server.dispatch(request["method"], request.get("params", {}))
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None,
                        "error": {"code": -32602, "message": str(exc)}}
        print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
