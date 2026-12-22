"""One local paid run at a time; web never loads model credentials."""
import json
import os
import subprocess
import threading
import sys
from datetime import datetime, timedelta
from pathlib import Path

from .hermes_view import run_path, list_runs
from .run_events import EventLog, atomic_json, read_events, sanitize

ACTIVE = {'queued', 'running', 'awaiting_review', 'review_recovery'}


class JobConflict(ValueError):
    pass


class RunJobs:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.job = None
        self.process = None

    def cases(self):
        return {'cases': [{'caseId': 'narrative', 'label': '伪装渔船 · V-017', 'enabled': True}]}

    def _restore(self):
        if self.job is not None:
            return
        for run in list_runs(self.root)['runs']:
            path = run_path(self.root, run['id']) / 'run_session.json'
            if path.is_file() and not path.is_symlink():
                try:
                    self.job = json.loads(path.read_text(encoding='utf-8'))
                    self.job.setdefault('runId', run['id'])
                    self.job.setdefault('status', 'running')
                    self.job.setdefault('cursor', 0)
                    return
                except (ValueError, OSError):
                    continue

    def current(self):
        with self.lock:
            self._restore()
            if self.job is None:
                preferred = list_runs(self.root)['preferredRunId']
                return {'runId': preferred, 'caseId': 'narrative', 'status': 'historical' if preferred else 'idle'}
            job = dict(self.job)
            directory = run_path(self.root, job['runId'])
            page = read_events(directory, max(0, job.get('cursor', 0)), 200)
            while page['events']:
                for e in page['events']:
                    if e['kind'] == 'review_request': job['status'] = 'awaiting_review'
                    elif e['kind'] == 'review_decision': job['status'] = 'running'
                    elif e['kind'] == 'run_start': job['status'] = 'running'
                    elif e['kind'] == 'run_end': job['status'] = 'completed' if e['payload'].get('success') else 'failed'
                    elif e['kind'] == 'run_error': job['status'] = 'failed'; job['error'] = e['payload'].get('error', '运行失败')
                    if e.get('stage'): job['stage'] = e['stage']
                job['cursor'] = page['cursor']
                if not page['hasMore']: break
                page = read_events(directory, job['cursor'], 200)
            if job['status'] in ACTIVE:
                pid = job.get('pid')
                # A restarted server honors the persisted PID lock. A dead
                # process becomes failed instead of blocking future jobs forever.
                if pid and not process_alive(pid) and not (directory / 'pending_writes.json').exists():
                    job['status'] = 'failed'; job['error'] = '运行进程已退出，保留部分事件供检查'
            if (directory / 'pending_writes.json').exists():
                from .dual_lane import state
                dual = state(directory, self.root)
                job['dualLane'] = dual
                if dual['workflowComplete']:
                    job['status'] = 'completed'
                elif dual['decision']:
                    job['status'] = 'running' if (process_alive(job.get('pid'))
                        or process_alive(job.get('adminPid'))) else 'review_recovery'
                    if job['status'] == 'review_recovery':
                        job['error'] = '人工决定已封存，等待重试已保存的发布与反馈步骤'
                else: job['status'] = 'awaiting_review'
            self.job = job
            result = sanitize(job)
            log = directory / 'process.log'
            if log.is_file():
                with log.open('rb') as stream:
                    stream.seek(max(0, log.stat().st_size - 16000))
                    result['logTail'] = sanitize(stream.read(16000).decode('utf-8', errors='replace'))
            return result

    def start(self, body):
        with self.lock:
            if body.get('caseId', 'narrative') != 'narrative':
                raise ValueError('此案例尚未启用')
            if body.get('confirmedCost') is not True:
                raise ValueError('请先确认 DeepSeek 模型调用及 token 费用')
            current = self.current()
            if current['status'] in ACTIVE or self.process is not None and self.process.poll() is None:
                raise JobConflict('已有运行进行中，请切换到同一次运行，不能重复启动')
            instant = datetime.now()
            directory = run_path(self.root, instant.strftime('%Y%m%d-%H%M%S'))
            while directory.exists():
                instant += timedelta(seconds=1)
                directory = run_path(self.root, instant.strftime('%Y%m%d-%H%M%S'))
            directory.mkdir(parents=True)
            self.job = {'runId': directory.name, 'caseId': 'narrative', 'label': '叙事案例 · V-017',
                        'status': 'queued', 'cursor': 0, 'protocol': 'dual_lane', 'startedAt': datetime.now().astimezone().isoformat()}
            atomic_json(directory / 'run_session.json', self.job)
            # Script resolves its own environment/key. Never read .env here.
            try:
                with (directory / 'process.log').open('wb') as output:
                    self.process = subprocess.Popen(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                        '-File', str(self.root / 'scripts/run_stage3_hermes.ps1'), '-RunDirectory', str(directory)],
                        cwd=str(self.root), stdout=output, stderr=subprocess.STDOUT,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.job.update(status='running', pid=self.process.pid)
                atomic_json(directory / 'run_session.json', self.job)
                threading.Thread(target=self._watch, args=(self.process, directory), daemon=True).start()
            except OSError as exc:
                self.job.update(status='failed', error='无法启动 Hermes 启动脚本')
                EventLog(directory).append('run_error', payload={'error': self.job['error']})
                atomic_json(directory / 'run_session.json', self.job)
                raise ValueError(self.job['error']) from exc
            return dict(self.job)

    def _watch(self, process, directory):
        code = process.wait()
        with self.lock:
            if self.job and self.job['runId'] == directory.name:
                state = self.current()
                if (state['status'] not in {'completed', 'failed', 'awaiting_review'} or code != 0) and not (directory / 'pending_writes.json').exists():
                    self.job.update(status='failed', error='运行失败，查看已保留的阶段事件')
                    EventLog(directory).append('run_error', payload={'error': self.job['error'], 'exitCode': code})
                atomic_json(directory / 'run_session.json', self.job)

    def review(self, run_id, decision):
        with self.lock:
            job = self.current()
            directory = run_path(self.root, run_id)
            if (directory / 'pending_writes.json').exists():
                from .dual_lane import write_decision, state
                dual = state(directory, self.root)
                if not dual['ready']: raise JobConflict('暂存初始化尚未结束，请稍后提交')
                if decision.get('status') not in {'approved', 'rejected'}: raise ValueError('本体提案决定必须为 approved 或 rejected')
                for field, limit in [('reviewer', 80), ('reason', 2000)]:
                    if not isinstance(decision.get(field), str) or not decision[field].strip() or len(decision[field]) > limit:
                        raise ValueError('请填写有效审核人及意见')
                value = {k: decision[k].strip() for k in ('proposalId', 'status', 'reviewer', 'reason') if k in decision}
                value['activateRules'] = decision.get('activateRules', [])
                value = write_decision(directory, value)
                # The run process consumes the decision and performs publication.
                # Only restart recovery starts a separate administrative process.
                if (not process_alive(job.get('pid')) and not (directory / 'dual_result.json').exists()
                        and not process_alive(job.get('adminPid'))):
                    with (directory / 'admin.log').open('ab') as output:
                        process = subprocess.Popen(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                            '-File', str(self.root / 'scripts/run_stage3_hermes.ps1'),
                            '-RunDirectory', str(directory), '-ResumeOnly'], cwd=str(self.root),
                            stdout=output, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    if job.get('runId') == run_id:
                        self.job.update(adminPid=process.pid, status='running')
                        atomic_json(directory / 'run_session.json', self.job)
                return {'accepted': True, 'runId': run_id, 'decision': value}
            if job.get('runId') != run_id or job['status'] != 'awaiting_review':
                raise JobConflict('此运行不在等待人工复核状态')
            if decision.get('status') not in {'confirmed', 'rejected'}:
                raise ValueError('复核状态必须为 confirmed 或 rejected')
            for field, limit in [('reviewer', 80), ('reason', 2000)]:
                if not isinstance(decision.get(field), str) or not decision[field].strip() or len(decision[field]) > limit:
                    raise ValueError('请填写有效复核人及意见')
            directory = run_path(self.root, run_id)
            if (directory / 'review_decision.json').exists():
                raise JobConflict('审核已经提交，禁止重复写入')
            value = {k: decision[k].strip() for k in ('status', 'reviewer', 'reason')}
            value['decidedAt'] = datetime.now().astimezone().isoformat()
            atomic_json(directory / 'review_decision.json', value)
            # Runner is the only events.jsonl writer: it emits review_decision
            # when it consumes this atomically published decision.
            return {'accepted': True, 'runId': run_id, 'decision': value}


def process_alive(pid):
    if not pid:
        return False
    if os.name == 'nt':
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle: return False
        try:
            status = ctypes.c_ulong()
            return bool(ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(status)) and status.value == 259)
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False
