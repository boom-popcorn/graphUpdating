"""In-memory MCP endpoint used by the Hermes four-agent demonstration.

It intentionally shares the production ``Server`` dispatch implementation while
avoiding a second Jena process.  This keeps the stage-3 acceptance run portable;
the normal Jena-backed server remains available for deployment.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .evolution import EvolutionService
from .graph import GraphStore
from .io import read_json
from .mcp_server import Server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evolution-dir", type=Path)
    parser.add_argument("--graph-file", type=Path, required=True)
    args = parser.parse_args()
    server = Server(GraphStore(read_json(args.graph_file)), EvolutionService(args.evolution_dir, Path(__file__).resolve().parents[1])
                    if args.evolution_dir else None)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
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
