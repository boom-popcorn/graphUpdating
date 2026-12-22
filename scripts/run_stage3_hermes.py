"""Run model perception, ontology evolution, and planning before human review.

Each role is a real Hermes ``AIAgent`` conversation with a role-specific MCP
allow-list. Model or validation failure stops the run; no fallback proposal or
graph write is allowed before the human decision.
"""
from __future__ import annotations

import json
import os
import re
import sys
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

EVENT_LOG = None
SAVED_ROLES = []


def emit(kind, role='', name='', payload=None):
    if EVENT_LOG is not None:
        try:
            EVENT_LOG.append(kind, stage=role, name=name, payload=payload)
        except Exception:
            # Evidence adapters must not change tool/model semantics.
            print('Event logging failed', file=sys.stderr)


def save_role(record):
    SAVED_ROLES.append(record)
    from mvp.run_events import atomic_json
    atomic_json(RUN_DIR / 'stage3_roles.json', SAVED_ROLES)
    emit('stage_end', record['role'], payload={'completed': record['completed'], 'fallbackUsed': record['fallbackUsed']})
    return record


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


def run_agent(AIAgent, registry, discovered, role, prompt, system, allow,
              allow_output_empty=False, record=True, attempt=1):
    """Run one real Hermes conversation.

    record=False keeps an intermediate correction attempt out of the final
    role products while its events and native trajectory stay as evidence.
    """
    messages = []
    emit('stage_start', role, payload={'provider': 'deepseek', 'model': 'deepseek-flash',
                                       'attempt': attempt})
    if not allow:
        from urllib.request import Request, urlopen
        messages = [{'role': 'system', 'content': system + '\nReturn only compact JSON. No tools are available. Never emit terminal or tool calls.'},
                    {'role': 'user', 'content': prompt}]
        payload = {'model': 'deepseek-flash', 'messages': messages,
                   'response_format': {'type': 'json_object'}, 'max_tokens': 32768, 'thinking': {'type': 'disabled'}}
        request = Request('https://api.deepseek.com/v1/chat/completions',
            data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ['DEEPSEEK_API_KEY']})
        with urlopen(request, timeout=180) as response:
            response_data = json.loads(response.read())
        from mvp.dual_lane import persist
        persist(RUN_DIR / ('planning_response_' + str(attempt) + '.json'), response_data)
        message = response_data['choices'][0]['message']
        messages.append(message)
        output = body(message.get('content', ''))
        if not output:
            raise RuntimeError('Planning model returned no JSON object')
        result = {'role': role, 'provider': 'deepseek', 'model': 'deepseek-flash',
                  'completed': True, 'sessionId': response_data.get('id'), 'systemPrompt': system,
                  'messages': messages, 'output': output, 'toolTrace': [], 'fallbackUsed': False,
                  'attempt': attempt}
        emit('model_message', role, payload={'value': message.get('content'), 'attempt': attempt})
        if record:
            return save_role(result)
        emit('stage_end', role, payload={'completed': True, 'attempt': attempt})
        return result
    def tool_start(call_id, name, args):
        emit('tool_call', role, name, {'callId': call_id, 'arguments': args})
    def tool_complete(call_id, name, args, result):
        emit('tool_result', role, name, {'callId': call_id, 'result': result})
        if name.endswith('__checkConsistency'):
            emit('check_result', role, name, result_json(result))
    # Step callbacks report model progress without exposing credentials or
    # duplicating every token. Full model messages are emitted once below.
    def model_step(api_call_count, previous_tool_round):
        emit('model_message', role, payload={'apiCallCount': api_call_count, 'progress': True})
    try:
        agent = AIAgent(provider="deepseek", model="deepseek-flash", base_url="https://api.deepseek.com/v1",
                        max_iterations=24, enabled_toolsets=["mcp-maritime-stage3"],
                        save_trajectories=False, quiet_mode=True, skip_memory=True,
                        skip_context_files=True, skip_background_review=True,
                        tool_start_callback=tool_start, tool_complete_callback=tool_complete,
                        step_callback=model_step)
        agent.tools = filter_tools(registry.get_definitions(set(discovered), quiet=True), allow)
        agent.valid_tool_names = {tool["function"]["name"] for tool in agent.tools}
        result = agent.run_conversation(prompt, system_message=system)
        messages = result.get("messages", [])
        for message in messages:
            if message.get('role') == 'assistant' and message.get('content'):
                emit('model_message', role, payload={'from': 'assistant', 'value': message['content']})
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
                      systemPrompt=system, toolSchemas=agent.tools, attempt=attempt)
        records[-1] = json.dumps(record, ensure_ascii=False)
        native.write_text("\n".join(records) + "\n", encoding="utf-8")
        role_record = {"role": role, "provider": "deepseek", "model": agent.model,
                "completed": bool(result.get("completed")), "sessionId": agent.session_id,
                "systemPrompt": system, "messages": messages, "toolTrace": calls(messages),
                "output": output, "fallbackUsed": False, "attempt": attempt}
        if record:
            return save_role(role_record)
        emit('stage_end', role, payload={'completed': role_record['completed'],
                                         'fallbackUsed': False, 'attempt': attempt,
                                         'intermediate': True})
        return role_record
    except Exception:
        raise


def filter_tools(tool_definitions, allow):
    allowed = set(allow)
    return [tool for tool in tool_definitions
            if any(tool.get("function", {}).get("name", "").endswith("__" + name) for name in allowed)]


def all_schema_problems(plan, PLAN, validate):
    """Collect every schema violation at once so one retry can fix them all."""
    from jsonschema import Draft202012Validator
    return [
        '$' + ''.join('[' + str(p) + ']' if isinstance(p, int) else '.' + p
                      for p in error.absolute_path) + ': ' + error.message
        for error in Draft202012Validator(PLAN).iter_errors(plan)
    ]


def bind_plan_inputs(plan, delta, ontology=None, graph=None):
    """Bind immutable source records; never let a planner rewrite perception."""
    if not isinstance(plan, dict):
        return plan
    plan = deepcopy(plan)
    for key, source in [('evidenceRecords', 'evidence'), ('textFacts', 'textFacts'),
                        ('temporalValues', 'temporalEntities')]:
        plan[key] = deepcopy(delta.get(source, []))
    attachments = []
    for item in plan.get('attachEvidence', []):
        if isinstance(item, dict) and isinstance(item.get('evidence'), list) and all(
                isinstance(e, str) for e in item['evidence']):
            attachments.extend({**item, 'evidence': e} for e in item['evidence'])
        else:
            attachments.append(item)
    plan['attachEvidence'] = attachments
    # Normalize common model aliases to the canonical plan contract.
    normalized_relations = []
    evidence_by_id = {item.get('id'): item for item in delta.get('evidence', [])}
    for relation in plan.get('assertRelations', []):
        relation = dict(relation)
        if relation.get('p') == 'validFromInstant' and (ontology is None or 'validFromInstant' not in ontology.object_properties):
            relation['p'] = 'hasInstant'
        if relation.get('p') == 'hasEvidence' and (ontology is None or 'hasEvidence' not in ontology.object_properties):
            event_id, evidence_id = relation.get('s'), relation.get('o')
            if evidence_id in evidence_by_id:
                plan['attachEvidence'].append({'event': event_id, 'evidence': evidence_id})
                continue
        normalized_relations.append(relation)
    plan['assertRelations'] = normalized_relations
    # Deterministic cleanup: the planner sometimes repeats a grounded fact on a
    # node whose type is outside the property's declared domain (e.g. putting
    # trajectoryPattern on a FishingEvent when its domain is State). When the
    # identical fact already exists on a type-legal node, drop only the illegal
    # duplicate. This is conservative: a value with no legal copy is left for
    # validate_plan to report, never silently discarded.
    if ontology is not None:
        individuals = plan.get('createIndividuals', [])
        types_by_id = {node.get('id'): {node.get('type')} for node in individuals if node.get('id')}
        if graph is not None:
            for node_id, node in graph.get('nodes', {}).items():
                types_by_id.setdefault(node_id, set()).update(node.get('types', []))
        declared_props = ontology.document.get('dataProperties', {})
        object_props = ontology.object_properties
        legal_values = {}
        for node in individuals:
            node_type = node.get('type')
            for key, value in node.get('properties', {}).items():
                signature = declared_props.get(key)
                if not signature or not ontology.is_subclass(node_type, signature.get('domain', '')):
                    continue
                legal_values.setdefault((key, json.dumps(value, sort_keys=True, ensure_ascii=False)), True)
        for node in individuals:
            node_type = node.get('type')
            for key in list(node.get('properties', {})):
                signature = declared_props.get(key)
                if not signature or ontology.is_subclass(node_type, signature.get('domain', '')):
                    continue
                value_key = (key, json.dumps(node['properties'][key], sort_keys=True, ensure_ascii=False))
                if legal_values.get(value_key):
                    del node['properties'][key]
        legal_relations = set()
        for relation in plan.get('assertRelations', []):
            signature = object_props.get(relation.get('p'))
            if not signature or not ontology.is_subclass(
                    next(iter(types_by_id.get(relation.get('s'), set())), None), signature.get('domain', '')):
                continue
            legal_relations.add((relation.get('p'), relation.get('o')))
        plan['assertRelations'] = [
            relation for relation in plan.get('assertRelations', [])
            if not (lambda signature: signature and not ontology.is_subclass(
                next(iter(types_by_id.get(relation.get('s'), set())), None), signature.get('domain', ''))
                and (relation.get('p'), relation.get('o')) in legal_relations)(object_props.get(relation.get('p')))
        ]
    attached = {(a.get('event'), a.get('evidence')) for a in plan['attachEvidence']}
    for node in plan.get('createIndividuals', []):
        node_id = node.get('id', '')
        if not node_id.startswith('OBS-'): continue
        evidence_id = node_id[4:]
        if evidence_id in evidence_by_id and (node_id, evidence_id) not in attached:
            plan['attachEvidence'].append({'event': node_id, 'evidence': evidence_id})
            attached.add((node_id, evidence_id))
    declared = set(plan.get('expectedSubgraph', []))
    declared.update(item.get('id') for item in plan.get('createIndividuals', []) if item.get('id'))
    declared.update(item.get('id') for item in plan.get('temporalValues', []) if item.get('id'))
    for relation in plan.get('assertRelations', []):
        declared.update(relation.get(key) for key in ('s', 'o') if relation.get(key))
    plan['expectedSubgraph'] = sorted(declared)
    if ontology is not None and graph is not None:
        updates = {}
        for fact in delta.get('textFacts', []):
            subject, key, value = fact.get('subject'), fact.get('predicate'), fact.get('value')
            declaration = ontology.document.get('dataProperties', {}).get(key)
            if not declaration or subject not in graph.get('nodes', {}): continue
            if not any(ontology.is_subclass(t, declaration['domain']) for t in graph['nodes'][subject].get('types', [])): continue
            datatype = declaration['datatype']
            # Perception emits JSON booleans as Python bool, while the ontology
            # declares these flags as xsd:string (unit "boolean"). Coerce them to
            # the exact strings SWRL stringEqual expects, instead of silently
            # dropping grounded facts before updateProperties is built.
            if isinstance(value, bool):
                if datatype in ('string', 'dateTime'):
                    value = 'true' if value else 'false'
                else:
                    continue
            if not ((datatype in ('string','dateTime') and isinstance(value,str)) or
                    (datatype == 'integer' and type(value) is int) or
                    (datatype == 'decimal' and type(value) in (int,float))): continue
            updates.setdefault(subject, {})[key] = value
        plan['updateProperties'] = [{'id': subject, 'properties': props} for subject, props in updates.items()]
        plan['expectedSubgraph'] = sorted(set(plan['expectedSubgraph']) | set(updates))
    return plan


def check_plan(plan, PLAN, validate, evolution_service, candidate, graph, delta,
               proposed_data_properties, proposed_classes, proposed_object_properties,
               current=None, infer_rules=None):
    """Run every plan gate without raising. Return (passed, report, problems).

    The three gates mirror the original strict checks exactly: PLAN schema,
    semantic validate_plan, and the requirement to use a proposed declaration.
    Returning problems instead of raising lets the caller feed them back to the
    model, the same way the ontology-evolution stage feeds violatedConstraints.
    """
    problems = []
    if not isinstance(plan, dict):
        return False, {}, ['plan must be a JSON object under key "plan"']
    schema_ok = True
    try:
        validate(plan, PLAN)
    except Exception as exc:
        schema_ok = False
        problems.append('schema validation failed: ' + str(exc))
        problems.extend(all_schema_problems(plan, PLAN, validate))
    report = {}
    if schema_ok:
        # validate_plan indexes fields directly; only run it on a structurally
        # valid plan so a bad field name becomes feedback instead of a crash.
        try:
            report = evolution_service.agent.validate_plan(
                plan, candidate, graph, delta, strict_data_properties=proposed_data_properties)
        except Exception as exc:
            problems.append('semantic validation error: ' + str(exc))
        problems.extend(report.get('suggestions', []))
    used_classes = {item.get('type') for item in plan.get('createIndividuals', [])}
    used_relations = {item.get('p') for item in plan.get('assertRelations', [])}
    used_properties = set(used_relations) & proposed_object_properties
    used_properties |= {key for item in plan.get('createIndividuals', [])
                        for key in item.get('properties', {}) if key in proposed_data_properties}
    used_properties |= {key for item in plan.get('updateProperties', []) for key in item.get('properties', {}) if key in proposed_data_properties}
    has_proposed_declarations = bool(proposed_classes or proposed_object_properties or proposed_data_properties)
    uses_proposed = bool((proposed_classes & used_classes) or used_properties)
    # Rule-driven updates are a legitimate way to use a proposal: a plan that
    # builds a grounded node from which a NEW rule derives a new class counts,
    # even if no createIndividuals literally declares that new class. This is
    # the schema-rule dual path the runtime is designed to support.
    rule_derived = set()
    if not uses_proposed and infer_rules is not None:
        try:
            current_rules = current.rules if current is not None else {}
            changed_rules = [rid for rid, rule in candidate.rules.items()
                             if current_rules.get(rid) != rule]
            preview = infer_rules(candidate, graph, plan, changed_rules)
            rule_derived = {a['type'] for a in preview.get('assertTypes', [])} | {
                r['p'] for r in preview.get('assertRelations', [])}
            uses_proposed = bool(rule_derived & (proposed_classes | proposed_object_properties))
        except Exception:
            uses_proposed = False
    if not has_proposed_declarations:
        uses_proposed = True
    if not uses_proposed:
        problems.append('the plan does not use any class, object property, or rule derivation introduced by proposedDeclarations')
    passed = bool(report.get('passed')) and uses_proposed and not problems
    return passed, report, list(dict.fromkeys(problems))


def correction_prompt(base_prompt, attempt, max_attempts, problems, previous_plan):
    """Build a retry prompt that hands the exact validation errors back to the model."""
    return (
        base_prompt
        + '\n\nYOUR PREVIOUS PLAN FAILED VALIDATION (correction ' + str(attempt)
        + ' of ' + str(max_attempts) + '). Fix every problem below and return the complete plan again '
        + 'with the exact same JSON shape (plan, dependencies, rollbackChain, rationale).\n'
        + 'Validation problems:\n' + json.dumps(problems, ensure_ascii=False)
        + '\nPrevious plan you produced (preserve its grounded content while fixing the problems):\n'
        + json.dumps(previous_plan, ensure_ascii=False)[:12000]
        + '\nUse exactly the required field names: attachEvidence items must use "event" and "evidence" '
        + '(not "id" or "evidenceId"); assertRelations use "s"/"p"/"o"; createIndividuals and '
        + 'assertTypes use "id"/"type"; closeStates use "id"/"validTo"; textFacts use '
        + '"predicate"/"span"/"quote"/"evidence". Do not invent tools and do not publish.'
    )


# Semantic perception accepts a few harmless field-name variants the model
# occasionally emits (e.g. observedModalities instead of modalities). Canonical
# keys are filled, never overwritten, and variant fields are kept as evidence.
PERCEPTION_ALIASES = {
    'modalities': ('observedModalities', 'observed_modalities', 'observationModalities'),
    'evidenceIds': ('evidence_ids', 'evidenceIDs', 'evidenceId'),
}


def normalize_perception(output):
    """Fill canonical keys from known aliases without dropping the original fields.

    Zero-cost guard: this runs entirely locally, so a benign naming slip never
    burns an extra model call, let alone aborts the run.
    """
    if not isinstance(output, dict):
        return output
    result = dict(output)
    for canonical, aliases in PERCEPTION_ALIASES.items():
        if result.get(canonical):
            continue
        for alias in aliases:
            value = result.get(alias)
            if value:
                result[canonical] = value
                break
    return result


def check_perception(assessment, evidence_ids):
    """Run the two semantic-perception gates without raising. Return (passed, problems)."""
    if not isinstance(assessment, dict):
        return False, ['semantic assessment must be a JSON object']
    problems = []
    seen = set(assessment.get('evidenceIds', []) or [])
    if seen != evidence_ids:
        missing = sorted(evidence_ids - seen)
        extra = sorted(seen - evidence_ids)
        if missing:
            problems.append('evidenceIds missing real ids: ' + json.dumps(missing, ensure_ascii=False))
        if extra:
            problems.append('evidenceIds contains ids not in this round: ' + json.dumps(extra, ensure_ascii=False))
    modalities = set(assessment.get('modalities', []) or [])
    if not {'trajectory', 'text'}.issubset(modalities):
        problems.append('modalities must include both "trajectory" and "text"; got '
                        + json.dumps(sorted(modalities), ensure_ascii=False)
                        + '. Use exactly the field name "modalities", not "observedModalities".')
    return (not problems), problems


def perception_correction_prompt(base_prompt, attempt, max_attempts, problems, previous_output):
    """Hand the exact semantic-perception validation errors back to the model."""
    return (
        base_prompt
        + '\n\nYOUR PREVIOUS SEMANTIC OUTPUT FAILED VALIDATION (correction ' + str(attempt)
        + ' of ' + str(max_attempts) + '). Fix every problem below and return the complete output '
        + 'again with the exact same JSON shape.\n'
        + 'Validation problems:\n' + json.dumps(problems, ensure_ascii=False)
        + '\nPrevious output you produced (preserve its grounded content while fixing the problems):\n'
        + json.dumps(previous_output, ensure_ascii=False)[:12000]
        + '\nUse exactly these top-level field names: "modalities" (an array containing "trajectory" '
        + 'and "text" — NOT "observedModalities"), "evidenceIds" (an array with every supplied '
        + 'evidence id), plus "vesselId", "areaId", "candidateAssessment", "semanticGaps". '
        + 'Ground every statement in the supplied facts and do not infer absent measurements.'
    )


def main() -> int:
    global EVENT_LOG
    from mvp.run_events import EventLog, atomic_json
    from mvp.io import read_json
    from mvp.agents import DecisionPlanningAgent, SemanticPerceptionAgent
    from mvp.ontology import OntologyModel
    from mvp.rule_runtime import infer as infer_rules
    from mvp.evolution import EvolutionService
    from mvp.mcp_server import PLAN, validate

    EVENT_LOG = EventLog(RUN_DIR)
    emit('run_start', payload={'caseId': 'narrative', 'reviewSource': 'web_human_ontology_review'})
    if not os.environ.get('DEEPSEEK_API_KEY'):
        raise RuntimeError('DEEPSEEK_API_KEY is not available to this run')
    SERVER['env']['DEEPSEEK_API_KEY'] = os.environ['DEEPSEEK_API_KEY']
    sys.path.insert(0, str(HERMES_SOURCE))
    from tools.mcp.discovery import register_mcp_servers
    from tools.registry import registry
    from run_agent import AIAgent

    profile = read_json(ROOT / 'web/narrative-case.json')
    allowed_inputs = {'data/observations_disguised.json', 'data/texts_R001.json'}
    if set(profile.get('input', {}).values()) != allowed_inputs:
        raise ValueError('Unsupported narrative input profile')
    raw = read_json(ROOT / profile['input']['observations'])
    raw['texts'] = read_json(ROOT / profile['input']['texts'])['texts']
    normalized = SemanticPerceptionAgent().perceive(raw)
    atomic_json(RUN_DIR / 'normalized_input.json', normalized)
    emit('change_sensed', 'semantic_perception', payload={
        'roundId': normalized.get('roundId'), 'vesselId': normalized.get('vesselId'),
        'modalities': normalized.get('modalities', []),
        'evidenceIds': [item['id'] for item in normalized.get('evidence', [])]})
    graph = read_json(GRAPH)
    current = EvolutionService(RUN_DIR, ROOT).agent.load_current()
    discovered = register_mcp_servers({'maritime-stage3': SERVER})
    ontology_skill = (ROOT / 'skills/ontology-concepts.md').read_text(encoding='utf-8')
    evolution_skill = (ROOT / 'skills/evolution-operators.md').read_text(encoding='utf-8')
    perception_skill = (ROOT / 'skills/semantic-perception.md').read_text(encoding='utf-8')
    planning_skill = (ROOT / 'skills/decision-planning.md').read_text(encoding='utf-8')
    feedback_skill = (ROOT / 'skills/feedback-loop.md').read_text(encoding='utf-8')
    roles = []

    if os.environ.get('HERMES_STAGE3_REUSE_CHECKED') == '1':
        session = read_json(RUN_DIR / 'run_session.json')
        proposal_id = session['proposalId']
        proposal = read_json(RUN_DIR / 'proposals' / (proposal_id + '.json'))
        if proposal.get('status') != 'PENDING_REVIEW' or not proposal.get('validation', {}).get('hermitResultUsed'):
            raise RuntimeError('Saved proposal is not checked')
        roles = read_json(RUN_DIR / 'stage3_roles.json')
        roles = [r for r in roles if r['role'] != 'decision_planning']
        SAVED_ROLES[:] = roles
        assessment = next(r['output'] for r in roles if r['role'] == 'semantic_perception')
        delta = dict(normalized, semanticAssessment=assessment)
    else:
        perception_prompt = (
            'Inspect the supplied normalized observations. Use queryState and getSubgraph for V-017. '
            'Return JSON with these EXACT top-level field names: vesselId, areaId, modalities, '
            'evidenceIds, candidateAssessment, semanticGaps. '
            'The modalities field MUST be an array containing "trajectory" and "text" — never call it '
            'observedModalities. The evidenceIds field MUST contain every evidence id supplied below. '
            'Ground every statement in supplied facts and preserve evidence IDs. '
            'Do not infer measurements that are absent. Input:\n' + json.dumps(normalized, ensure_ascii=False))
        evidence_ids = {item['id'] for item in normalized['evidence']}
        max_perception_attempts = 3  # initial attempt + up to two correction rounds
        semantic = None
        assessment = None
        perception_problems = []
        perception_passed = False
        for perception_attempt in range(1, max_perception_attempts + 1):
            attempt_prompt = (perception_prompt if perception_attempt == 1 else
                perception_correction_prompt(perception_prompt, perception_attempt - 1,
                                             max_perception_attempts - 1,
                                             perception_problems, assessment))
            semantic = run_agent(AIAgent, registry, discovered, 'semantic_perception',
                attempt_prompt, perception_skill + '\n' + ontology_skill,
                {'queryState', 'getSubgraph'}, record=False, attempt=perception_attempt)
            # Accept harmless field-name variants locally before judging. Keep the
            # normalized view on the role record so downstream stages see canonical keys.
            assessment = normalize_perception(semantic['output'])
            semantic['output'] = assessment
            perception_passed, perception_problems = check_perception(assessment, evidence_ids)
            emit('check_result', 'semantic_perception', 'validatePerception',
                 {'passed': perception_passed, 'attempt': perception_attempt,
                  'problems': perception_problems})
            if perception_passed:
                break
        if not perception_passed:
            raise RuntimeError('语义感知输出在 ' + str(max_perception_attempts) +
                ' 次尝试后仍未覆盖本轮真实证据与模态：' + json.dumps(perception_problems, ensure_ascii=False))
        save_role(semantic)
        roles.append(semantic)
        delta = deepcopy(normalized)
        delta['semanticAssessment'] = assessment
        emit('semantic_facts_constructed', 'semantic_perception', payload={
            'unknownSemantics': normalized.get('unknownSemantics', []),
            'textFacts': normalized.get('textFacts', []), 'assessment': assessment})

        evolution_prompt = (
            'Read listOntology and listOperators. Use the supplied deltaSemantics to identify ALL schema '
            'gaps demonstrated by this evidence, covering EVERY modality present (trajectory and text, '
            'and any other listed in modalities) and every distinct pattern in the facts — not just one. '
            'CRITICAL - do not stop after modeling a single pattern: if textFacts carry vessel identity, '
            'gear declarations, EO annotations, VHF responses, communication metadata, or suspicion reports, '
            'each such fact family that the current ontology cannot express needs its own declaration too. '
            'For each distinct semantic pattern, model it as EXACTLY ONE class (for example one circling '
            'trajectory class for all its evidence records, not one class per record); never several '
            'near-duplicate classes for the same pattern, and never skip a modality that has facts. When a '
            'new event concept is needed, add that class under Event; add properties and rules only when '
            'supported by supplied facts. Names and '
            'operator structure must come from the evidence, not a memorized scenario. Call generateCandidate '
            'with ontologyVersion 00, then checkConsistency with that exact proposalId and exact document. '
            'If validation fails, send the complete violatedConstraints back as feedback and regenerate at '
            'most twice. Stop only when HermiT and schema validation pass. Never publish. Return proposalId '
            'and consistency. Input:\n' + json.dumps({'deltaSemantics': delta}, ensure_ascii=False))
        evolution = run_agent(AIAgent, registry, discovered, 'ontology_evolution', evolution_prompt,
            ontology_skill + '\n' + evolution_skill + '\n' + feedback_skill,
            {'listOntology', 'listOperators', 'generateCandidate', 'checkConsistency'}, allow_output_empty=True)
        roles.append(evolution)
        checks = [result_json(item.get('result')) for item in evolution['toolTrace']
                  if item.get('kind') == 'tool_result' and item.get('name', '').endswith('__checkConsistency')]
        valid_check = next((item for item in reversed(checks)
                            if item.get('consistent') is True and item.get('hermitResultUsed') is True), None)
        if not valid_check or not valid_check.get('proposalId'):
            raise RuntimeError('模型提案没有通过 JSON Schema、引用完整性与 HermiT 校验')
        proposal_id = valid_check['proposalId']
        proposal = read_json(RUN_DIR / 'proposals' / (proposal_id + '.json'))
        if (proposal.get('provider') != 'deepseek'
                or not proposal.get('generation', {}).get('rawModelOutput', '').strip()
                or proposal.get('status') != 'PENDING_REVIEW'
                or proposal.get('validation', {}).get('consistent') is not True):
            raise RuntimeError('经校验的提案缺少真实 DeepSeek 原始生成记录')
        session_path = RUN_DIR / 'run_session.json'
        session = read_json(session_path) if session_path.is_file() else {}
        session.setdefault('runId', RUN_DIR.name)
        session.setdefault('startedAt', datetime.now(timezone.utc).isoformat())
        session.update(proposalId=proposal_id, proposalValidation=proposal['validation'])
        atomic_json(session_path, session)

    candidate = OntologyModel(proposal['candidate'])
    new_classes = sorted(set(candidate.classes) - set(current.classes))
    schema_gap = any(set(candidate.document.get(key, {})) - set(current.document.get(key, {}))
                     for key in ('classes', 'objectProperties', 'dataProperties'))
    if not schema_gap and os.environ.get('HERMES_STAGE3_REQUIRE_EVOLUTION') == '1':
        raise RuntimeError('模型提案未新增可用于本轮图谱写入的类或属性声明')
    if not schema_gap:
        emit('no_schema_gap', 'ontology_evolution', payload={
            'evidenceIds': [e['id'] for e in delta.get('evidence', [])],
            'baseOntologyVersion': current.version,
            'decision': 'reuse_existing_schema',
            'reason': proposal.get('document', {}).get('rationale', '现有本体已覆盖本批证据')})
    reference_plan = dict(planId='P-' + RUN_DIR.name, baseOntologyVersion=candidate.version,
        evidenceRecords=delta['evidence'], textFacts=delta.get('textFacts', []),
        temporalValues=delta.get('temporalEntities', []), createIndividuals=[], assertTypes=[],
        assertRelations=[], attachEvidence=[], closeStates=[], expectedSubgraph=[], ruleHits=[], threatSummary={})
    planning_prompt = (
        'Create the complete executable plan for this round from the grounded reference plan, '
        'semantic assessment, and checked candidate ontology. Keep all supported state, evidence, '
        'temporal values and grounded text facts unchanged. Model ONE semantic pattern as ONE single event '
        'individual (for example one circling event), then attach ALL evidence records of that same pattern '
        'to that single event via attachEvidence. Never create one separate node per evidence record for the '
        'same pattern; repeated observations of one pattern are evidence on ONE node, not multiple nodes. '
        'SWRL drafts cannot authorize executable rule hits or alerts. Leave ruleHits empty: after human publication and explicit rule activation, the deterministic runtime will derive supported type assertions and record verified hits before commit. Do not assert a definitive hostile identity. '
        'Use at least one class, object property, or data property introduced by proposedDeclarations when any are present; if there are no proposed declarations, reuse the existing ontology schema and do not invent a declaration. A plan that builds grounded nodes from which a new or changed rule derives a proposed class also counts as using the proposal. '
        'plan. If a proposed event class is present, create an event individual of that class; its class '
        'must be a subclass of Event. Every new individual must have evidence from evidenceRecords. '
        'attachEvidence may reference any individual you create in createIndividuals this round (an Event, a derived State such as CirclingState, or a derived Candidate); never attach evidence to pre-existing entities such as base states, devices, areas or instants. expectedSubgraph MUST be an array of string IDs, never objects. createIndividuals literal fields belong under properties, never attributes or dataProperties. Do not type evidenceRecords as graph nodes unless creating declared individuals. Keep the plan minimal and compact. '
        'Source evidenceRecords, textFacts and temporalValues are bound by the server from perception; you may leave these arrays empty. Never edit their source content. '
        'If the proposal only adds properties, use a grounded new State with applicable properties; no event or event evidence attachment is mandatory. Do not fabricate events to satisfy an attachment requirement. Do not recreate existing individuals to change their properties. '
        'CRITICAL - a State node must carry the grounded trajectory facts of that state. Whenever you create a State individual (including the grounded new State above), copy the supplied values into that State\'s own properties: speed (for example 0.7), the observed trajectoryPattern for this state (for example "circling" from the evidence), and every other candidate-declared data property the input supplies for this state (such as travelDistance, durationSeconds, timestamp). Use the exact data-property names declared in candidateOntology and preserve the supplied values. A State created with only id/type and empty properties is not acceptable: the deterministic rule runtime builds SWRL facts only from createIndividuals properties, so a property-less State makes every rule unsatisfiable and ruleHits will stay empty even after activation. '
        'CRITICAL - carry every grounded text property onto the node it describes. Before returning, check each declared data property in candidateOntology against the supplied textFacts: whenever the input supplies a value for a subject, that property name and value must be present in that subject\'s updateProperties (existing node) or in its properties object (new individual). Do not silently drop a supplied value because its JSON type differs from the declared datatype: a boolean fact for an xsd:string property must be written as the exact string "true" or "false", never a JSON boolean. A rule premise that reads an omitted property stays unsatisfiable even after activation, so completeness here decides whether rules such as R3 can fire. '
        'attachEvidence is a flat array of objects: [{"event":"EVENT-ID","evidence":"EVIDENCE-ID"}]. '
        'For multiple evidence IDs, repeat the event in separate objects; evidence is never an array. '
        'The exact plan JSON Schema is: ' + json.dumps(PLAN, ensure_ascii=False) + '\n' +
        'Use only candidate-declared classes and properties, and preserve textFacts exactly. Return JSON '
        'with plan, dependencies, rollbackChain, rationale. Do not execute or publish.\n' +
        json.dumps({'referencePlan': reference_plan, 'semanticAssessment': assessment,
                    'proposedDeclarations': {
                        'classes': new_classes,
                        'objectProperties': sorted(set(candidate.object_properties) - set(current.object_properties)),
                        'dataProperties': sorted(set(candidate.document.get('dataProperties', {})) - set(current.document.get('dataProperties', {}))),
                    }, 'candidateOntology': proposal['candidate'],
                    'deltaSemantics': delta}, ensure_ascii=False))
    proposed_classes = set(new_classes)
    proposed_object_properties = set(candidate.object_properties) - set(current.object_properties)
    proposed_data_properties = set(candidate.document.get('dataProperties', {})) - set(current.document.get('dataProperties', {}))
    evolution_service = EvolutionService(RUN_DIR, ROOT)
    max_plan_attempts = 3  # initial attempt + up to two correction rounds
    plan = None
    plan_report = None
    planning = None
    problems = []
    plan_passed = False
    for plan_attempt in range(1, max_plan_attempts + 1):
        attempt_prompt = (planning_prompt if plan_attempt == 1 else
            correction_prompt(planning_prompt, plan_attempt - 1, max_plan_attempts - 1,
                              problems, plan))
        planning = run_agent(AIAgent, registry, discovered, 'decision_planning',
            attempt_prompt, planning_skill + '\n' + evolution_skill, set(),
            record=False, attempt=plan_attempt)
        raw_plan = planning['output'].get('plan')
        from mvp.dual_lane import persist
        persist(RUN_DIR / ('planning_raw_plan_' + str(plan_attempt) + '.json'), raw_plan)
        plan = bind_plan_inputs(raw_plan, delta, candidate, graph)
        planning['output']['plan'] = plan
        planning['inputBinding'] = {'source': 'normalized_input.json',
                                   'fields': ['evidenceRecords', 'textFacts', 'temporalValues'],
                                   'attachmentExpansion': 'one evidence ID per attachment'}
        plan_passed, plan_report, problems = check_plan(
            plan, PLAN, validate, evolution_service, candidate, graph, delta,
            proposed_data_properties, proposed_classes, proposed_object_properties,
            current=current, infer_rules=infer_rules)
        emit('check_result', 'decision_planning', 'validatePlan',
             dict(plan_report, attempt=plan_attempt, planPassed=plan_passed,
                  problems=problems))
        emit('rule_inference', 'decision_planning', payload={
            'ruleHits': plan.get('ruleHits', []) if isinstance(plan, dict) else [],
            'planId': plan.get('planId') if isinstance(plan, dict) else None,
            'attempt': plan_attempt, 'planPassed': plan_passed})
        if plan_passed:
            break
    if not plan_passed:
        raise RuntimeError('决策规划计划在 ' + str(max_plan_attempts) +
            ' 次尝试后仍未通过校验：' + json.dumps(problems, ensure_ascii=False))
    # Only the accepted attempt becomes the recorded role; earlier corrections
    # remain in events.jsonl and the native trajectory as evidence.
    save_role(planning)
    roles.append(planning)
    atomic_json(RUN_DIR / 'stage3_plan.json', plan)
    atomic_json(RUN_DIR / 'plan_validation.json', plan_report)

    trace = [{'agent': role['role'], **item} for role in roles for item in role['toolTrace']]
    atomic_json(RUN_DIR / 'stage3_roles.json', roles)
    atomic_json(RUN_DIR / 'collaboration_trace.json', {
        'provider': 'deepseek', 'modelId': 'deepseek-flash',
        'timestampUtc': datetime.now(timezone.utc).isoformat(),
        'roles': [{'role': role['role'], 'sessionId': role['sessionId'], 'messages': role['messages']} for role in roles],
        'toolTrace': trace, 'completed': all(role['completed'] for role in roles)})
    metadata = {
        'status': 'awaiting_review', 'reviewSource': 'web_human_ontology_review',
        'proposalId': proposal_id, 'proposalProvider': proposal['provider'],
        'allRolesUseRealModel': all(role['provider'] == 'deepseek' and not role.get('fallbackUsed') for role in roles),
        'checksUseHermit': True, 'proposalConsistent': True, 'planValidated': plan_report['passed'],
        'ontologyVersion': current.version, 'candidateVersion': candidate.version,
        'graphBackend': 'run-local snapshot', 'roles': [role['role'] for role in roles],
        'updateLatencyMs': None, 'workflowElapsedMs': None, 'reviewWaitMs': None,
        'activeElapsedMs': None, 'ontologyVersionUnchanged': True,
        'calledTools': sorted({item['name'].split('__')[-1] for item in trace
                               if item.get('kind') == 'tool_call' and item.get('name')}),
    }
    atomic_json(RUN_DIR / 'run_metadata.json', metadata)
    print(json.dumps({'status': 'awaiting_review', 'runDirectory': str(RUN_DIR),
                      'proposalId': proposal_id, 'planValidated': plan_report['passed']}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        emit('run_error', payload={'error': f'{type(exc).__name__}: {exc}'})
        raise
