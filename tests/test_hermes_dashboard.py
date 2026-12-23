"""Read-only presentation API boundary and regression checks."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from mvp.hermes_view import FILES, MAX_RESPONSE, list_runs, read_run
from mvp.web_server import Handler


class HermesDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.run = self.root / 'reports/hermes-stage3/20261222-162244'
        self.run.mkdir(parents=True)

    def test_missing_empty_partial_and_malformed_artifacts(self):
        self.assertEqual(list_runs(self.root)['runs'][0]['id'], self.run.name)
        value = read_run(self.root, self.run.name)
        self.assertEqual(value['metadata'], {})
        self.assertEqual(len(value['warnings']), 4)
        (self.run / FILES[0]).write_text('{bad', encoding='utf-8')
        (self.run / FILES[1]).write_text('{}', encoding='utf-8')
        self.assertEqual(read_run(self.root, self.run.name)['roles'], [])
        with self.assertRaises(FileNotFoundError):
            read_run(self.root, '20261209-000000')

    def test_traversal_absolute_and_encoded_ids_rejected(self):
        for run_id in ('../private', 'C:/Windows', '20261222-162244/..', '%2e%2e', '20261209170157', ''):
            with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                read_run(self.root, run_id)

    def test_bounded_text_and_raw_preserve_truncation_marker(self):
        (self.run / FILES[1]).write_text(json.dumps([{'systemPrompt':'海'*50000, 'messages':[{'from':'human','value':'x'*50000}]}]), encoding='utf-8')
        value = read_run(self.root, self.run.name)
        self.assertIn('[已截断]', value['roles'][0]['systemPrompt'])
        self.assertTrue(value['raw'][FILES[1]]['truncated'])
        self.assertLess(len(json.dumps(value, ensure_ascii=False).encode('utf-8')), MAX_RESPONSE)

    def test_http_readonly_assets_and_errors_no_harness_execution(self):
        server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch('mvp.web_server.JOBS.start', side_effect=AssertionError('GET requests must stay read-only')):
                for path, status in [('/api/hermes/runs',200),('/api/hermes/run?id=20261222-162244',200),
                                     ('/api/hermes/run?id=%2e%2e%2f',400),('/api/hermes/run?id=%252e%252e',400),
                                     ('/hermes.css',200),('/hermes.js',200),('/narrative-case.json',200),('/',200)]:
                    with self.subTest(path=path):
                        connection=HTTPConnection(*server.server_address)
                        connection.request('GET',path)
                        response=connection.getresponse()
                        self.assertEqual(response.status,status)
                        self.assertEqual(response.getheader('Cache-Control'),'no-store')
                        self.assertTrue(response.read())
                        connection.close()
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
