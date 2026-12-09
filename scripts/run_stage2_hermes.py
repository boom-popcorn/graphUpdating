"""Run and archive the Hermes/DeepSeek stage-2 ontology repair round trip."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = Path(os.environ["HERMES_STAGE2_RUN"]).resolve()
RUN_DIR.mkdir(parents=True, exist_ok=True)
HERMES_HOME_ORIGINAL = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "hermes"
HERMES_SOURCE = Path(os.environ["HERMES_STAGE2_SOURCE"])
PROJECT_PYTHON = os.environ["HERMES_STAGE2_PROJECT_PYTHON"]
sys.path.insert(0, str(ROOT))
if os.environ.get("HERMES_STAGE2_SITE_PACKAGES"):
    _site = Path(os.environ["HERMES_STAGE2_SITE_PACKAGES"])
    # The managed interpreter normally loads these through pywin32.pth.  A
    # Hermes source relaunch can happen before site processing, so add them
    # explicitly before the MCP SDK imports pywintypes.
    sys.path[:0] = [str(_site), str(_site / "pywin32_system32"),
                   str(_site / "win32"), str(_site / "win32" / "lib"),
                   str(_site / "Pythonwin")]

# The MCP child serves the real model-generated document and invokes HermiT locally.
# Its model generator refuses to fall back to FixtureModel if any credential is missing.
from mvp.evolution import CompatibleModel

CompatibleModel()

PROFILES = HERMES_HOME_ORIGINAL / "profiles"
PROFILES.mkdir(parents=True, exist_ok=True)
TEMP_HOME = Path(tempfile.mkdtemp(prefix="stage2-", dir=PROFILES))
ORIGINAL_HERMES_HOME = os.environ.get("HERMES_HOME")
JAVA = os.environ.get("JAVA") or r"C:\Program Files\Java\jdk-17\bin\java.exe"
SERVER = {
    "command": PROJECT_PYTHON,
    "args": ["-m", "mvp.evolution_mcp_server", "--evolution-dir", str(RUN_DIR),
             "--graph-file", str(ROOT / "data" / "initial_graph.json")],
    "env": {"PYTHONPATH": str(ROOT), "JAVA": JAVA,
            "DEEPSEEK_API_KEY": "${DEEPSEEK_API_KEY}", "MARITIME_LLM_PROVIDER": "deepseek"},
    "enabled": True,
    "tools": {"include": ["listOntology", "listOperators", "getProposal",
                           "generateCandidate", "checkConsistency"]},
}


def write_isolated_config() -> None:
    import hermes_yaml

    config = {
        "mcp_servers": {"maritime-stage2": SERVER},
        "tools": {"tool_search": {"enabled": "off", "defer": []}},
        "agent": {"max_turns": 12, "save_trajectories": False},
        "skills": {"include_default_skills": False},
    }
    (TEMP_HOME / "config.yaml").write_text(hermes_yaml.safe_dump(config), encoding="utf-8")
    os.environ["HERMES_HOME"] = str(TEMP_HOME)


def raw_messages_for(result: dict) -> list[dict]:
    messages = result.get("messages")
    if not isinstance(messages, list):
        raise RuntimeError("Hermes returned no raw conversation messages")
    return messages


def tool_trace(messages: list[dict]) -> list[dict]:
    trace = []
    names_by_id = {}
    for message in messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                if call.get("id") and function.get("name"):
                    names_by_id[call["id"]] = function["name"]
    for message in messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except json.JSONDecodeError:
                    arguments = {"unparsedArguments": function.get("arguments")}
                trace.append({"kind": "tool_call", "id": call.get("id"),
                              "name": function.get("name"), "arguments": arguments})
        elif message.get("role") == "tool":
            content = message.get("content")
            try:
                content = json.loads(content) if isinstance(content, str) else content
            except json.JSONDecodeError:
                pass
            trace.append({"kind": "tool_result", "toolCallId": message.get("tool_call_id"),
                          "name": message.get("name") or names_by_id.get(message.get("tool_call_id")),
                          "result": content})
    return trace


def result_body(result) -> dict | None:
    if isinstance(result, str):
        raw = result
        if "<untrusted_tool_result" in raw:
            raw = raw.split("\n\n", 2)[-1].split("\n</untrusted_tool_result>", 1)[0]
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        while isinstance(parsed, dict) and isinstance(parsed.get("result"), str):
            try:
                parsed = json.loads(parsed["result"])
            except json.JSONDecodeError:
                break
        return parsed if isinstance(parsed, dict) else None
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    if isinstance(content, list):
        for block in content:
            if block.get("type") == "text":
                try:
                    raw = block.get("text", "")
                    if "<untrusted_tool_result" in raw:
                        raw = raw.split("\n\n", 2)[-1].split("\n</untrusted_tool_result>", 1)[0]
                    parsed = json.loads(raw)
                    while isinstance(parsed, dict) and isinstance(parsed.get("result"), str):
                        try:
                            parsed = json.loads(parsed["result"])
                        except json.JSONDecodeError:
                            break
                    return parsed
                except (TypeError, json.JSONDecodeError):
                    continue
    return None


def candidate_and_consistency(trace: list[dict]) -> tuple[list[dict], list[dict]]:
    candidates, checks = [], []
    for item in trace:
        name = item.get("name", "") or ""
        body = result_body(item.get("result")) if item["kind"] == "tool_result" else None
        if name.endswith("__generateCandidate") and body:
            candidates.append(body)
        elif name.endswith("__checkConsistency") and body:
            checks.append(body)
    return candidates, checks


def main() -> int:
    if not os.environ.get("DEEPSEEK_API_KEY"):
        raise RuntimeError("DEEPSEEK_API_KEY is not available to this run")
    if not (HERMES_SOURCE / "run_agent.py").is_file():
        raise RuntimeError(f"Hermes source checkout not found: {HERMES_SOURCE}")
    if not (ROOT / "hermit" / "target" / "hermit-validator.jar").is_file():
        raise RuntimeError("HermiT bridge jar is missing; build hermit/build.ps1 first")

    # bootstrap relaunch is unnecessary here; the selected interpreter is already
    # Hermes's own complete environment, preserving its exact runtime dependencies.
    sys._hermes_relaunched = True
    sys.path.insert(0, str(HERMES_SOURCE))
    write_isolated_config()
    # `register_mcp_servers` receives an already-decoded config mapping (unlike
    # the normal on-disk discovery path), so resolve the secret reference in
    # memory after saving the isolated config; never write the key into YAML.
    SERVER["env"]["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]

    # Explicitly connect only this MCP server. Its tool include list excludes the
    # human publication tool and all graph mutation tools.
    from tools.mcp.discovery import register_mcp_servers

    discovered = register_mcp_servers({"maritime-stage2": SERVER})
    from run_agent import AIAgent

    agent = AIAgent(
        provider="deepseek", model="deepseek-flash", base_url="https://api.deepseek.com/v1",
        max_iterations=12, enabled_toolsets=["mcp-maritime-stage2"],
        save_trajectories=False, quiet_mode=True, skip_memory=True,
        skip_context_files=True, skip_background_review=True,
    )
    # Hermes normally folds cold MCP tools into the discovery bridge. For this
    # single-agent evaluation, give it the exact schemas from the registered MCP
    # server, restricted to the configured five-tool whitelist.
    from tools.registry import registry

    agent.tools = registry.get_definitions(set(discovered), quiet=True)
    agent.valid_tool_names = {tool["function"]["name"] for tool in agent.tools}
    tool_names = [tool["function"]["name"] for tool in agent.tools or []]
    if not discovered or not any("generateCandidate" in name for name in tool_names):
        raise RuntimeError(f"Hermes did not discover the phase-2 MCP tool surface: {discovered!r}, {tool_names!r}")
    if any("publishApproved" in name or "executePlan" in name for name in tool_names):
        raise RuntimeError("Human publication or graph execution was exposed in the model tool list")

    skill_text = "\n\n".join((ROOT / "skills" / name).read_text(encoding="utf-8")
                               for name in ("ontology-concepts.md", "evolution-operators.md"))
    user_prompt = """Run one ontology-evolution proposal using the available MCP tools.

Use listOntology and listOperators first. Then generate and independently validate a proposal for:
{"source":"CommunicationMonitor","changes":[{"field":"encryptedFrequency","datatype":"decimal","unit":"Hz"}],"stage2Regression":true}

This is a deliberate, documented repair test: the first proposal will contain the graph-incompatible
stage2InvalidLink property. Pass the complete HermiT consistency report, especially violatedConstraints
and unsatisfiableClasses, back to generateCandidate as feedback, along with the same DeltaSemantics
and ontologyVersion. Generate one corrected proposal, then call checkConsistency again. Stop after
the second check. Report its result and proposal ID. Do not publish or call any other tool.

Ontology concept and operator reference:
""" + skill_text
    system_prompt = (
        "You are the ontology evolution agent in a controlled repair test. All ontology changes are "
        "declarative proposals only. Follow the user-provided Skills and use only the tools present in "
        "your schema. A deterministic regression probe adds one invalid object-property declaration "
        "to your first generated proposal. Inspect the actual HermiT violatedConstraints and graph facts, "
        "then decide how to repair it while retaining the requested encryptedFrequency field and mapping. "
        "Generate a complete second proposal against the original ontology version, validate both rounds, "
        "and stop after the second report. Do not publish."
    )

    result = agent.run_conversation(user_prompt, system_message=system_prompt)
    messages = raw_messages_for(result)
    trace = tool_trace(messages)
    candidates, checks = candidate_and_consistency(trace)
    from agent.trajectory import save_trajectory

    trajectory_path = RUN_DIR / "trajectory_samples.jsonl"
    save_trajectory(agent._convert_to_trajectory_format(messages, user_prompt, bool(result.get("completed"))),
                    agent.model, bool(result.get("completed")), filename=str(trajectory_path))
    trajectory_record = json.loads(trajectory_path.read_text(encoding="utf-8").splitlines()[-1])
    # Keep outputs and tool records but omit hidden reasoning blocks from the
    # persistent transcript.
    for item in trajectory_record.get("conversations", []):
        if item.get("from") == "gpt" and isinstance(item.get("value"), str):
            item["value"] = re.sub(r"<think>.*?</think>", "", item["value"], flags=re.DOTALL).strip()
    trajectory_record.update({"provider": "deepseek", "modelId": agent.model,
                              "toolTrace": trace, "sessionId": agent.session_id})
    trajectory_path.write_text(json.dumps(trajectory_record, ensure_ascii=False) + "\n", encoding="utf-8")

    from mvp.evolution import EvolutionService

    service = EvolutionService(RUN_DIR, ROOT)
    current = service.agent.load_current()
    called = {item["name"].split("__")[-1] for item in trace if item["kind"] == "tool_call"}
    checks_use_hermit = len(checks) >= 2 and all(item.get("hermitResultUsed") is True for item in checks[:2])
    rejected = bool(checks and checks[0].get("consistent") is False and checks[0].get("violatedConstraints"))
    repaired = (len(candidates) >= 2 and len(checks) >= 2 and checks[1].get("consistent") is True
                and candidates[1].get("provider") not in {"offline-fixture", "FixtureModel"}
                and candidates[1].get("feedback"))
    proposals = [json.loads(path.read_text(encoding="utf-8"))
                 for path in sorted((RUN_DIR / "proposals").glob("*.json"))]
    proposal_statuses = {proposal.get("id"): proposal.get("status") for proposal in proposals}
    required_calls = {"listOntology", "listOperators", "generateCandidate", "checkConsistency"}
    success = bool(result.get("completed") and required_calls.issubset(called) and rejected and repaired
                   and checks_use_hermit and current.version == "00"
                   and proposal_statuses.get(checks[1].get("proposalId")) == "PENDING_REVIEW")
    metadata = {
        "provider": "deepseek", "model": agent.model, "endpoint": "https://api.deepseek.com/v1",
        "timestampUtc": datetime.now(timezone.utc).isoformat(), "hermesSessionId": agent.session_id,
        "hermesDiscoveredTools": discovered, "modelVisibleTools": tool_names,
        "calledTools": trace, "checks": checks, "candidateProviders": [c.get("provider") for c in candidates],
        "candidateFeedback": [c.get("feedback") for c in candidates],
        "ontologyVersionAfterRun": current.version, "proposalCount": len(proposals),
        "proposalStatuses": proposal_statuses,
        "completed": bool(result.get("completed")), "finalResponse": result.get("final_response"),
        "success": success,
    }
    (RUN_DIR / "run_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    for index, candidate in enumerate(candidates, 1):
        record = {"round": index, **candidate}
        (RUN_DIR / f"candidate_{index:02d}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    for index, check in enumerate(checks, 1):
        (RUN_DIR / ("validation_report.json" if index == len(checks) else f"validation_report_{index:02d}.json")) \
            .write_text(json.dumps(check, ensure_ascii=False, indent=2), encoding="utf-8")

    if not success:
        raise RuntimeError("Stage-2 acceptance checks failed; inspect run_metadata.json and trajectory_samples.jsonl")
    print(json.dumps({"success": True, "runDirectory": str(RUN_DIR), "model": agent.model,
                      "candidateCalls": len(candidates), "hermitChecks": len(checks),
                      "ontologyVersion": current.version}, ensure_ascii=False))
    return 0


try:
    raise SystemExit(main())
finally:
    if ORIGINAL_HERMES_HOME is None:
        os.environ.pop("HERMES_HOME", None)
    else:
        os.environ["HERMES_HOME"] = ORIGINAL_HERMES_HOME
    shutil.rmtree(TEMP_HOME, ignore_errors=True)
