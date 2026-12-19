"""Outer web runner: preserve Hermes roles; add isolated narrative publication gate."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mvp.dual_lane import DualLane, now
from mvp.io import read_json
from mvp.run_events import EventLog
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-directory', type=Path, default=Path(os.environ.get('HERMES_STAGE3_RUN', '.')))
    parser.add_argument('--resume-only', action='store_true',
                        help='Resume a sealed human decision without starting a new model run')
    args = parser.parse_args()
    directory = args.run_directory.resolve()
    try:
        lane = DualLane(directory, ROOT)
        if args.resume_only:
            if not (directory / 'review_decision.json').is_file():
                raise ValueError('恢复运行需要已封存的人工决定')
            lane.administer(True)
        else:
            env = dict(os.environ)
            env['HERMES_STAGE3_RUN'] = str(directory)
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/run_stage3_hermes.py')],
                                    env=env, cwd=str(ROOT), check=False)
            if result.returncode:
                raise RuntimeError('DeepSeek 多智能体准备阶段失败；未打开审核门禁')

            delta = read_json(directory / 'normalized_input.json')
            plan = read_json(directory / 'stage3_plan.json')
            lane.prepare(delta, plan)
            decision_path = directory / 'review_decision.json'
            while not decision_path.is_file():
                time.sleep(.5)
            lane.administer(True)

        from mvp.run_events import atomic_json
        if 'delta' not in locals():
            delta = read_json(directory / 'normalized_input.json')
        decision = read_json(directory / 'review_decision.json')
        feedback = {'proposalId': decision['proposalId'], 'status': decision['status'],
                    'reviewer': decision['reviewer'], 'reason': decision['reason']}
        feedback_delta = dict(delta, feedback=feedback)
        service = lane.service
        lane.log.append('evolution_feedback', stage='ontology_evolution_feedback_round',
                        payload={'decision': feedback, 'sourceProposalId': decision['proposalId']})
        feedback_path = directory / 'evolution_feedback.json'
        recovered_feedback = feedback_path.is_file()
        if feedback_path.is_file():
            feedback_summary = read_json(feedback_path)
            provider_name = feedback_summary['provider']
            model_name = feedback_summary.get('generation', {}).get('model')
            raw_output = feedback_summary.get('generation', {}).get('rawModelOutput')
            feedback_validation = feedback_summary.get('validation', {})
            feedback_validated = (feedback_summary.get('status') == 'PENDING_REVIEW'
                                  and feedback_validation.get('consistent') is True
                                  and feedback_validation.get('hermitResultUsed') is True
                                  and isinstance(raw_output, str) and bool(raw_output.strip()))
        else:
            from mvp.evolution import CompatibleModel
            provider = CompatibleModel()
            provider_name, model_name = provider.name, provider.model
            lane.log.append('stage_start', stage='ontology_evolution_feedback_round',
                            payload={'provider': provider_name, 'model': model_name})
            feedback_record = service.submit(feedback_delta, lane.graph.snapshot(), provider, max_attempts=3)
            raw_output = feedback_record.get('generation', {}).get('rawModelOutput')
            lane.log.append('model_message', stage='ontology_evolution_feedback_round', payload={
                'provider': feedback_record.get('provider'), 'model': model_name, 'rawModelOutput': raw_output})
            lane.log.append('check_result', stage='ontology_evolution_feedback_round',
                            payload=feedback_record.get('validation', {}))
            feedback_summary = {'proposalId': feedback_record['id'], 'status': feedback_record['status'],
                                'provider': feedback_record['provider'], 'generation': feedback_record.get('generation'),
                                'validation': feedback_record.get('validation')}
            feedback_validation = feedback_summary.get('validation') or {}
            raw_output = feedback_summary.get('generation', {}).get('rawModelOutput')
            feedback_validated = (feedback_summary['status'] == 'PENDING_REVIEW'
                                  and feedback_validation.get('consistent') is True
                                  and feedback_validation.get('hermitResultUsed') is True
                                  and isinstance(raw_output, str) and bool(raw_output.strip()))
            if feedback_validated:
                atomic_json(feedback_path, feedback_summary)
            else:
                attempts_path = directory / 'evolution_feedback_attempts.json'
                attempts = read_json(attempts_path) if attempts_path.is_file() else []
                attempts.append(feedback_summary)
                atomic_json(attempts_path, attempts)
                lane.log.append('stage_end', stage='ontology_evolution_feedback_round',
                                payload={'completed': False, 'proposalId': feedback_record['id'],
                                         'status': feedback_record['status']})
                raise RuntimeError('人工决定已保存，但演化反馈提案未通过 HermiT；可重试已封存决定')

        if not feedback_validated:
            raise RuntimeError('保存的演化反馈记录未通过检查；不会标记工作流完成')

        roles = read_json(directory / 'stage3_roles.json')
        if not any(role.get('role') == 'ontology_evolution_feedback_round' for role in roles):
            roles.append({'role': 'ontology_evolution_feedback_round', 'provider': provider_name,
                          'model': model_name, 'completed': True, 'fallbackUsed': False,
                          'output': feedback_summary,
                          'messages': feedback_summary.get('generation', {}).get('messages', []), 'toolTrace': []})
            atomic_json(directory / 'stage3_roles.json', roles)
        lane.log.append('stage_end', stage='ontology_evolution_feedback_round',
                        payload={'completed': True, 'proposalId': feedback_summary['proposalId'],
                                 'status': feedback_summary['status'], 'recovered': recovered_feedback})
        metadata_path = directory / 'run_metadata.json'
        metadata = read_json(metadata_path)
        pending = read_json(directory / 'pending_writes.json')
        metadata.update(success=True, status='completed', decisionStatus=decision['status'],
                        published=pending['status'] == 'COMMITTED',
                        ontologyVersion=service.agent.load_current().version,
                        ontologyVersionUnchanged=service.agent.load_current().version == pending['baseVersion'],
                        feedbackProposalId=feedback_summary['proposalId'],
                        feedbackValidated=feedback_summary['status'] == 'PENDING_REVIEW')
        atomic_json(metadata_path, metadata)
        lane.log.append('run_end', payload={'success': True, 'status': pending['status'],
                                            'feedbackProposalId': feedback_summary['proposalId']})
        atomic_json(directory / 'dual_result.json', {'success': True, 'status': pending['status'],
                                                      'finishedAt': now()})

    except Exception as exc:
        EventLog(directory).append('run_error', payload={'error': str(exc), 'scope': 'ontology_evolution_run'})
        raise


if __name__ == '__main__': main()
