"""Run-local staging and publication adapter. No model-facing administrative tools."""
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from .evolution import EvolutionService, digest
from .graph import GraphStore
from .io import read_json
from .mcp_server import Server, PLAN, validate
from .ontology import OntologyModel
from .run_events import EventLog


def now():
    return datetime.now(timezone.utc).isoformat()


def persist(path, value):
    """Authoritative executable artifacts must never be display-truncated."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


@contextmanager
def run_lock(directory, name='dual_lane.lock'):
    """OS lock releases on process death, including publication interruptions."""
    path = Path(directory) / name
    with path.open('a+b') as stream:
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            if path.stat().st_size == 0: stream.write(b'0'); stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        try: yield
        finally:
            stream.seek(0)
            if os.name == 'nt': msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else: fcntl.flock(stream, fcntl.LOCK_UN)


def call(server, name, arguments):
    result = server.dispatch('tools/call', {'name': name, 'arguments': arguments})
    if result.get('isError'): raise ValueError(str(result))
    return json.loads(result['content'][0]['text'])


class DualLane:
    def __init__(self, directory, root, checker=None):
        self.directory, self.root = Path(directory), Path(root)
        self.directory.mkdir(parents=True, exist_ok=True)
        # The model-generated proposal, its ontology versions, review record,
        # and graph snapshot all live in the same run directory.
        self.service = EvolutionService(self.directory, self.root, checker)
        path = self.directory / 'graph_snapshot.json'
        self.graph = GraphStore(read_json(path if path.exists() else self.root / 'data/initial_graph.json'))
        self.server = Server(self.graph, self.service)
        self.server.dispatch('initialize', {})
        self.log = EventLog(self.directory)

    def proposal(self):
        pending = read_json(self.directory / 'pending_writes.json')
        return read_json(self.service._path(pending['proposalId']))

    def execute(self, plan, delta, strict_data_properties=None):
        validate(plan, PLAN)
        report = self.service.agent.validate_plan(plan, self.service.agent.load_current(),
                                                  self.graph.snapshot(), delta,
                                                  strict_data_properties=strict_data_properties)
        self.log.append('check_result', stage='ontology_evolution', name='validatePlan', payload=report)
        if not report['passed']: raise ValueError(json.dumps(report, ensure_ascii=False))
        self.log.append('stage_start', stage='action_execution',
                        payload={'ontologyVersion': self.service.agent.load_current().version})
        self.log.append('tool_call', stage='action_execution', name='executePlan',
                        payload={'arguments': {'plan': plan}})
        result = call(self.server, 'executePlan', {'plan': plan})
        self.log.append('tool_result', stage='action_execution', name='executePlan',
                        payload={'result': result})
        if not result['execution']['success']: raise ValueError(str(result))
        persist(self.directory / 'graph_snapshot.json', self.graph.snapshot())
        self.log.append('graph_updated', stage='action_execution', payload={
            'planId': plan['planId'], 'ontologyVersion': self.service.agent.load_current().version,
            'execution': result['execution'], 'graphNodeCount': len(self.graph.snapshot().get('nodes', {}))})
        self.log.append('stage_end', stage='action_execution', payload={'completed': True})
        return result

    def route(self, plan, delta, proposal):
        validate(plan, PLAN)
        current = self.service.agent.load_current()
        candidate = OntologyModel(proposal['candidate'])
        added_data_properties = set(candidate.document.get('dataProperties', {})) - set(current.document.get('dataProperties', {}))
        report = self.service.agent.validate_plan(plan, current, self.graph.snapshot(), delta,
                                                  strict_data_properties=added_data_properties)
        if report['passed']:
            added_classes = set(candidate.classes) - set(current.classes)
            added_object_properties = set(candidate.object_properties) - set(current.object_properties)
            planned_types = {item.get('type') for item in plan.get('createIndividuals', [])}
            planned_relations = {item.get('p') for item in plan.get('assertRelations', [])}
            planned_data_properties = {key for item in plan.get('createIndividuals', [])
                                       for key in item.get('properties', {})}
            if ((added_classes & planned_types) or (added_object_properties & planned_relations)
                    or (added_data_properties & planned_data_properties)):
                raise ValueError('候选本体声明尚未人工批准；依赖该声明的计划必须暂存')
            result = self.execute(plan, delta)
            persist(self.directory / 'fast_result.json', {'plan': plan, 'validation': report, **result})
            self.log.append('fast_committed', payload={'plan': plan, **result, 'ontologyVersion': current.version})
            return 'FAST'
        # Test an identical plan against the base with only version fields rebased.
        # Candidate validation must also pass; actual type/domain/provenance errors
        # cannot be concealed by a failed base declaration check.
        rebased = deepcopy(plan)
        rebased['baseOntologyVersion'] = current.version
        for update in rebased.get('derivationUpdates', []): update['ontologyVersion'] = current.version
        base = self.service.agent.validate_plan(rebased, current, self.graph.snapshot(), delta,
                                                strict_data_properties=added_data_properties)
        checked = self.service.agent.validate_plan(plan, candidate, self.graph.snapshot(), delta,
                                                   strict_data_properties=added_data_properties)
        # A declaration-only probe isolates missing declarations from real errors:
        # retain current domains/ranges and add only candidate's new declarations.
        probe = deepcopy(current.document)
        probe["changeLog"] = deepcopy(candidate.document.get("changeLog", {}))
        for key in ('classes', 'objectProperties', 'dataProperties', 'rules'):
            probe[key] = {**candidate.document.get(key, {}), **current.document.get(key, {})}
        declaration_check = self.service.agent.validate_plan(rebased, OntologyModel(probe), self.graph.snapshot(), delta,
                                                             strict_data_properties=added_data_properties)
        if not checked['passed'] or not declaration_check['passed'] or base['passed']:
            raise ValueError('计划包含真实校验错误，禁止暂存: ' + json.dumps(checked if not checked['passed'] else base, ensure_ascii=False))
        path = self.directory / 'pending_writes.json'
        pending = read_json(path) if path.exists() else {
            'proposalId': proposal['id'], 'candidateVersion': candidate.version, 'baseVersion': current.version,
            'status': 'WAITING_REVIEW', 'items': [], 'decision': None, 'decidedAt': None, 'requestedAt': now()}
        if pending['status'] != 'WAITING_REVIEW' or pending['proposalId'] != proposal['id']:
            raise ValueError('暂存区已关闭或提案不匹配')
        if any(i['planId'] == plan['planId'] for i in pending['items']): raise ValueError('重复计划 ID')
        pending['items'].append({'planId': plan['planId'], 'plan': plan, 'delta': delta,
                                 'reason': '依赖候选版本新增声明或规则', 'validation': checked, 'baseValidation': base})
        persist(path, pending)
        self.log.append('writes_staged', payload={'proposalId': proposal['id'], 'count': len(pending['items']), 'planId': plan['planId']})
        return 'STAGED'

    def prepare(self, delta, plan):
        """Stage only the checked model proposal and its candidate-based plan."""
        if (self.directory / 'pending_writes.json').exists():
            raise ValueError('运行已存在暂存区，禁止重建；请恢复管理进程')
        session_path = self.directory / 'run_session.json'
        if not session_path.is_file():
            raise ValueError('缺少本轮会话记录，不能确定权威提案')
        session = read_json(session_path)
        proposal_id = session.get('proposalId')
        if not proposal_id:
            raise ValueError('本轮没有通过模型生成并完成 HermiT 校验的提案')
        current = self.service.agent.load_current()
        proposal_path = self.service._path(proposal_id)
        proposal = read_json(proposal_path)
        if (proposal.get('id') != proposal_id or proposal.get('provider') != 'deepseek'
                or not proposal.get('generation', {}).get('rawModelOutput', '').strip()
                or proposal.get('status') != 'PENDING_REVIEW'
                or proposal.get('validation', {}).get('consistent') is not True
                or proposal.get('validation', {}).get('hermitResultUsed') is not True
                or not proposal.get('candidate')):
            raise ValueError('权威提案缺少真实模型输出或通过的 HermiT 结果')
        if proposal.get('document') is None or proposal.get('baseDigest') != digest(current.document):
            raise ValueError('提案不是基于本轮当前本体生成，拒绝暂存')
        delta, plan = deepcopy(delta), deepcopy(plan)
        candidate = OntologyModel(proposal['candidate'])
        new_classes = set(candidate.classes) - set(current.classes)
        new_object_properties = set(candidate.object_properties) - set(current.object_properties)
        new_data_properties = set(candidate.document.get('dataProperties', {})) - set(current.document.get('dataProperties', {}))
        planned_types = {item.get('type') for item in plan.get('createIndividuals', [])}
        planned_relations = {item.get('p') for item in plan.get('assertRelations', [])}
        planned_data_properties = {key for item in plan.get('createIndividuals', [])
                                   for key in item.get('properties', {})}
        if not ((new_classes & planned_types) or (new_object_properties & planned_relations)
                or (new_data_properties & planned_data_properties)):
            raise ValueError('决策规划必须在图谱写入中使用至少一个本轮提案新增声明')
        self.route(plan, delta, proposal)
        persist(self.directory / 'review_request.json', {'proposalId': proposal_id, 'requestedAt': now()})
        # Publish the request only after candidate validation and durable staging.
        self.log.append('review_request', stage='human_review', payload={
            'proposalId': proposal_id, 'validation': proposal['validation'],
            'operators': proposal['document']['operators'], 'impact': proposal['impact']})
        persist(self.directory / 'dual_ready.json', {'ready': True})

    def administer(self, allow_admin_tools=False):
        if not allow_admin_tools: raise ValueError('管理进程必须显式启用 --allow-admin-tools')
        with run_lock(self.directory):
            # Reload after acquiring lock: restart/retry must not use stale snapshots.
            self.__init__(self.directory, self.root)
            pending = read_json(self.directory / 'pending_writes.json')
            decision = read_json(self.directory / 'review_decision.json')
            verify_decision(decision)
            if decision['proposalId'] != pending['proposalId']: raise ValueError('决定与提案不匹配')
            if pending['status'] in {'COMMITTED', 'DISCARDED'}: return
            pending.update(decision=decision, decidedAt=decision['decidedAt'])
            self.log.append('review_decision', stage='human_review', payload=decision)
            proposal = self.proposal()
            if decision['status'] == 'rejected':
                if proposal['status'] != 'REJECTED':
                    self.service.review(pending['proposalId'], 'rejected', decision['reviewer'], decision['reason'])
                pending['status'] = 'DISCARDED'
                persist(self.directory / 'pending_writes.json', pending)
                self.log.append('writes_discarded', payload={'count': len(pending['items'])})
            else:
                admin = Server(self.graph, self.service, allow_admin_tools=True)
                admin.dispatch('initialize', {})
                if proposal['status'] != 'PUBLISHED':
                    call(admin, 'publishApproved', {k: decision[k] for k in ('proposalId', 'status', 'reviewer', 'reason')})
                current = self.service.agent.load_current()
                if current.version != pending['candidateVersion']: raise ValueError('实际发布版本不匹配')
                session_path = self.directory / 'run_session.json'
                session = read_json(session_path)
                session['publishedProposalId'] = pending['proposalId']
                session['publishedOntologyVersion'] = current.version
                persist(session_path, session)
                self.log.append('ontology_published', payload={'baseVersion': pending['baseVersion'], 'ontologyVersion': current.version})
                pending['status'] = 'RELEASED'
                persist(self.directory / 'pending_writes.json', pending)
                base_ontology = read_json(self.service.agent.ontology_root / pending['baseVersion'] / 'ontology.json')
                strict_data_properties = (set(proposal['candidate'].get('dataProperties', {}))
                                          - set(base_ontology.get('dataProperties', {})))
                for item in pending['items']:
                    item['execution'] = self.execute(item['plan'], item['delta'], strict_data_properties)
                    persist(self.directory / 'pending_writes.json', pending)
                pending['status'] = 'COMMITTED'
                persist(self.directory / 'pending_writes.json', pending)
                self.log.append('writes_released', payload={'count': len(pending['items']), 'ontologyVersion': current.version})


def signature(value):
    return hashlib.sha256(json.dumps({k: v for k, v in value.items() if k != 'signature'}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def verify_decision(value):
    if value.get('status') not in {'approved', 'rejected'} or value.get('signature') != signature(value):
        raise ValueError('审核决定校验失败')


def write_decision(directory, value):
    with run_lock(directory):
        path = Path(directory) / 'review_decision.json'
        pending = read_json(Path(directory) / 'pending_writes.json')
        if value.get('proposalId') != pending['proposalId']: raise ValueError('必须审核当前提案 ID')
        if path.exists():
            previous = read_json(path)
            verify_decision(previous)
            if any(previous[k] != value[k] for k in ('proposalId', 'status', 'reviewer', 'reason')):
                raise ValueError('审核决定已封存，禁止修改')
            return previous
        if pending['status'] != 'WAITING_REVIEW': raise ValueError('暂存区不在等待审核状态')
        value = {**value, 'decidedAt': now()}
        value['signature'] = signature(value)
        persist(path, value)
        return value


def state(directory, root):
    directory = Path(directory)
    path = directory / 'pending_writes.json'
    if not path.exists(): return {'enabled': False}
    pending = read_json(path)
    service = EvolutionService(directory, Path(root))
    proposal_path = service._path(pending['proposalId'])
    legacy_layout = False
    if not proposal_path.is_file():
        legacy_service = EvolutionService(directory / 'dual', Path(root))
        legacy_path = legacy_service._path(pending['proposalId'])
        if not legacy_path.is_file():
            raise FileNotFoundError('本轮提案记录不存在')
        service, proposal_path, legacy_layout = legacy_service, legacy_path, True
    proposal = read_json(proposal_path)
    current = service.agent.load_current()
    requested = datetime.fromisoformat(pending['requestedAt'])
    decision_path = directory / 'review_decision.json'
    decision = read_json(decision_path) if decision_path.exists() else None
    until = datetime.fromisoformat(decision['decidedAt']) if decision else datetime.now(timezone.utc)
    wait = max(0, (until - requested).total_seconds() * 1000)
    fast = read_json(directory / 'graph_snapshot.json') if (directory / 'graph_snapshot.json').exists() else {}
    session_path = directory / 'run_session.json'
    if session_path.exists():
        started = datetime.fromisoformat(read_json(session_path).get('startedAt') or pending['requestedAt'])
    else:
        event_path = directory / 'events.jsonl'
        first = {}
        if event_path.exists():
            with event_path.open(encoding='utf-8') as stream:
                first = json.loads(stream.readline())
        started = datetime.fromisoformat(first['ts']) if first.get('ts') else requested
    result_path = directory / 'dual_result.json'
    finished = datetime.fromisoformat(read_json(result_path)['finishedAt']) if result_path.exists() else datetime.now(timezone.utc)
    workflow = max(wait, (finished - started).total_seconds() * 1000)
    feedback_path = directory / 'evolution_feedback.json'
    result_path = directory / 'dual_result.json'
    result_record = read_json(result_path) if result_path.is_file() else {}
    workflow_complete = (result_record.get('success') is True and
                         (feedback_path.is_file() or legacy_layout))
    return {'enabled': True, 'ready': (directory / 'dual_ready.json').exists(),
            'legacyLayout': legacy_layout, 'workflowComplete': workflow_complete,
            'proposalId': proposal['id'], 'proposalStatus': proposal['status'], 'status': pending['status'],
            'publishedVersion': current.version, 'baseVersion': pending['baseVersion'], 'candidateVersion': pending['candidateVersion'],
            'pendingCount': len(pending['items']) if pending['status'] in {'WAITING_REVIEW', 'RELEASED'} else 0,
            'itemCount': len(pending['items']), 'items': [{'planId': i['planId'], 'reason': i['reason'],
                'plan': i['plan'], 'validation': i['validation'], 'baseValidation': i['baseValidation']}
                for i in pending['items']],
            'operators': proposal['document']['operators'], 'rationale': proposal['document']['rationale'],
            'modelOutput': proposal.get('generation', {}).get('rawModelOutput'),
            'impact': proposal['impact'], 'validation': proposal['validation'],
            'decision': decision, 'reviewWaitMs': wait, 'workflowElapsedMs': workflow, 'activeElapsedMs': max(0, workflow - wait),
            'timedOut': not decision and wait >= float(os.getenv('HERMES_STAGE3_REVIEW_TIMEOUT', '600')) * 1000,
            'counts': {key: {'base': len(read_json(service.agent.ontology_root / pending['baseVersion'] / 'ontology.json').get(key, {})), 'candidate': len(proposal['candidate'].get(key, {}))} for key in ('classes', 'objectProperties', 'dataProperties', 'rules')},
            'fastCommitted': int((directory / 'fast_result.json').exists()), 'graphNodeCount': len(fast.get('nodes', {}))}
