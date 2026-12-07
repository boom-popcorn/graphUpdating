from __future__ import annotations

from datetime import datetime, timezone, timedelta
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import json
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from mvp.io import write_json
from mvp.web_server import Handler, stream_metrics, tail_jsonl
from mvp.harness import Harness
from mvp.streaming import StreamProcessor


class StreamDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.environment = patch.dict('os.environ', {'MARITIME_STREAM_OUTPUT': str(self.output)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_missing_report_is_empty_and_old_report_is_historical(self):
        self.assertEqual(stream_metrics()['session']['status'], 'empty')
        write_json(self.output / 'summary.json', {'targetMet': True, 'p95ArrivalToCommitMs': 2500})
        result = stream_metrics()
        self.assertEqual(result['session']['status'], 'archived')
        self.assertTrue(result['session']['historical'])
        self.assertEqual(result['recentMessages'], [])

    def test_jsonl_tail_ignores_partial_writes_and_bounds_input(self):
        path = self.output / 'metrics.jsonl'
        path.write_bytes(b'\n'.join(json.dumps({'n': i}).encode() for i in range(100)) + b'\n{"n":')
        self.assertEqual([r['n'] for r in tail_jsonl(path, 3, 50)], [97,98,99])
        path.write_bytes(b'broken\n{"n":1}\n{"n":2')
        self.assertEqual(tail_jsonl(path), [{'n': 1}])

    def test_running_telemetry_contains_real_messages_and_windows_without_payload(self):
        project = Path(__file__).resolve().parents[1]
        state = self.output / 'state'
        shutil.copytree(project / 'ontology/00', state / 'ontology/00')
        harness = Harness(state, {'nodes': {}, 'relations': []})
        processor = StreamProcessor(harness, self.output, window_seconds=10, slide=2)
        try:
            processor.ingest({'id':'source-1','timestamp':datetime.now(timezone.utc).isoformat(),
                              'source':'AIS','subject':'V-017',
                              'payload':{'speedKn':.8,'sensorPrivateField':'not for telemetry'}})
            processor.write_telemetry(force=True)
            data = stream_metrics()
            self.assertEqual(data['session']['status'],'running')
            self.assertEqual(data['summary']['received'],1)
            self.assertEqual(data['recentMessages'][0]['id'],'source-1')
            self.assertEqual(len(data['activeWindows']),5)
            self.assertTrue(all(w['status']=='collecting' for w in data['activeWindows']))
            self.assertNotIn('sensorPrivateField',json.dumps(data))
            processor.recent_messages.clear()
            processor.write_telemetry()  # throttled: the last published snapshot remains intact.
            self.assertEqual(len(stream_metrics()['recentMessages']),1)
            previous = (self.output / 'telemetry.json').read_bytes()
            with patch('mvp.streaming.write_json', side_effect=PermissionError(13, 'locked')):
                with self.assertLogs('mvp.streaming', level='WARNING'):
                    processor.write_telemetry(force=True)
            self.assertEqual((self.output / 'telemetry.json').read_bytes(),previous)
            self.assertEqual(processor._telemetry_write_failures,1)
            processor.write_telemetry(force=True)
            self.assertEqual(json.loads((self.output / 'telemetry.json').read_text(encoding='utf-8'))['telemetryWriteFailures'],1)
            with patch('mvp.streaming.write_json', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    processor.write_telemetry(force=True)
        finally:
            processor.close(flush=False)
        self.assertEqual(stream_metrics()['session']['status'],'stopped')

    def test_live_report_never_uses_old_acceptance_and_stale_state_is_explicit(self):
        write_json(self.output / 'summary.json', {'received': 999, 'targetMet': True})
        now = datetime.now(timezone.utc)
        runtime = {'runId': 'new-run', 'startedAt': now.isoformat(), 'updatedAt': now.isoformat(),
                   'state': 'running', 'summary': {'received': 3, 'targetMet': False},
                   'recentMessages': [{'source':'AIS','subject':'V-017'}]}
        write_json(self.output / 'telemetry.json', runtime)
        (self.output / 'metrics.jsonl').write_text('{"runId":"old-run"}\n{"runId":"new-run"}\n', encoding='utf-8')
        result = stream_metrics()
        self.assertEqual(result['summary']['received'], 3)
        self.assertEqual(result['session']['status'], 'running')
        self.assertEqual(result['recentWindows'], [{'runId':'new-run'}])
        runtime['updatedAt'] = (now - timedelta(seconds=10)).isoformat()
        write_json(self.output / 'telemetry.json', runtime)
        self.assertEqual(stream_metrics()['session']['status'], 'stale')
        runtime.update(state='completed', startedAt=(now + timedelta(seconds=10)).isoformat())
        write_json(self.output / 'telemetry.json', runtime)
        self.assertEqual(stream_metrics()['summary']['received'], 3)

    def test_readonly_endpoint_and_assets_are_served_without_running_case(self):
        server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path, mime in [('/api/stream-metrics','application/json'), ('/stream.js','text/javascript'),
                               ('/stream.css','text/css'), ('/','text/html'), ('/guide','text/html'),
                               ('/guide-stream.png','image/png'), ('/guide-playback.png','image/png')]:
                connection = HTTPConnection(*server.server_address)
                try:
                    connection.request('GET',path)
                    response = connection.getresponse()
                    self.assertEqual(response.status,200)
                    self.assertIn(mime,response.getheader('Content-Type'))
                    self.assertTrue(response.read())
                finally:
                    connection.close()
            self.assertEqual(list(self.output.iterdir()), [])
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
