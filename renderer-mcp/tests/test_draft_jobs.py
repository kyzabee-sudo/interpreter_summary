"""Offline draft-job regression tests: provider, clock, and storage are synthetic."""
import asyncio
import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from app import drafting as D
from app.config import Config
from app.draft_jobs import DraftJobs, Records, STALE_SECONDS, RETENTION_SECONDS
from app.storage import ArtifactStore
from test_drafting import CONFIG, SYNTHETIC


class AtomicRecords:
    """In-memory stand-in for the cloud create-if-absent contract."""
    def __init__(self):
        self.data = {}
        self.lock = threading.Lock()
        self.fail_claim = False
        self.fail_result = False

    def read(self, job_id, name):
        with self.lock:
            v = self.data.get((job_id, name))
            return json.loads(v) if v else None

    def create(self, job_id, name, obj):
        with self.lock:
            if (name == 'claim' and self.fail_claim) or (name == 'result' and self.fail_result):
                raise OSError('unlogged private string')
            if (job_id, name) in self.data:
                return False
            self.data[job_id, name] = json.dumps(obj)
            return True


def spec(**kw):
    return D.DraftInput.model_validate(dict(SYNTHETIC, **kw))


class TestDraftJobs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = Config(jobs_dir=Path(self.temp.name), allow_no_auth=True, auth_token='', gcs_bucket='')
        self.store = ArtifactStore(self.cfg)
        self.records = AtomicRecords()
        self.secret = b'unit-test-signing-secret'
        self.job = uuid.uuid4().hex

    def manager(self, **kw):
        return DraftJobs(self.cfg, self.store, CONFIG, self.secret, records=self.records, **kw)

    def wait(self, manager, state='done'):
        for _ in range(100):
            out = manager.status(self.job)
            if out['state'] == state:
                return out
            time.sleep(.01)
        self.fail(f'job did not reach {state}: {out}')

    def test_caller_timeout_lost_ack_and_cold_instance_recover_without_second_call(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []
        async def blocked(s, c):
            calls.append(s)
            entered.set()
            await asyncio.to_thread(release.wait, 5)
            return {'status':'draft_only','usage':{'thinking_tokens':35},'rows':['synthetic']}
        a = self.manager(); b = self.manager()
        with patch.object(D, 'generate', blocked):
            try:
                # Returns before the slow call completes, without waiting on provider.
                queued = a.start(spec(), self.job)
                self.assertEqual(queued['state'], 'queued')
                self.assertTrue(entered.wait(1))
                # Caller lost ack; it can poll from another instance or safely
                # resubmit exactly the same ID + input, without new provider work.
                self.assertEqual(b.status(self.job)['state'], 'running')
                self.assertEqual(b.start(spec(), self.job)['state'], 'running')
                with self.assertRaisesRegex(D.DraftError, 'different request'):
                    b.start(spec(editorial_direction='different'), self.job)
                with self.assertRaisesRegex(D.DraftError, 'Another script draft'):
                    a.start(spec(), uuid.uuid4().hex)
            finally:
                release.set()
            out = self.wait(b)
            self.assertEqual(out['result']['usage']['thinking_tokens'],35)
            self.assertEqual(b.start(spec(), self.job), out)
            self.assertEqual(len(calls),1)
            self.assertNotIn(SYNTHETIC['source_pages'][0]['text'], json.dumps(self.records.read(self.job,'claim')))
            self.assertNotIn(CONFIG.api_key, json.dumps(self.records.read(self.job,'claim')))

    def test_claim_storage_failure_never_bills(self):
        a = self.manager(); self.records.fail_claim = True
        with patch.object(D,'generate', side_effect=AssertionError('unexpected provider call')) as mock:
            with self.assertRaisesRegex(D.DraftError,'durable draft claim'):
                a.start(spec(),self.job)
            self.assertFalse(mock.called)
            self.assertEqual(a.status(self.job)['state'],'not_found')

    def test_claim_stays_after_uncertain_worker_or_result_failure(self):
        a = self.manager(); self.records.fail_result = True
        calls = []
        async def success(s,c):
            calls.append(1); return {'status':'draft_only'}
        with patch.object(D,'generate',success):
            a.start(spec(),self.job)
            for _ in range(100):
                if not a._busy: break
                time.sleep(.01)
            self.assertFalse(a._busy)
            self.assertEqual(len(calls),1)
            now = time.time()
            with patch('app.draft_jobs.time.time', return_value=now+STALE_SECONDS+1):
                self.assertEqual(self.manager().status(self.job)['state'],'unknown')
                self.assertEqual(self.manager().start(spec(),self.job)['state'],'unknown')
            with patch('app.draft_jobs.time.time', return_value=now+RETENTION_SECONDS+1):
                self.assertEqual(a.status(self.job)['state'],'expired')
                self.assertEqual(a.start(spec(),self.job)['state'],'expired')
            self.assertEqual(len(calls),1)

    def test_half_hour_unknown_deadline_without_rebilling(self):
        a=self.manager(); self.records.fail_result=True; calls=[]
        async def success(s,c): calls.append(1);return {'status':'draft_only'}
        long=spec(source_pages=[dict(page=i+1,text='x'*2000) for i in range(100)])
        with patch.object(D,'generate',success):
            a.start(long,self.job)
            for _ in range(100):
                if not a._busy:break
                time.sleep(.01)
            self.assertFalse(a._busy)
            now=time.time()
            with patch('app.draft_jobs.time.time',return_value=now+D.PROVIDER_TIMEOUT_SECONDS-1):
                self.assertEqual(a.status(self.job)['state'],'running')
                self.assertEqual(a.start(long,self.job)['state'],'running')
            with patch('app.draft_jobs.time.time',return_value=now+STALE_SECONDS+1):
                self.assertEqual(a.status(self.job)['state'],'unknown')
                self.assertEqual(a.start(long,self.job)['state'],'unknown')
            self.assertEqual(calls,[1])

    def test_lost_result_write_ack_retries_storage_not_provider(self):
        a=self.manager(); calls=[]; writes=[]
        original=self.records.create
        def lost_ack(job_id,name,obj):
            outcome=original(job_id,name,obj)
            if name=='result':
                writes.append(outcome)
                if outcome: raise TimeoutError('write acknowledgment lost')
            return outcome
        async def success(s,c):
            calls.append(1); return {'status':'draft_only','usage':{'total_tokens':25}}
        with patch.object(self.records,'create',lost_ack), patch.object(D,'generate',success):
            a.start(spec(),self.job)
            out=self.wait(self.manager())
            for _ in range(100):
                if not a._busy: break
                time.sleep(.01)
            self.assertEqual(writes,[True,False])
            self.assertEqual(out['result']['usage']['total_tokens'],25)
            self.assertEqual(a.start(spec(),self.job),out)
            self.assertEqual(calls,[1])

    def test_provider_error_persisted_no_retry_and_no_untrusted_body(self):
        a=self.manager(); calls=[]
        async def fail(s,c):
            calls.append(1); raise D.DraftError('Gemini returned HTTP 429; no fallback or automatic retry was used.')
        with patch.object(D,'generate',fail):
            a.start(spec(),self.job)
            out=self.wait(self.manager(),'failed')
            self.assertIn('429',out['error'])
            self.assertEqual(a.start(spec(),self.job),out)
            self.assertEqual(len(calls),1)

    def test_unapproved_and_bad_id_never_claim(self):
        a=self.manager()
        with patch.object(D,'generate',side_effect=AssertionError('unexpected call')) as mock:
            with self.assertRaisesRegex(D.DraftError,'approve'):
                a.start(spec(source_approved=False),self.job)
            with self.assertRaisesRegex(D.DraftError,'UUIDv4'):
                a.start(spec(),'../../bad')
            self.assertFalse(mock.called)
            self.assertFalse(self.records.data)

    def test_same_request_cross_instance_atomic_claim(self):
        a=self.manager(); b=self.manager(); release=threading.Event(); entered=threading.Event(); calls=[]
        async def blocked(s,c):
            calls.append(1); entered.set(); await asyncio.to_thread(release.wait,5); return {'status':'draft_only'}
        barrier=threading.Barrier(2); results=[]; errors=[]
        def start(m):
            try:
                barrier.wait(); results.append(m.start(spec(),self.job))
            except Exception as ex: errors.append(ex)
        with patch.object(D,'generate',blocked):
            threads=[threading.Thread(target=start,args=(m,)) for m in (a,b)]
            for t in threads:t.start()
            for t in threads:t.join(2)
            try:
                self.assertFalse(errors)
                self.assertEqual(sorted(r['state'] for r in results),['queued','running'])
                self.assertTrue(entered.wait(1))
                self.assertEqual(len(calls),1)
            finally: release.set()
            self.wait(b)

    def test_cloud_record_preconditions_and_cold_poll_without_local_files(self):
        try:
            from google.api_core.exceptions import PreconditionFailed
        except ImportError:
            self.skipTest("google-cloud-storage dependencies not installed")
        from starlette.testclient import TestClient
        from app.server import build_app
        from app.security import signing_secret
        class Bucket:
            def __init__(self):
                self.data={}; self.lock=threading.Lock()
            def blob(self,key): return Blob(self,key)
            def get_blob(self,key,timeout,retry):
                self.assert_args(timeout,retry)
                with self.lock:
                    return Blob(self,key) if key in self.data else None
            def assert_args(self,timeout,retry):
                assert timeout==10 and retry is None
        class Blob:
            generation=1
            def __init__(self,bucket,key): self.b=bucket; self.key=key
            @property
            def size(self):return len(self.b.data[self.key])
            def upload_from_string(self,raw,content_type,if_generation_match,timeout,retry):
                assert content_type=='application/json' and if_generation_match==0
                self.b.assert_args(timeout,retry)
                with self.b.lock:
                    if self.key in self.b.data: raise PreconditionFailed('already created')
                    self.b.data[self.key]=raw
            def download_as_bytes(self,if_generation_match,timeout,retry):
                assert if_generation_match==1
                self.b.assert_args(timeout,retry)
                return self.b.data[self.key]
        class Client:
            def __init__(self,bucket):self.b=bucket
            def bucket(self,name): return self.b
            def list_blobs(self,name,max_results):return []
        cfg=Config(jobs_dir=Path(self.temp.name),auth_token='test-auth'*4,gcs_bucket='private-test',public_base_url='http://testserver')
        cloud=Bucket(); store=ArtifactStore(cfg,Client(cloud)); calls=[]
        async def success(s,c):
            calls.append(1); return {'status':'draft_only','usage':{'input_tokens':99}}
        with patch.object(D,'generate',success):
            manager=DraftJobs(cfg,store,CONFIG,signing_secret(cfg))
            manager.start(spec(),self.job)
            cold=DraftJobs(cfg,ArtifactStore(cfg,Client(cloud)),CONFIG,signing_secret(cfg))
            out=self.wait(cold)
            self.assertEqual(cold.start(spec(),self.job),out)
            self.assertEqual(out['result']['usage']['input_tokens'],99)
            self.assertEqual(len(calls),1)
        self.assertEqual(set(cloud.data),{f'jobs/draft-{self.job}/claim.json',f'jobs/draft-{self.job}/result.json'})
        self.assertEqual(list(Path(self.temp.name).iterdir()),[])
        with patch('app.server.ArtifactStore',lambda _:ArtifactStore(cfg,Client(cloud))):
            with TestClient(build_app(cfg),base_url='http://testserver') as client:
                headers={'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-06-18'}
                rpc={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'draft_job_status','arguments':{'job_id':self.job,'wait_seconds':0}}}
                self.assertEqual(client.post('/mcp',headers=headers,json=rpc).status_code,401)
                result=client.post('/mcp',headers={**headers,'Authorization':f'Bearer {cfg.auth_token}'},json=rpc)
                self.assertEqual(result.status_code,200)
                self.assertEqual(result.json()['result']['structuredContent'],out)
                self.assertEqual(client.get(f'/downloads/{self.job}').status_code,403)

    def test_local_records_create_only_and_never_publish_as_render(self):
        records=Records(self.cfg,self.store)
        self.assertTrue(records.create(self.job,'claim',{'value':1}))
        self.assertFalse(records.create(self.job,'claim',{'value':2}))
        self.assertEqual(records.read(self.job,'claim'),{'value':1})
        self.assertFalse((self.cfg.jobs_dir / self.job / 'meta.json').exists())
        prod=Config(jobs_dir=Path(self.temp.name),allow_no_auth=False,auth_token='x'*32,gcs_bucket='')
        with self.assertRaisesRegex(ValueError,'private durable storage'):
            Records(prod,ArtifactStore(prod)).create(self.job,'claim',{'value':3})

if __name__ == '__main__':
    unittest.main()
