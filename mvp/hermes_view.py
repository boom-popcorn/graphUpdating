"""Bounded, read-only access to local Hermes evidence. No model/runtime imports."""
import json
import re
from pathlib import Path

FILES = ('run_metadata.json', 'stage3_roles.json', 'collaboration_trace.json', 'trajectory_samples.jsonl')
RUN_ID = re.compile(r'[0-9]{8}-[0-9]{6}\Z')
MAX_FILE = 4 * 1024 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
MAX_TEXT = 20 * 1024


def run_path(root: Path, run_id: str) -> Path:
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('无效运行编号，应为 YYYYMMDD-HHMMSS')
    base = (root / 'reports' / 'hermes-stage3').resolve()
    path = base / run_id
    if path.is_symlink() or path.resolve().parent != base:
        raise ValueError('不允许读取运行目录以外的文件')
    return path


def list_runs(root: Path) -> dict:
    base = root / 'reports' / 'hermes-stage3'
    runs = []
    if base.is_dir():
        for item in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
            if RUN_ID.fullmatch(item.name) and item.is_dir() and not item.is_symlink():
                runs.append({'id': item.name, 'caseSample': (item / 'dual_ready.json').exists() and not (item / 'stage3_roles.json').exists(),
                             'files': {n: (item / n).is_file() for n in FILES}})
    return {'runs': runs, 'preferredRunId': next((r['id'] for r in runs if all(r['files'].values())), None)}


def _bounded(value, budget, truncated):
    if isinstance(value, str):
        raw = value.encode('utf-8')
        # Keep role/tool IDs, booleans-as-text and other structural labels even
        # after long prompts/results use the display budget.
        if len(raw) <= 2048:
            return value
        limit = min(MAX_TEXT, max(0, budget[0]))
        if len(raw) > limit:
            truncated[0] = True
            value = raw[:limit].decode('utf-8', errors='ignore') + '\n[已截断]'
        budget[0] = max(0, budget[0] - len(value.encode('utf-8')))
    elif isinstance(value, list):
        return [_bounded(v, budget, truncated) for v in value[:1000]]
    elif isinstance(value, dict):
        return {k: _bounded(v, budget, truncated) for k, v in list(value.items())[:1000]}
    return value


def read_run(root: Path, run_id: str) -> dict:
    path = run_path(root, run_id)
    if not path.is_dir():
        raise FileNotFoundError('暂无产物：运行目录不存在')
    result = {'runId': run_id, 'warnings': [], 'raw': {}}
    budget = [650 * 1024]
    for name, field, empty in zip(FILES, ('metadata', 'roles', 'collaboration', 'samples'), ({}, [], {}, [])):
        file = path / name
        try:
            if file.is_symlink() or file.resolve().parent != path.resolve():
                raise ValueError('文件不在运行目录内')
            with file.open('rb') as stream:
                payload = stream.read(MAX_FILE + 1)
            if len(payload) > MAX_FILE:
                raise ValueError('文件超过 4 MiB 读取上限')
            from .run_events import sanitize
            raw = sanitize(payload.decode('utf-8-sig'), MAX_FILE)
            value = [json.loads(line) for line in raw.splitlines() if line.strip()] if name.endswith('jsonl') else json.loads(raw)
            if not isinstance(value, type(empty)):
                raise ValueError('产物顶层数据类型不正确')
            truncated = [False]
            result[field] = _bounded(value, budget, truncated)
            raw_bytes = raw.encode('utf-8')
            result['raw'][name] = {'text': raw_bytes[:48*1024].decode('utf-8', errors='ignore'), 'truncated': len(raw_bytes) > 48*1024}
            if truncated[0]:
                result['warnings'].append(name + '：部分字段已截断')
        except (OSError, ValueError, UnicodeError) as exc:
            result[field] = empty
            result['warnings'].append(name + '：暂无产物或暂不可读（' + str(exc) + '）')
    if (path / 'pending_writes.json').exists():
        from .dual_lane import state
        lanes = state(path, root)
        result['dualLane'] = lanes
        result['metadata'] = {**result['metadata'], 'ontologyVersion': lanes['publishedVersion'],
                              'ontologyVersionUnchanged': lanes['publishedVersion'] == lanes['baseVersion'],
                              'reviewSource': 'web_human_ontology_review',
                              **{k: lanes[k] for k in ('reviewWaitMs', 'workflowElapsedMs', 'activeElapsedMs')}}
        result['warnings'].append('本体提案、人工决定、发布版本与图谱计划来自同一运行目录；此页只读取已保存的运行产物。')
    if len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > MAX_RESPONSE:
        raise ValueError('产物展示响应超过 2 MiB 上限')
    return result
