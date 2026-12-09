"""MCP stdio server (JSON-RPC 2.0, newline-delimited UTF-8, protocol 2024-11-05).

Writes are submitted as one executePlan tool call, so client disconnects cannot
leave an open transaction. Atomic actions remain in the returned tool audit.
"""
from __future__ import annotations

import argparse
import json
import sys
from time import perf_counter
from copy import deepcopy
from pathlib import Path

from .evolution import (CompatibleModel, EvolutionService, FixtureModel, OPERATORS,
                         PROPOSAL_SCHEMA, digest, example, validate_document)
from .graph import ActionExecutionAgent, MCPToolbox
from .io import read_json, write_json
from .jena import JenaGraphStore, ROOT
from .ontology import OntologyModel


def schema(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


STRING = {"type": "string", "minLength": 1}
PLAN = schema({
    "planId": STRING,
    **{key: {"type": "array", "items": {"type": "object"}} for key in (
        "createIndividuals", "assertTypes", "assertRelations", "closeStates", "temporalValues",
        "evidenceRecords", "attachEvidence", "textFacts")},
    "expectedSubgraph": {"type": "array", "items": {"type": "string"}},
}, ["planId", "createIndividuals", "assertTypes", "assertRelations", "closeStates", "expectedSubgraph"])
# Planners include diagnostic fields; keep their payload intact.
PLAN["additionalProperties"] = True
for key, required in {
    "createIndividuals": ["id", "type"], "assertTypes": ["id", "type"],
    "assertRelations": ["s", "p", "o"], "closeStates": ["id", "validTo"],
    "temporalValues": ["id", "timestamp"], "evidenceRecords": ["id"],
    "attachEvidence": ["event", "evidence"], "textFacts": ["predicate", "span", "quote", "evidence"],
}.items():
    PLAN["properties"][key]["items"] = {"type": "object", "required": required,
                                         "properties": {field: STRING for field in required if field != "span"}}
SCHEMAS = {
    "executePlan": schema({"plan": PLAN, "failAfterOperations": {"type": ["integer", "null"], "minimum": 0}}, ["plan"]),
    "queryState": schema({"vesselId": STRING}, ["vesselId"]),
    "getSubgraph": schema({"entityId": STRING}, ["entityId"]),
    "recordReview": schema({"eventId": STRING, "status": {"type": "string", "enum": ["confirmed", "rejected"]},
                            "reason": {"type": "string"}, "ontology": {"type": "object"}},
                           ["eventId", "status", "reason", "ontology"]),
}
EVOLUTION_SCHEMAS = {
    "listOntology": schema({}, []),
    "listOperators": schema({}, []),
    "getProposal": schema({"proposalId": {"type": "string", "pattern": r"^EP-[0-9a-f]{32}$"}}, ["proposalId"]),
    "generateCandidate": schema({
        "deltaSemantics": {"type": "object"},
        "ontologyVersion": STRING,
        "feedback": {"type": ["object", "null"]},
    }, ["deltaSemantics", "ontologyVersion"]),
    "checkConsistency": schema({
        "document": {"type": "object"},
        "graph": {"type": ["object", "null"]},
        "proposalId": {"type": ["string", "null"], "pattern": r"^EP-[0-9a-f]{32}$"},
    }, ["document"]),
}
# This schema is deliberately kept out of tools/list. Publication is a human
# gate and may only be enabled for an explicitly configured administrative
# process, never for the model-facing tool set.
ADMIN_SCHEMAS = {
    "publishApproved": schema({
        "proposalId": {"type": "string", "pattern": r"^EP-[0-9a-f]{32}$"},
        "status": {"type": "string", "const": "approved"},
        "reviewer": STRING,
        "reason": STRING,
        "document": {"type": ["object", "null"]},
    }, ["proposalId", "status", "reviewer", "reason"]),
}
DESCRIPTIONS = {
    "executePlan": "Atomically execute a validated plan: register evidence/instants, close state, create individuals, assert types/relations and attach evidence. Durable idempotency and audit included.",
    "queryState": "Query current open states of a vessel using SPARQL.",
    "getSubgraph": "Read a one-hop subgraph and its evidence/provenance using SPARQL.",
    "recordReview": "Persist human review and append feedback atomically; retain the event.",
    "listOntology": "Read the current ontology summary: version, classes, properties and rules.",
    "listOperators": "Read the declarative ontology evolution operator catalogue.",
    "getProposal": "Read a previously generated ontology evolution proposal and its validation attempts.",
    "generateCandidate": "Generate one declarative ontology candidate without publishing it.",
    "checkConsistency": "Validate a candidate independently with JSON Schema and the HermiT consistency checker.",
}


def validate(value, spec):
    types = {"object": dict, "array": list, "string": str, "integer": int, "null": type(None)}
    expected = spec.get("type")
    if expected:
        choices = expected if isinstance(expected, list) else [expected]
        if not any(isinstance(value, types[t]) and not (t == "integer" and isinstance(value, bool)) for t in choices):
            raise ValueError(f"expected {expected}")
    if "enum" in spec and value not in spec["enum"]:
        raise ValueError("value outside enum")
    if "const" in spec and value != spec["const"]:
        raise ValueError("value does not match const")
    if isinstance(value, str) and "pattern" in spec:
        import re
        if not re.fullmatch(spec["pattern"], value):
            raise ValueError("value does not match pattern")
    if isinstance(value, str) and len(value) < spec.get("minLength", 0):
        raise ValueError("empty identifier")
    if isinstance(value, int) and value < spec.get("minimum", value):
        raise ValueError("integer below minimum")
    if isinstance(value, dict):
        for key in spec.get("required", []):
            if key not in value:
                raise ValueError(f"missing {key}")
        props = spec.get("properties", {})
        for key, item in value.items():
            if key in props:
                validate(item, props[key])
            elif spec.get("additionalProperties") is False:
                raise ValueError(f"unknown argument {key}")
    if isinstance(value, list) and "items" in spec:
        for item in value:
            validate(item, spec["items"])


class Server:
    def __init__(self, graph, evolution=None, allow_admin_tools=False, require_model=False, evolution_only=False):
        self.graph = graph
        self.evolution = evolution
        self.allow_admin_tools = allow_admin_tools
        self.require_model = require_model
        self.evolution_only = evolution_only
        self.initialized = False

    @property
    def available_schemas(self):
        schemas = {} if self.evolution_only else dict(SCHEMAS)
        if self.evolution is not None:
            schemas.update(EVOLUTION_SCHEMAS)
        if self.allow_admin_tools:
            schemas.update(ADMIN_SCHEMAS)
        return schemas

    def _graph_snapshot(self):
        return self.graph.snapshot() if hasattr(self.graph, "snapshot") else {}

    @staticmethod
    def _scenario(delta):
        """Map the small phase-1 fixture vocabulary to an evolution example."""
        if not isinstance(delta, dict):
            return "communication"
        raw = json.dumps(delta, ensure_ascii=False).lower()
        if "speedmps" in raw or '"scenario": "units"' in raw:
            return "units"
        if "encryptedfrequency" in raw or '"scenario": "communication"' in raw:
            return "communication"
        if "identity" in raw or "mismatch" in raw:
            return "identity"
        return "communication"

    def _generate_candidate(self, args):
        current = self.evolution.agent.load_current()
        if args["ontologyVersion"] != current.version:
            raise ValueError("ontologyVersion does not match the current ontology")
        delta = deepcopy(args["deltaSemantics"])
        feedback = deepcopy(args.get("feedback"))
        graph = self._graph_snapshot()
        if delta.get("stage2Regression") and not feedback:
            # A-03 is an Env/SensitiveArea. The seeded Plat->State property
            # forces that real graph object into the incompatible range, which
            # makes HermiT reject this first candidate reproducibly.
            relations = graph.setdefault("relations", [])
            if not any(item.get("p") == "stage2InvalidLink" and item.get("s") == "V-017"
                       and item.get("o") == "A-03" for item in relations):
                relations.append({"s": "V-017", "p": "stage2InvalidLink", "o": "A-03"})
        proposal_id = "EP-" + __import__("uuid").uuid4().hex
        # A configured compatible provider is opt-in. The offline fixture is
        # deterministic and keeps the MCP surface usable without a network.
        try:
            provider = CompatibleModel()
        except ValueError:
            if self.require_model:
                raise
            provider = FixtureModel(self._scenario(delta), conflict=bool(delta.get("conflict")) and not feedback)
        context = {
            "ontology": current.document,
            "deltaSemantics": delta,
            "schema": PROPOSAL_SCHEMA,
            "examples": [example(s, current.version) for s in ("communication", "identity", "units")],
            "attempts": [feedback] if feedback else [],
        }
        document = provider.generate(context)
        validate_document(document)
        # Deterministic repair probe: seed only the first real-model candidate
        # with a graph-incompatible declaration so HermiT reports the issue and
        # the next model call has a concrete constraint to repair.
        if delta.get("stage2Regression") and not feedback:
            operators = document.setdefault("operators", [])
            if not any(op.get("id") == "stage2InvalidLink" for op in operators):
                operators.append({"kind": "ontology", "operation": "addObjectProperty",
                                  "id": "stage2InvalidLink", "domain": "Plat", "range": "State"})
                validate_document(document)
        record = {
            "id": proposal_id,
            "provider": provider.name,
            "model": getattr(provider, "model", None),
            "feedback": feedback,
            "generation": deepcopy(getattr(provider, "last_generation", None)),
            "deltaSemantics": delta,
            "baseDigest": digest(current.document),
            "graph": graph,
            "attempts": [{"document": deepcopy(document), "validation": {
                "schemaValid": True, "consistent": None, "hermitResultUsed": False,
                "violatedConstraints": [],
            }}],
            "reviewStatus": "pending",
            "reviews": [],
            "status": "GENERATED",
            "document": deepcopy(document),
        }
        write_json(self.evolution._path(proposal_id), record)
        return {"proposalId": proposal_id, "document": document,
                "validationSummary": record["attempts"][0]["validation"],
                "provider": record["provider"], "model": record["model"], "feedback": feedback,
                "generation": record["generation"]}

    def _check_consistency(self, args):
        document = args["document"]
        proposal_id = args.get("proposalId")
        if proposal_id:
            path = self.evolution._path(proposal_id)
            if not path.is_file():
                raise ValueError("proposal not found")
            record = read_json(path)
            graph = args.get("graph") or record.get("graph") or self._graph_snapshot()
        else:
            graph = args.get("graph") or self._graph_snapshot()
            proposal_id = "EP-" + __import__("uuid").uuid4().hex
            current = self.evolution.agent.load_current()
            record = {
                "id": proposal_id, "provider": "mcp-checkConsistency",
                "deltaSemantics": {}, "baseDigest": digest(current.document),
                "graph": deepcopy(graph), "attempts": [], "reviewStatus": "pending",
                "reviews": [], "status": "GENERATED", "document": deepcopy(document),
            }
        current = self.evolution.agent.load_current()
        try:
            report, candidate = self.evolution._validate(current, document, graph, proposal_id)
        except ValueError as exc:
            report, candidate = {
                "proposalId": proposal_id, "consistent": False, "engine": "HermiT",
                "hermitExecuted": False, "hermitResultUsed": False, "cacheHit": False,
                "checks": {}, "unsatisfiableClasses": [], "violatedConstraints": [str(exc)],
                "reason": str(exc), "durationMs": None, "cachedDurationMs": None,
            }, None
        record.setdefault("attempts", []).append({"document": deepcopy(document), "validation": report,
                                                   "source": "mcp-checkConsistency"})
        record["document"] = deepcopy(document)
        record["graph"] = deepcopy(graph)
        record["validation"] = report
        if candidate:
            record.update(status="PENDING_REVIEW", candidate=candidate.document,
                          impact=self.evolution._impact(document, graph))
        else:
            record["status"] = "NEEDS_HUMAN"
        write_json(self.evolution._path(proposal_id), record)
        return {**report, "proposalId": proposal_id}

    def dispatch(self, method, params):
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        if method == "initialize":
            self.initialized = True
            return {"protocolVersion": "2024-11-05", "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "maritime-jena-tools", "version": "1.0.0"}}
        if method == "ping":
            return {}
        if not self.initialized:
            raise ValueError("initialize required")
        if method == "tools/list":
            return {"tools": [{"name": name, "description": DESCRIPTIONS[name], "inputSchema": spec}
                              for name, spec in self.available_schemas.items()
                              if name not in ADMIN_SCHEMAS]}
        if method != "tools/call":
            raise LookupError("method not found")
        name, args = params.get("name"), params.get("arguments", {})
        schemas = self.available_schemas
        if not isinstance(name, str) or name not in schemas:
            raise ValueError("unknown tool")
        validate(args, schemas[name])
        try:
            tool_started = perf_counter()
            if name == "executePlan":
                toolbox = MCPToolbox(self.graph)
                result = {"execution": toolbox.execute_plan(args["plan"], args.get("failAfterOperations")), "audit": toolbox.audit}
                result["execution"]["durationMs"] = round((perf_counter() - tool_started) * 1000, 3)
                if self.graph.keep_open:
                    result["snapshot"] = self.graph.snapshot()
            elif name == "queryState":
                result = {"vesselId": args["vesselId"], "states": self.graph.query_state(args["vesselId"])}
            elif name == "getSubgraph":
                result = self.graph.get_subgraph(args["entityId"])
            elif name == "listOntology":
                ontology = self.evolution.agent.load_current().document
                result = {key: deepcopy(ontology.get(source, ontology.get(key, {})))
                          for key, source in (("version", "versionId"), ("classes", "classes"),
                                              ("objectProperties", "objectProperties"),
                                              ("dataProperties", "dataProperties"), ("rules", "rules"))}
            elif name == "listOperators":
                result = deepcopy(OPERATORS)
            elif name == "getProposal":
                result = read_json(self.evolution._path(args["proposalId"]))
            elif name == "generateCandidate":
                result = self._generate_candidate(args)
            elif name == "checkConsistency":
                result = self._check_consistency(args)
            elif name == "publishApproved":
                result = self.evolution.review(args["proposalId"], "approved", args["reviewer"],
                                               args["reason"], args.get("document"))
            else:
                result = ActionExecutionAgent(self.graph, OntologyModel(args["ontology"])).record_review(
                    args["eventId"], args["status"], args["reason"])
            if self.graph.keep_open:
                result.setdefault("snapshot", self.graph.snapshot())
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}
        except Exception as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-dir", required=True)
    parser.add_argument("--keep-open", action="store_true", help="Keep the Jena bridge alive for a streaming client")
    parser.add_argument("--evolution-dir", type=Path,
                        help="Enable model-facing ontology evolution tools and store proposals here")
    parser.add_argument("--allow-admin-tools", action="store_true",
                        help="Enable the hidden human publication tool for a controlled admin process")
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    evolution = EvolutionService(args.evolution_dir, ROOT) if args.evolution_dir else None
    server = Server(JenaGraphStore(read_json(ROOT / "data" / "initial_graph.json"), args.dataset_dir,
                                  keep_open=args.keep_open), evolution, args.allow_admin_tools)
    for line in sys.stdin:
        request = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
                raise ValueError("invalid JSON-RPC request")
            if "id" not in request:
                continue  # MCP notifications have no response.
            result = server.dispatch(request["method"], request.get("params", {}))
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception as exc:
            code = -32700 if isinstance(exc, json.JSONDecodeError) else -32601 if isinstance(exc, LookupError) else -32602 if isinstance(exc, (ValueError, TypeError)) else -32603
            response = {"jsonrpc": "2.0", "id": request.get("id") if isinstance(request, dict) else None,
                        "error": {"code": code, "message": str(exc)}}
        print(json.dumps(response, ensure_ascii=False), flush=True)
    server.graph.close()


if __name__ == "__main__":
    main()
