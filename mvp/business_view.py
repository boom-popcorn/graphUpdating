"""Project saved model/tool artifacts into the existing business presentation."""
import json
from pathlib import Path
from copy import deepcopy


def decode(value):
    if isinstance(value, dict) and isinstance(value.get('content'), list):
        return next((decode(v.get('text', '')) for v in value['content'] if v.get('type') == 'text'), {})
    if isinstance(value, str):
        if '<untrusted_tool_result' in value:
            value = value.split('\n', 1)[-1].split('</untrusted_tool_result>', 1)[0]
        # Hermes puts prose before an encoded {result: ...} envelope.
        for offset, char in enumerate(value):
            if char != '{': continue
            try:
                parsed, _ = json.JSONDecoder().raw_decode(value[offset:])
                return decode(parsed['result']) if isinstance(parsed, dict) and isinstance(parsed.get('result'), str) else parsed
            except ValueError:
                continue
        return {}
    return value if isinstance(value, dict) else {}


def build(events, artifacts):
    roles = artifacts.get('roles', [])
    metadata = artifacts.get('metadata', {})
    trace = [t for r in roles for t in r.get('toolTrace', [])]
    def results(name):
        return [decode(t.get('result')) for t in trace
                if t.get('kind') == 'tool_result' and (t.get('name') or '').endswith('__' + name)]
    executed = next((deepcopy(t['arguments'].get('plan', {})) for t in trace
                     if t.get('kind') == 'tool_call' and (t.get('name') or '').endswith('__executePlan')), {})
    executions = results('executePlan')
    body = executions[-1].get('execution', {}) if executions else {}
    checks = results('checkConsistency')
    ontology_check = checks[-1] if checks else {}
    candidate_results = results('generateCandidate')
    proposal = candidate_results[0] if candidate_results else {}
    # generateCandidate usually returns a full proposal document. Fall back to
    # its persisted proposal artifact, never infer declarations from the story.
    if artifacts.get('proposal'):
        proposal = artifacts['proposal']
    proposal = proposal.get('document', proposal)
    proposal = deepcopy(proposal)
    operators = proposal.get('operators', [])
    proposal['newClasses'] = [o for o in operators if o.get('operation') == 'addClass']
    proposal['newObjectProperties'] = [o for o in operators if o.get('operation') == 'addObjectProperty']
    proposal['newDataProperties'] = [o for o in operators if o.get('operation') == 'addDataProperty']
    proposal['newRules'] = [o.get('id') for o in operators if o.get('kind') == 'rule']
    normalized = deepcopy(artifacts.get('normalized', {}))
    if not normalized:
        normalized = {'evidence': executed.get('evidenceRecords', []),
                      'states': [n.get('properties', {}) | {'id': n['id']}
                                 for n in executed.get('createIndividuals', []) if n.get('type') == 'LoiteringState']}
    validation = artifacts.get('planValidation', {})
    initial = deepcopy(artifacts.get('initialGraph', {'nodes': {}, 'relations': []}))
    graph = deepcopy(initial)
    if body.get('success'):
        for node in executed.get('createIndividuals', []):
            graph.setdefault('nodes', {})[node['id']] = {'types': [node['type']], 'properties': node.get('properties', {})}
        graph.setdefault('relations', []).extend(executed.get('assertRelations', []))
        for close in executed.get('closeStates', []):
            if close['id'] in graph.get('nodes', {}):
                graph['nodes'][close['id']]['validTo'] = close['validTo']
    version = metadata.get('ontologyVersion') or executed.get('baseOntologyVersion')
    comparison = deepcopy(artifacts.get('comparison', body.get('comparison', {})))
    actual_fields = ('createdNodes', 'createdRelations', 'createdTypeAssertions', 'closedStates', 'attachedEvidence', 'registeredEvidence')
    if all(isinstance(body.get(k), (int, float)) for k in actual_fields):
        comparison['incrementalWrites'] = sum(body[k] for k in actual_fields)
        comparison['note'] = '增量写入为实际执行结果中六类操作计数之和；未提供全量重建估算。'
    report = {'status': 'COMMITTED' if body.get('success') else 'FAILED' if body.get('success') is False else metadata.get('status', 'RUNNING'), 'runId': artifacts.get('runId'),
              'deltaSemantics': normalized, 'updatePlan': executed, 'executionResult': body,
              'evolutionProposal': proposal, 'ontologyValidation': ontology_check,
              'planValidation': validation, 'ontologyVersion': version,
              'candidateVersion': '候选（未发布）', 'published': False,
              'comparison': comparison,
              'metricsMs': {'endToEnd': metadata.get('activeElapsedMs', metadata.get('workflowElapsedMs'))},
              'metadata': metadata, 'trace': events,
              'eventId': next((n['id'] for n in executed.get('createIndividuals', [])
                               if n.get('type', '').endswith('Event')), None)}
    report['comparison'].setdefault('note', '全量重建为估算；缺少实际字段时不计算。')
    return {'runId': artifacts.get('runId'), 'caseId': 'narrative', 'mode': 'standard',
            'report': report, 'graph': graph, 'initialGraph': initial}


def from_directory(directory, root):
    directory, root = Path(directory), Path(root)
    def read(name, default):
        file = directory / name
        if not file.is_file() or file.is_symlink() or file.stat().st_size > 8 * 1024 * 1024:
            return default
        try:
            return json.loads(file.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            return default
    saved = read('run_business.json', None)
    dual = (directory / 'pending_writes.json').exists()
    if isinstance(saved, dict) and saved.get('runId') == directory.name and not dual:
        return saved
    artifacts = {'runId': directory.name, 'roles': read('stage3_roles.json', []),
                 'metadata': read('run_metadata.json', {}), 'normalized': read('normalized_input.json', {}),
                 'planValidation': read('plan_validation.json', {}),
                 'initialGraph': json.loads((root / 'data/initial_graph.json').read_text(encoding='utf-8'))}
    if not artifacts['roles'] and not dual and not artifacts['normalized']:
        raise FileNotFoundError('业务快照尚未就绪，运行完成后可回放')
    from .run_events import read_events, sanitize
    events, cursor = [], 0
    while True:
        page = read_events(directory, cursor, 200)
        events.extend(page['events'])
        cursor = page['cursor']
        if not page['hasMore']:
            break
    result = build(events, artifacts)
    if dual:
        from .dual_lane import state
        lanes = state(directory, root)
        pending = read('pending_writes.json', {})
        proposal_directory = 'dual/proposals/' if lanes.get('legacyLayout') else 'proposals/'
        service_proposal = read(proposal_directory + lanes['proposalId'] + '.json', {})
        if not service_proposal:
            service_proposal = read('dual/proposals/' + lanes['proposalId'] + '.json', {})
        report = result['report']
        committed = pending['status'] == 'COMMITTED'
        report.update(ontologyVersion=lanes['publishedVersion'], candidateVersion=lanes['candidateVersion'],
                      published=lanes['publishedVersion'] == lanes['candidateVersion'],
                      status=pending['status'], evolutionProposal=service_proposal.get('document', {}),
                      ontologyValidation=lanes['validation'], dualLane=lanes)
        operators = lanes['operators']
        for key, operation in [('newClasses', 'addClass'), ('newObjectProperties', 'addObjectProperty'), ('newDataProperties', 'addDataProperty')]:
            report['evolutionProposal'][key] = [op for op in operators if op.get('operation') == operation]
        report['evolutionProposal']['newRules'] = [op['id'] for op in operators if op['kind'] == 'rule']
        result['graph'] = read('graph_snapshot.json', result['graph'])
        result['dualLane'] = lanes
        result['awaitingReview'] = pending['status'] == 'WAITING_REVIEW'
        if pending['items']:
            staged = pending['items'][0]
            report.update(updatePlan=staged['plan'], planValidation=staged['validation'])
        if committed:
            item = pending['items'][0]
            from .ontology import OntologyModel
            candidate = OntologyModel(service_proposal.get('candidate', {}))
            event_id = next((node['id'] for node in item['plan'].get('createIndividuals', [])
                             if candidate.is_subclass(node.get('type', ''), 'Event')), None)
            report.update(updatePlan=item['plan'], planValidation=item['validation'],
                          executionResult=item['execution']['execution'], eventId=event_id)
        report['metricsMs']['endToEnd'] = lanes['activeElapsedMs']
        report['metadata'].update(reviewSource='web_human_ontology_review', **{k: lanes[k] for k in ('reviewWaitMs', 'workflowElapsedMs', 'activeElapsedMs')})
    return sanitize(result, 1000000)
