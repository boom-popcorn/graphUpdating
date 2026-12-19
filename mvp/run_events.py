"""Append-only, sanitized execution events shared by runner and web adapters."""
import json
import re
import threading
from datetime import datetime
from time import perf_counter
from pathlib import Path

SENSITIVE = re.compile(r'api.?key|authorization|password|credential|secret|access.?token|environment', re.I)


def sanitize(value, limit=12000):
    if isinstance(value, dict):
        return {str(k): '[REDACTED]' if SENSITIVE.search(str(k)) else sanitize(v, limit)
                for k, v in list(value.items())[:200]}
    if isinstance(value, (list, tuple)):
        return [sanitize(v, limit) for v in value[:200]]
    if isinstance(value, str):
        value = re.sub(r'(?i)(?:sk-[a-z0-9_-]{12,}|bearer\s+[a-z0-9_.-]+)', '[REDACTED]', value)
        value = re.sub(r'(?i)((?:api[_-]?key|password|secret|access_token)\s*[=:]\s*)[^\s,;"\'}]+', r'\1[REDACTED]', value)
        return value[:limit] + ('\n[已截断]' if len(value) > limit else '')
    return value if value is None or isinstance(value, (int, float, bool)) else sanitize(str(value), limit)


class EventLog:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'events.jsonl'
        self.lock = threading.Lock()
        self.started = perf_counter()
        self.seq = 0
        if self.path.exists():
            for line in self.path.read_text(encoding='utf-8').splitlines():
                try:
                    self.seq = max(self.seq, json.loads(line)['seq'])
                except (ValueError, KeyError):
                    pass

    def append(self, kind, stage='', role='', name='', payload=None):
        from .dual_lane import run_lock
        with self.lock, run_lock(self.directory, 'events.lock'):
            first = None
            if self.path.exists():
                for line in self.path.read_text(encoding='utf-8').splitlines():
                    try:
                        row = json.loads(line)
                        if first is None: first = row
                        self.seq = max(self.seq, row['seq'])
                    except (ValueError, KeyError): pass
            elapsed = (perf_counter() - self.started) * 1000
            if first:
                elapsed = max(elapsed, (datetime.now().astimezone() - datetime.fromisoformat(first['ts'])).total_seconds() * 1000 + first['elapsedMs'])
            clean = sanitize(payload or {})
            event = {'seq': self.seq + 1, 'ts': datetime.now().astimezone().isoformat(),
                     'runId': self.directory.name, 'stage': stage, 'role': role or stage,
                     'kind': kind, 'name': name, 'payload': clean,
                     'elapsedMs': round(elapsed, 3)}
            if '[已截断]' in json.dumps(clean, ensure_ascii=False):
                event['truncated'] = True
            with self.path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(event, ensure_ascii=False) + '\n')
                stream.flush()
            self.seq += 1
            return event


def read_events(directory, after=0, limit=200):
    """Only read complete lines, bound each line and each response page."""
    path = Path(directory) / 'events.jsonl'
    rows = []
    if not path.is_file() or path.is_symlink():
        return {'events': [], 'cursor': after, 'hasMore': False}
    with path.open('rb') as stream:
        for line in stream:
            if len(line) > 2 * 1024 * 1024 or not line.endswith(b'\n'):
                continue
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if event.get('seq', 0) > after:
                if len(rows) >= limit:
                    return {'events': rows, 'cursor': rows[-1]['seq'], 'hasMore': True}
                rows.append(event)
    return {'events': rows, 'cursor': rows[-1]['seq'] if rows else after, 'hasMore': False}


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(sanitize(value, 1000000), ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
