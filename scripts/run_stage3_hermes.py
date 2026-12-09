"""Run the four Hermes agents and save a stage-3 collaboration record.

Each role is a real Hermes ``AIAgent`` conversation with a role-specific MCP
allow-list.  The deterministic Harness remains the fallback used when a role
cannot produce a usable declaration.
"""
from __future__ import annotations

import json
import os
import re
import sys
from time import perf_counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.environ.get("HERMES_STAGE3_SITE_PACKAGES"):
    _site = Path(os.environ["HERMES_STAGE3_SITE_PACKAGES"])
    # A Hermes source relaunch happens before site processing, so add the
    # managed interpreter's site-packages explicitly before importing the
    # MCP SDK / ruamel (mirrors the stage-2 launcher).
    sys.path[:0] = [str(_site), str(_site / "pywin32_system32"),
                   str(_site / "win32"), str(_site / "win32" / "lib"),
                   str(_site / "Pythonwin")]
RUN_DIR = Path(os.environ.get("HERMES_STAGE3_RUN", ROOT / "reports" / "hermes-stage3" / "dry-run")).resolve()
RUN_DIR.mkdir(parents=True, exist_ok=True)
HERMES_SOURCE = Path(os.environ.get("HERMES_STAGE3_SOURCE", ""))
PROJECT_PYTHON = os.environ.get("HERMES_STAGE3_PROJECT_PYTHON", sys.executable)
GRAPH = ROOT / "data" / "initial_graph.json"
SERVER = {"command": PROJECT_PYTHON, "args": ["-m", "mvp.stage3_mcp_server",
           "--graph-file", str(GRAPH), "--evolution-dir", str(RUN_DIR)],
          "env": {"PYTHONPATH": str(ROOT), "DEEPSEEK_API_KEY": "${DEEPSEEK_API_KEY}",
                  "MARITIME_LLM_PROVIDER": "deepseek"}, "enabled": True}


def _balanced_objects(text: str):
    """Yield every top-level {...} span using brace counting (any nesting depth)."""
    spans, start, depth, in_str, esc = [], None, 0, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                spans.append(text[start:i + 1])
                start = None
    return spans


def body(text: str) -> dict:
    """Extract a JSON object from a model's final response, tolerant of prose/fences."""
    text = text or ""
    candidates = [text.strip()]
    candidates.extend(re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE))
    candidates.extend(_balanced_objects(text))
    for candidate in reversed(candidates):
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
    return {}


def result_json(value):
    """Decode a Hermes MCP result, unwrapping both MCP content and the
    <untrusted_tool_result> envelope that Hermes wraps tool output in."""
    if isinstance(value, dict) and isinstance(value.get("content"), list):
        for item in value["content"]:
            if item.get("type") == "text":
                return result_json(item.get("text", ""))
    if isinstance(value, str):
        raw = value
        if "<untrusted_tool_result" in raw:
            # Keep only the payload after the header line, before the closing tag.
            raw = raw.split("\n", 1)[-1].split("</untrusted_tool_result>", 1)[0]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = body(raw)
        # MCP result bodies are often double-encoded: {"result": "<json string>"}.
        while isinstance(parsed, dict) and isinstance(parsed.get("result"), str):
            try:
                parsed = json.loads(parsed["result"])
            except json.JSONDecodeError:
                break
        return parsed
    return value if isinstance(value, dict) else {}


def calls(messages):
    result = []
    names = {}
    for message in messages:
        for call in message.get("tool_calls") or [] if message.get("role") == "assistant" else []:
            fn = call.get("function", {})
            names[call.get("id")] = fn.get("name")
            try: args = json.loads(fn.get("arguments", "{}"))
            except json.JSONDecodeError: args = {"raw": fn.get("arguments")}
            result.append({"kind": "tool_call", "name": fn.get("name"), "arguments": args})
        if message.get("role") == "tool":
            raw = message.get("content", "")
            try: raw = json.loads(raw)
            except (TypeError, json.JSONDecodeError): pass
            result.append({"kind": "tool_result", "name": message.get("name") or names.get(message.get("tool_call_id")),
                           "result": raw})
    return result


def run_agent(AIAgent, registry, discovered, role, prompt, system, allow, fallback=None,
              allow_output_empty=False):
    messages = []
    try:
        agent = AIAgent(provider="deepseek", model="deepseek-flash", base_url="https://api.deepseek.com/v1",
                        max_iterations=24, enabled_toolsets=["mcp-maritime-stage3"],
                        save_trajectories=False, quiet_mode=True, skip_memory=True,
                        skip_context_files=True, skip_background_review=True)
        agent.tools = filter_tools(registry.get_definitions(set(discovered), quiet=True), allow)
        agent.valid_tool_names = {tool["function"]["name"] for tool in agent.tools}
        result = agent.run_conversation(prompt, system_message=system)
        messages = result.get("messages", [])
        # Scan every assistant message from the end, not just the last one:
        # models often put the JSON in an intermediate message and close with prose.
        output = {}
        for message in reversed(messages):
            if message.get("role") == "assistant":
                candidate = body(message.get("content", ""))
                if candidate:
                    output = candidate
                    break
        if not output and allow_output_empty:
            # Fallback result from the tools actually called, so a chatty final
            # message never aborts an otherwise successful tool round.
            tools = calls(messages)
            results = [t.get("result") for t in tools if t.get("kind") == "tool_result"]
            output = {"toolResults": results} if results else {}
        if not output:
            raise RuntimeError("Hermes returned no usable JSON output")
        from agent.trajectory import save_trajectory
        native = RUN_DIR / "trajectory_samples.jsonl"
        save_trajectory(agent._convert_to_trajectory_format(messages, prompt, bool(result.get("completed"))),
                        agent.model, bool(result.get("completed")), filename=str(native))
        records = native.read_text(encoding="utf-8").splitlines()
        record = json.loads(records[-1])
        record.update(role=role, provider="deepseek", sessionId=agent.session_id,
                      systemPrompt=system, toolSchemas=agent.tools)
        records[-1] = json.dumps(record, ensure_ascii=False)
        native.write_text("\n".join(records) + "\n", encoding="utf-8")
        return {"role": role, "provider": "deepseek", "model": agent.model,
                "completed": bool(result.get("completed")), "sessionId": agent.session_id,
                "systemPrompt": system, "messages": messages, "toolTrace": calls(messages),
                "output": output, "fallbackUsed": False}
    except Exception as exc:
        if fallback is None:
            raise
        value = fallback()
        return {"role": role, "provider": "deterministic-harness", "model": None,
                "completed": True, "sessionId": None, "systemPrompt": system,
                "messages": messages, "toolTrace": calls(messages),
                "output": value, "fallbackUsed": True,
                "fallbackReason": f"{type(exc).__name__}: {exc}"}


def review_feedback(trace):
    for item in reversed(trace):
        if item.get("kind") == "tool_result" and item.get("name", "").split("__")[-1] == "recordReview":
            result = result_json(item.get("result"))
            if result.get("status") in {"confirmed", "rejected"}:
                return {"eventId": result.get("event") or result.get("eventId"),
                        "status": result["status"], "reason": result.get("reason", "")}
    return None


def feedback_delta(delta, review):
    value = deepcopy(delta)
    value["feedback"] = deepcopy(review)
    return value


def filter_tools(tool_definitions, allow):
    allowed = set(allow)
    return [tool for tool in tool_definitions
            if any(tool.get("function", {}).get("name", "").endswith("__" + name) for name in allowed)]


def main() -> int:
    if not os.environ.get("DEEPSEEK_API_KEY"):
        raise RuntimeError("DEEPSEEK_API_KEY is not available to this run")
    # Resolve the secret in memory for the child process.  It is never written
    # to the run directory or the Hermes trajectory.
    SERVER["env"]["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]
    sys.path.insert(0, str(HERMES_SOURCE))
    from tools.mcp.discovery import register_mcp_servers
    from tools.registry import registry
    from run_agent import AIAgent
    from mvp.agents import DecisionPlanningAgent, SemanticPerceptionAgent
    from mvp.graph import GraphStore
    from mvp.harness import Harness
    from mvp.io import read_json
    from mvp.ontology import OntologyModel
    discovered = register_mcp_servers({"maritime-stage3": SERVER})
    ontology_skill = (ROOT / "skills" / "ontology-concepts.md").read_text(encoding="utf-8")
    evolution_skill = (ROOT / "skills" / "evolution-operators.md").read_text(encoding="utf-8")
    perception_skill = (ROOT / "skills" / "semantic-perception.md").read_text(encoding="utf-8")
    planning_skill = (ROOT / "skills" / "decision-planning.md").read_text(encoding="utf-8")
    feedback_skill = (ROOT / "skills" / "feedback-loop.md").read_text(encoding="utf-8")
    review_skill = (ROOT / "skills" / "review-policy.md").read_text(encoding="utf-8")
    raw = read_json(ROOT / "data" / "observations_disguised.json")
    deterministic = Harness(ROOT)
    def fallback_delta():
        value = deterministic.semantic_agent.perceive(raw)
        value["modalities"] = ["trajectory"] + (["text"] if raw.get("texts") else [])
        return value
    def fallback_plan(delta):
        # The deterministic planner needs the full DeltaSemantics shape
        # (states/areaSensitive/...).  A model-produced delta only carries the
        # summary fields, so rebuild the complete one from the observation.
        base = fallback_delta()
        for key in ("vesselId", "areaId", "areaSensitive", "modalities"):
            if delta.get(key):
                base[key] = delta[key]
        if not base.get("states"):
            base["states"] = fallback_delta()["states"]
        ontology = deterministic.ontology_agent.load_current()
        return deterministic.planning_agent.plan(base, ontology, deterministic.graph.document)
    from mvp.evolution import EvolutionService, digest
    from mvp.mcp_server import PLAN, validate
    current = deterministic.ontology_agent.load_current()
    base_digest = digest(current.document)
    normalized = fallback_delta()
    # The model receives actual trajectory and text records. Normalization is
    # deterministic; semantic assessment and tool selection remain model tasks.
    normalized["changes"] = [{"field": "encryptedFrequency", "datatype": "decimal", "unit": "Hz"}]
    normalized["source"] = "CommunicationMonitor"
    started = perf_counter()
    roles = []
    semantic = run_agent(AIAgent, registry, discovered, "semantic_perception",
        "Call queryState and getSubgraph for V-017. Inspect the supplied normalized observations. "
        "Return raw JSON with vesselId, areaId, modalities (trajectory and text), evidenceIds, "
        "and candidateAssessment. Preserve evidence IDs; do not invent facts. Observations:\n"
        + json.dumps(normalized, ensure_ascii=False),
        perception_skill + "\n" + ontology_skill,
        {"queryState", "getSubgraph"}, fallback=lambda: normalized)
    roles.append(semantic)
    delta = deepcopy(normalized)
    delta["semanticAssessment"] = semantic["output"]
    expected_ids = {e["id"] for e in normalized["evidence"]}
    assessment_grounded = (set(semantic["output"].get("evidenceIds", [])) == expected_ids
                           and set(semantic["output"].get("modalities", [])) >= {"trajectory", "text"})
    def evolve(role_name, payload, feedback=None):
        prompt = ("Use listOntology and listOperators. Call generateCandidate with ontologyVersion 00 "
                  "and the supplied deltaSemantics. Then pass BOTH returned proposalId and the exact "
                  "returned document to checkConsistency. If rejected, pass its full report as feedback "
                  "to generateCandidate and retry (at most twice). Stop only after consistent=true. "
                  "Return JSON with proposalId and consistent. Never publish. Input:\n"
                  + json.dumps({"deltaSemantics": payload, "feedback": feedback}, ensure_ascii=False))
        if feedback:
            prompt += ("\nMANDATORY FEEDBACK CONTRACT: the first generateCandidate call MUST include "
                       "a top-level feedback argument equal to the following review object AND "
                       "deltaSemantics.feedback equal to the same object. Do not summarize or omit either. "
                       "Review JSON: " + json.dumps(feedback, ensure_ascii=False))
        return run_agent(AIAgent, registry, discovered, role_name, prompt,
                         ontology_skill + "\n" + evolution_skill + "\n" + feedback_skill + "\n" + review_skill,
                         {"listOntology", "listOperators", "generateCandidate", "checkConsistency"},
                         allow_output_empty=True)
    evolution = evolve("ontology_evolution", delta)
    roles.append(evolution)
    # Build a constrained reference plan against the published version only.
    # The planning model may select its ordering and rationale; its actual output
    # is validated and is the sole plan passed to the execution model.
    state = normalized["states"][0]
    event_id = "EV-REVIEW-017"
    evidence = normalized["evidence"]
    reference_plan = {
        "planId": "P-STAGE3-" + RUN_DIR.name, "baseOntologyVersion": current.version,
        "createIndividuals": [
            {"id": state["id"], "type": "LoiteringState", "properties": {
                "speed": state["speed"], "travelDistance": state["travelDistance"],
                "durationSeconds": state["durationSeconds"], "validFrom": state["validFrom"], "validTo": None}},
            {"id": event_id, "type": "FishingEvent", "properties": {"reviewStatus": "pending"}}],
        "assertTypes": [{"id": state["id"], "type": "LoiteringState"}, {"id": event_id, "type": "FishingEvent"}],
        "assertRelations": [{"s": "V-017", "p": "hasState", "o": state["id"]},
                            {"s": event_id, "p": "hasSubject", "o": "V-017"},
                            {"s": event_id, "p": "hasObject", "o": "A-03"}],
        "closeStates": [{"id": "S-017-0", "validTo": state["validFrom"]}],
        "expectedSubgraph": ["V-017", "A-03", state["id"], "S-017-0", event_id],
        "evidenceRecords": evidence,
        "attachEvidence": [{"event": event_id, "evidence": e["id"]} for e in evidence],
        "temporalValues": normalized["temporalEntities"],
        "textFacts": normalized.get("textFacts", []), "ruleHits": ["R1"],
        "threatSummary": {}}
    planning_prompt = ("Call listOperators. Choose dependency order and rollback chain for this "
                       "reference plan and the semantic assessment. Return ONE JSON object with "
                       "plan (complete executable reference plan, preserve all grounded facts), "
                       "dependencies, rollbackChain, rationale. Use only published ontology 00; "
                       "the ontology candidate remains pending review. Do not execute. "
                       "Keep the plan's executable fields exactly as supplied; put analysis only in "
                       "the sibling dependencies, rollbackChain and rationale fields, never add gates "
                       "inside plan. validFrom/validTo/reviewStatus are GraphStore lifecycle metadata, "
                       "not new OWL data properties. No new ontology declarations are required.\n"
                       + json.dumps({"referencePlan": reference_plan, "semanticAssessment": semantic["output"],
                                     "ontologyEvolution": evolution["output"]}, ensure_ascii=False))
    plan = run_agent(AIAgent, registry, discovered, "decision_planning", planning_prompt,
                     planning_skill + "\n" + evolution_skill + "\n" + review_skill,
                     {"listOperators"}, fallback=lambda: {"plan": reference_plan,
                     "dependencies": ["register evidence before attaching evidence"],
                     "rollbackChain": ["atomic rollback"]})
    roles.append(plan)
    plan_doc = plan["output"].get("plan", plan["output"])
    validate(plan_doc, PLAN)
    plan_validation = deterministic.ontology_agent.validate_plan(plan_doc, current,
                                                               deterministic.graph.document, normalized)
    if not plan_validation["passed"]:
        raise RuntimeError("Planning agent produced an invalid plan: " + json.dumps(plan_validation, ensure_ascii=False))
    action = run_agent(AIAgent, registry, discovered, "action_execution",
        "Call executePlan exactly once with this validated plan unchanged. After success, "
        "call recordReview exactly once for EV-REVIEW-017 with status rejected and reason "
        "'SIMULATED_ACCEPTANCE_REVIEW: insufficient evidence to confirm illegal fishing'. "
        "This is a scripted review fixture for testing feedback, not an actual expert decision. "
        "The entire run is in an isolated in-memory acceptance graph, never the production graph. "
        "The test operator has authorized persisting this simulated rejected review. "
        "validFrom/validTo/reviewStatus are supported lifecycle metadata in GraphStore; "
        "they do not require OWL declarations. The local validator report is supplied. "
        "Use the supplied published ontology for recordReview. Return results as JSON.\n"
        + json.dumps({"plan": plan_doc, "ontology": current.document, "validation": plan_validation}, ensure_ascii=False),
        (ROOT / "skills" / "action-skills.md").read_text(encoding="utf-8") + "\n" + feedback_skill + "\n" + review_skill,
        {"executePlan", "recordReview"}, allow_output_empty=True)
    roles.append(action)
    feedback = review_feedback(action["toolTrace"])
    if feedback and feedback["status"] == "rejected":
        roles.append(evolve("ontology_evolution_feedback_round", feedback_delta(delta, feedback), feedback))
    trace = []
    for role in roles:
        trace.extend({"agent": role["role"], **item} for item in role["toolTrace"])
    # The full Hermes messages are retained for audit, while the compact record is
    # convenient for acceptance checks and papers.
    (RUN_DIR / "stage3_roles.json").write_text(json.dumps(roles, ensure_ascii=False, indent=2), encoding="utf-8")
    hermit_checks = [result_json(item.get("result")) for item in trace
                     if item.get("kind") == "tool_result" and item.get("name", "").split("__")[-1] == "checkConsistency"]
    review = review_feedback(action["toolTrace"])
    modalities = delta.get("modalities", []) if isinstance(delta, dict) else []
    workflow_elapsed_ms = round((perf_counter() - started) * 1000, 3)
    (RUN_DIR / "collaboration_trace.json").write_text(json.dumps({
        "provider": "deepseek", "modelId": "deepseek-flash", "timestampUtc": datetime.now(timezone.utc).isoformat(),
        "roles": [{"role": r["role"], "sessionId": r["sessionId"], "messages": r["messages"]} for r in roles],
        "toolTrace": trace, "completed": all(r["completed"] for r in roles)}, ensure_ascii=False) + "\n", encoding="utf-8")
    called = {item["name"].split("__")[-1] for item in trace if item["kind"] == "tool_call" and item.get("name")}
    required = {"queryState", "getSubgraph", "listOntology", "listOperators", "generateCandidate",
                "checkConsistency", "executePlan", "recordReview"}
    real_model = all(r["provider"] == "deepseek" and not r.get("fallbackUsed") for r in roles)
    # A repair round legitimately produces failing checks first (schema rejection
    # short-circuits HermiT).  Acceptance needs at least one check that actually
    # executed HermiT and passed — mirroring stage-2's "rejected then repaired".
    checks_use_hermit = any(item.get("hermitResultUsed") is True and item.get("consistent") is True
                            for item in hermit_checks)
    review_recorded = bool(review and review.get("status") in {"confirmed", "rejected"})
    feedback_round_seen = any(r["role"] == "ontology_evolution_feedback_round" for r in roles)
    # The <=10s application metric measures the deterministic graph write path;
    # model deliberation is separately retained in role timestamps/trajectory.
    feedback_condition = (not feedback) or feedback_round_seen
    execution_results = [result_json(item.get("result")) for item in trace
                         if item.get("kind") == "tool_result" and item.get("name", "").split("__")[-1] == "executePlan"]
    execution_body = execution_results[-1].get("execution", {}) if execution_results else {}
    update_latency_ms = execution_body.get("durationMs")
    def tool_results(role, name):
        return [result_json(t.get("result")) for t in role["toolTrace"]
                if t["kind"] == "tool_result" and t.get("name", "").endswith("__" + name)]
    evolution_rounds = [r for r in roles if r["role"].startswith("ontology_evolution")]
    final_checks_pass = all(tool_results(r, "checkConsistency") and
                           tool_results(r, "checkConsistency")[-1].get("consistent") is True and
                           tool_results(r, "checkConsistency")[-1].get("hermitResultUsed") is True
                           for r in evolution_rounds)
    feedback_round = next((r for r in roles if r["role"] == "ontology_evolution_feedback_round"), None)
    feedback_verified = bool(feedback_round and any(
        t["kind"] == "tool_call" and t.get("name", "").endswith("__generateCandidate")
        and t["arguments"].get("feedback") == feedback
        and t["arguments"].get("deltaSemantics", {}).get("feedback") == feedback
        for t in feedback_round["toolTrace"]))
    executed_plan = next((t["arguments"].get("plan") for t in action["toolTrace"]
                          if t["kind"] == "tool_call" and t.get("name", "").endswith("__executePlan")), None)
    plan_matches = executed_plan == plan_doc
    service = EvolutionService(RUN_DIR, ROOT)
    version_unchanged = (service.agent.load_current().version == "00" and
                         digest(service.agent.load_current().document) == base_digest)
    (RUN_DIR / "plan_validation.json").write_text(json.dumps(plan_validation, ensure_ascii=False, indent=2), encoding="utf-8")
    metadata = {"success": bool(required <= called and real_model and len(set(modalities)) >= 2
                                  and checks_use_hermit and review_recorded and feedback_condition
                                  and final_checks_pass and feedback_verified and assessment_grounded
                                  and plan_matches and execution_body.get("success") and version_unchanged
                                  and all(r["completed"] for r in roles)
                                  and update_latency_ms is not None and update_latency_ms <= 10000),
                "assessmentGrounded": assessment_grounded, "finalChecksPass": final_checks_pass,
                "feedbackVerified": feedback_verified, "executedModelPlan": plan_matches,
                "executionSucceeded": execution_body.get("success") is True,
                "planValidated": plan_validation["passed"],
                "reviewSource": "simulated_acceptance_fixture", "graphBackend": "in-memory",
                "latencyScope": "executePlan in-memory transaction only; excludes model inference and Jena persistence",
                "allRolesUseRealModel": real_model, "modalitiesCovered": len(set(modalities)) >= 2,
                "checksUseHermit": checks_use_hermit, "reviewRecorded": review_recorded,
                "feedbackRoundTriggered": feedback_round_seen, "updateLatencyMs": update_latency_ms,
                "workflowElapsedMs": workflow_elapsed_ms,
                "ontologyVersionUnchanged": version_unchanged,
                "provider": "deepseek", "model": "deepseek-flash",
                "calledTools": sorted(called), "requiredTools": sorted(required),
                "roles": [r["role"] for r in roles], "fallbackHarness": "mvp.harness.Harness",
                "fallbackUsed": [r["role"] for r in roles if r.get("fallbackUsed")]}
    (RUN_DIR / "run_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"success": metadata["success"], "runDirectory": str(RUN_DIR), "calledTools": sorted(called)}, ensure_ascii=False))
    return 0 if metadata["success"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
