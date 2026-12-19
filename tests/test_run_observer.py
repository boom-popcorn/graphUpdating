import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from mvp.run_events import EventLog, read_events, atomic_json
from mvp.run_jobs import RunJobs, JobConflict
from mvp.business_view import build, from_directory
from mvp.hermes_view import list_runs
from mvp.web_server import Handler


ROOT = Path(__file__).resolve().parents[1]


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / 'reports/hermes-stage3/20261210-120000'
        self.directory.mkdir(parents=True)

    def test_concurrent_events_sequence_redaction_and_partial_line(self):
        log = EventLog(self.directory)
        threads = [threading.Thread(target=lambda: log.append('model_message', payload={'apiKey':'secret','value':'sk-123456789abcdef','long':'a'*20000})) for _ in range(12)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        first=read_events(self.directory,0,5)
        self.assertEqual([e['seq'] for e in first['events']],list(range(1,6)))
        self.assertTrue(first['hasMore'])
        rows=read_events(self.directory,5,200)['events']
        self.assertEqual(len(rows),7)
        self.assertTrue(rows[0]['truncated'])
        self.assertEqual(rows[0]['payload']['apiKey'],'[REDACTED]')
        self.assertNotIn('sk-123456789abcdef',json.dumps(rows))
        with log.path.open('ab') as stream: stream.write(b'{partial')
        self.assertEqual(len(read_events(self.directory)['events']),12)

    def test_cost_confirmation_single_job_lock_and_decision_gate(self):
        jobs=RunJobs(self.root)
        with self.assertRaises(ValueError): jobs.start({'caseId':'narrative'})
        process=Mock(pid=12345)
        process.poll.return_value=None
        with patch('mvp.run_jobs.subprocess.Popen',return_value=process) as spawn, patch('mvp.run_jobs.threading.Thread'):
            job=jobs.start({'caseId':'narrative','confirmedCost':True})
            with patch('mvp.run_jobs.process_alive',return_value=True):
                with self.assertRaises(JobConflict): jobs.start({'caseId':'narrative','confirmedCost':True})
                with self.assertRaises(JobConflict): jobs.review(job['runId'],{'status':'confirmed','reviewer':'A','reason':'B'})
                directory=self.root/'reports/hermes-stage3'/job['runId']
                EventLog(directory).append('review_request',payload={'eventId':'E-1'})
                with self.assertRaises(ValueError): jobs.review(job['runId'],{'status':'confirmed','reviewer':'','reason':''})
                result=jobs.review(job['runId'],{'status':'rejected','reviewer':'张三','reason':'证据不足'})
                self.assertEqual(result['decision']['status'],'rejected')
                with self.assertRaises(JobConflict): jobs.review(job['runId'],{'status':'confirmed','reviewer':'A','reason':'B'})
                self.assertEqual(spawn.call_count,1)
                self.assertNotIn('DEEPSEEK_API_KEY',str(spawn.call_args))

    def test_default_is_latest_complete_not_fixed_id(self):
        for name in ('20261210-110000','20261210-130000'):
            directory=self.root/'reports/hermes-stage3'/name
            directory.mkdir()
            from mvp.hermes_view import FILES
            for file in FILES: (directory/file).write_text('{}',encoding='utf-8')
        self.assertEqual(list_runs(self.root)['preferredRunId'],'20261210-130000')

    def test_business_projection_real_fields_and_missing_confidence(self):
        value=from_directory(ROOT/'reports/hermes-stage3/20261209-170157',ROOT)
        report=value['report']
        self.assertEqual(report['eventId'],'EV-REVIEW-017')
        self.assertEqual(report['ontologyVersion'],'00')
        self.assertFalse(report['published'])
        self.assertEqual(report['executionResult']['createdNodes'],2)
        self.assertEqual(len(report['deltaSemantics']['evidence']),11)
        event=next(n for n in report['updatePlan']['createIndividuals'] if n['id']==report['eventId'])
        self.assertNotIn('confidence',event['properties'])
        self.assertNotIn('fullRebuildWritesEstimate',report['comparison'])
        empty=build([],{'roles':[],'runId':'none'})
        self.assertIsNone(empty['report']['metricsMs']['endToEnd'])

    def test_api_reads_and_foreign_origin_or_unconfirmed_run_cannot_spend(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with patch('mvp.run_jobs.subprocess.Popen') as spawn, patch(
                    'mvp.web_server.JOBS.start', side_effect=ValueError('missing confirmation')) as start:
                for method,path,body,headers,expected in [
                    ('GET','/api/runs/current',None,{},200),('GET','/api/cases',None,{},200),
                    ('GET','/api/runs',None,{},200),('GET','/api/runs/20261209-170157/business',None,{},200),
                    ('GET','/api/runs/20261209-170157/events',None,{},200),
                    ('POST','/api/run','{}',{'Content-Type':'application/json'},400),
                    ('POST','/api/run','{"confirmedCost":true}',{'Origin':'https://foreign.test','Content-Type':'application/json'},403),
                    ('POST','/api/evolution/propose','{}',{'Content-Type':'application/json'},404)]:
                    connection=HTTPConnection(*server.server_address)
                    connection.request(method,path,body=body,headers=headers)
                    response=connection.getresponse();self.assertEqual(response.status,expected);response.read();connection.close()
                spawn.assert_not_called();self.assertEqual(start.call_count, 1)
        finally:
            server.shutdown();server.server_close();thread.join(timeout=5)


if __name__=='__main__': unittest.main()
