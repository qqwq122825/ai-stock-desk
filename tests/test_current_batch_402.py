"""Current-response payment stops: no real models, market, screening or trading."""
import contextlib
import copy
import http.client
import json
import secrets
import socket
import threading
import types
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

from test_core import Base, config, db, fake_quote
import test_close_recovery as recovery_fixtures
from core import committee, daily, llm, market, model_batch, operations


def payment(code=402):
    return urllib.error.HTTPError('https://fixture.invalid/DO_NOT_LOG', code, 'FIXTURE_ONLY', {}, None)


def good_response():
    response = MagicMock()
    response.__enter__.return_value.status = 200
    response.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"OK"}}]}'
    return response


class TestBatch402Requests(Base):
    def setUp(self):
        super().setUp()
        self.stack = contextlib.ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(operations,'failure'))
        self.stack.enter_context(patch.object(operations,'success'))
        self.stack.enter_context(patch.object(committee.time,'sleep'))
        self.cfg = dict(llm_model='fixture',llm_api_key='FAKE_ONLY',llm_base_url='https://fixture.invalid')

    def test_only_typed_current_http402_latches_not_text_or_generic_code(self):
        self.assertTrue(model_batch.exact_payment_error(payment()))
        generic=RuntimeError('old HTTP 402'); generic.code=402
        for e in (generic,RuntimeError('HTTP 402'),payment('402'),payment(402.0),payment(502),payment(503)):
            self.assertFalse(model_batch.exact_payment_error(e))
        with model_batch.scope() as batch, patch.object(llm,'chat',side_effect=RuntimeError('historical HTTP 402')) as chat:
            result=committee._ask('technical',{}, {'technical':'fixture'},self.cfg)
            self.assertTrue(result['error']);self.assertFalse(batch.stopped);self.assertEqual(chat.call_count,2)

    def test_role402_preserves_failure_and_blocks_next_role_without_retry(self):
        with model_batch.scope() as batch, patch.object(llm,'chat',side_effect=payment()) as chat:
            result=committee._ask('technical',{}, {'technical':'fixture'},self.cfg)
            self.assertEqual((result['http_status'],result['error_kind']),(402,'payment_required'))
            self.assertTrue(batch.stopped)
            with self.assertRaises(model_batch.BatchStopped):committee._ask('bull',{}, {'bull':'fixture'},self.cfg)
            self.assertEqual(chat.call_count,1)

    def test_502_503_keep_two_attempt_limit_and_can_recover(self):
        for code in (502,503):
            with self.subTest(code=code), model_batch.scope() as batch:
                with patch.object(llm,'chat',side_effect=[payment(code),'{"summary":"fixture recovered"}']) as chat:
                    self.assertEqual(committee._ask('technical',{}, {'technical':'fixture'},self.cfg)['summary'],'fixture recovered')
                    self.assertEqual(chat.call_count,2);self.assertFalse(batch.stopped)
                with patch.object(llm,'chat',side_effect=payment(code)) as chat:
                    self.assertTrue(committee._ask('technical',{}, {'technical':'fixture'},self.cfg)['error'])
                    self.assertEqual(chat.call_count,2);self.assertFalse(batch.stopped)

    def test_admission_blocks_transport_and_metering_but_fresh_key_call_is_independent(self):
        with patch.object(llm.urllib.request,'urlopen',side_effect=payment()) as transport:
            with model_batch.scope() as batch:
                with self.assertRaises(urllib.error.HTTPError):llm.chat([],self.cfg)
                self.assertTrue(batch.stopped)
                with patch.object(llm,'_record_usage') as meter:
                    with self.assertRaises(model_batch.BatchStopped):llm.chat([],{**self.cfg,'llm_api_key':'NEW_FAKE'})
                    meter.assert_not_called()
                self.assertEqual(transport.call_count,1)
        self.assertIsNone(model_batch.current())
        with model_batch.scope() as fresh, patch.object(llm.urllib.request,'urlopen',return_value=good_response()) as transport:
            self.assertEqual(llm.chat([],{**self.cfg,'llm_api_key':'NEW_FAKE'}),'OK')
            self.assertFalse(fresh.stopped);transport.assert_called_once()

    def test_inflight_may_finish_but_no_new_admission_after_response402(self):
        entered=threading.Event();release=threading.Event();batch=model_batch.Batch()
        def transport(req,**kwargs):
            if json.loads(req.data)['messages']==['inflight']:
                entered.set();self.assertTrue(release.wait(5));return good_response()
            raise payment()
        with patch.object(llm.urllib.request,'urlopen',side_effect=transport) as http, ThreadPoolExecutor(2) as pool:
            future=pool.submit(llm.chat,['inflight'],{**self.cfg,'_request_batch':batch})
            self.assertTrue(entered.wait(5))
            try:
                with self.assertRaises(urllib.error.HTTPError):llm.chat(['402'],{**self.cfg,'_request_batch':batch})
                with self.assertRaises(model_batch.BatchStopped):llm.chat(['not-started'],{**self.cfg,'_request_batch':batch})
            finally:release.set()
            self.assertEqual(future.result(timeout=5),'OK');self.assertEqual(http.call_count,2)

    def test_actual_committee_stops_at_each_stage_and_keeps_old_failed_record(self):
        config.save_config({'ai':{'llm_enabled':True,'llm_api_key':'FAKE_ONLY'},'committee':{'debate_rounds':1}})
        old=db.run("INSERT INTO committee_runs(ts,symbol,account,status,error) VALUES(?,?,?,?,?)",
                   (1,'sh600123','paper','error','old fixture HTTP 402'))
        original=db.one('SELECT * FROM committee_runs WHERE id=?',(old,))
        roles={r:r for r in committee.ORDER}
        dossier=dict(symbol='sh600124',name='fixture',quote=fake_quote('sh600124'),indicators={},account={},risk_limits={},
                     market_regime={},fundamentals={},existing_plan={})
        for failure_role in ('technical','bull','research_manager','trader','risk','pm'):
            calls=[]
            def chat(msgs,cfg):
                role=msgs[0]['content'].split('---\n')[-1];calls.append(role)
                if role==failure_role:raise payment()
                return json.dumps(dict(summary='fixture',veto=False,max_position_pct=0.2,decision='pass'))
            with self.subTest(role=failure_role), patch.object(committee,'ANALYSTS',['technical']), \
                    patch.object(committee,'load_roles',return_value=roles),patch.object(committee,'build_dossier',return_value=dossier), \
                    patch.object(committee,'_save_dossier'),patch.object(llm,'chat',side_effect=chat),patch.object(committee,'finalize') as final:
                with self.assertRaises(model_batch.BatchStopped):committee.run_builtin('sh600124')
                self.assertEqual(calls[-1],failure_role);self.assertEqual(calls.count(failure_role),1);final.assert_not_called()
                row=db.one('SELECT * FROM committee_runs ORDER BY id DESC LIMIT 1')
                self.assertEqual(row['status'],'error');self.assertIn('HTTP 402',row['error'])
                self.assertNotIn('DO_NOT_LOG',row['error'])
        self.assertEqual(db.one('SELECT * FROM committee_runs WHERE id=?',(old,)),original)
        self.assertEqual(db.all('SELECT * FROM orders'),[]);self.assertEqual(db.all('SELECT * FROM trades'),[])
        self.assertEqual(db.all('SELECT * FROM entry_watch'),[])


class TestBatch402Daily(Base):
    def setUp(self):
        super().setUp()
        self.cfg=copy.deepcopy(config.load_config())
        self.cfg['ai'].update(accounts=['paper'],llm_enabled=True,llm_api_key='FAKE_ONLY')
        self.cands=[dict(symbol=s,name='fixture',rank=i+1,score=9-i,price=10,pct=1,reasons=[])
                    for i,s in enumerate(('sz000001','sh600036','sh600900'))]
        self.screen=dict(screen_id=1,candidates=self.cands,regime=dict(state='震荡',position_cap=0.5))
        self.checkpoint={};self.saved=[]
        now=market.datetime(2026,11,30,15,5,tzinfo=market.CN_TZ)
        from core import housekeeping
        patches=[patch.object(daily,'load_config',return_value=self.cfg),patch.object(llm,'enabled',return_value=True),
                 patch.object(daily.screener,'run',return_value=self.screen),patch.object(market,'now',return_value=now),
                 patch.object(daily,'time',types.SimpleNamespace(time=now.timestamp,sleep=lambda *_:None)),
                 patch.object(housekeeping,'daily',return_value={})]
        self.mocks=[p.start() for p in patches]
        for p in patches:self.addCleanup(p.stop)

    def save(self):
        self.saved.append(copy.deepcopy(self.checkpoint))
    def test_first402_stops_later_candidates_with_and_without_checkpoint(self):
        self.cfg['screener']['committee_parallel']=1
        for cp in (self.checkpoint,None):
            with self.subTest(checkpoint=cp is not None), patch.object(llm,'chat',side_effect=payment()) as chat:
                def request(*args,**kw):
                    op=committee._ask('technical',{}, {'technical':'fixture'},{})
                    return dict(status='error',summary=op['summary'])
                with patch.object(committee,'run_builtin',side_effect=request) as run:
                    result=daily.run_daily_close(checkpoint=cp,save_checkpoint=self.save if cp is not None else None)
                self.assertEqual(run.call_count,1);self.assertEqual(chat.call_count,1)
                self.assertTrue(result['paid_requests_stopped']);self.assertTrue(result['errors'])
        self.assertEqual(db.all('SELECT * FROM orders'),[]);self.assertEqual(db.all('SELECT * FROM trades'),[])

    def test_parallel_pending_candidate_shares_stop_and_other_account_is_not_started(self):
        self.cfg['ai']['accounts']=['paper','live'];self.cfg['screener']['committee_parallel']=2
        db.run("UPDATE accounts SET cash=1000 WHERE id='live'")
        stopped=threading.Event();seen=[]
        def request(symbol,*a,**kw):
            seen.append(symbol)
            if symbol!=self.cands[0]['symbol']:self.assertTrue(stopped.wait(5))
            try:
                op=committee._ask('technical',{}, {'technical':'fixture'},{})
                return dict(status='error',summary=op['summary'])
            finally:stopped.set()
        with patch.object(llm,'chat',side_effect=payment()) as chat,patch.object(committee,'run_builtin',side_effect=request):
            result=daily.run_daily_close(checkpoint=self.checkpoint,save_checkpoint=self.save)
        self.assertEqual(chat.call_count,1);self.assertNotIn(self.cands[2]['symbol'],seen)
        self.assertTrue(result['accounts']['live']['paid_requests_stopped'])
        self.assertEqual(self.mocks[2].call_count,1)  # the second account never screens


class TestBatch402Recovery(unittest.TestCase):
    setUp=recovery_fixtures.TestCloseRecoveryScheduler.setUp
    _patch=recovery_fixtures.TestCloseRecoveryScheduler._patch
    poll=recovery_fixtures.TestCloseRecoveryScheduler.poll
    state=recovery_fixtures.TestCloseRecoveryScheduler.state
    def test_current_batch402_pauses_then_resumes_after_backoff_even_after_restart(self):
        def fail(**kwargs):
            with patch.object(llm,'chat',side_effect=payment()),patch.object(operations,'failure'):
                committee._ask('technical',{}, {'technical':'fixture'},{})
            return self.failure
        self.run.side_effect=fail
        self.poll()
        self.assertEqual(self.state()['status'],'retry_wait')
        self.assertEqual(self.state()['attempts'],1)
        self.assertEqual(self.state()['next_retry'],self.now.timestamp()+600)
        self.poll(minutes=9,monitor=types.SimpleNamespace(status={}))
        self.assertEqual(self.run.call_count,1);self.probe.assert_not_called()
        self.run.side_effect=None;self.run.return_value=self.success
        self.poll(minutes=1,monitor=types.SimpleNamespace(status={}))
        self.assertEqual(self.run.call_count,2);self.probe.assert_called_once()
        self.assertEqual(self.state()['status'],'done')

    def test_current_probe402_waits_again_then_recovers_without_replaying_before_success(self):
        self.run.return_value=self.failure
        self.poll();self.assertEqual(self.state()['status'],'retry_wait')
        self.probe.return_value={'ok':False,'results':[{'ok':False,'code':402}]}
        self.poll(minutes=10);self.assertEqual(self.state()['status'],'retry_wait')
        self.poll(minutes=9);self.assertEqual(self.probe.call_count,1);self.assertEqual(self.run.call_count,1)
        self.probe.return_value={'ok':True,'results':[{'ok':True,'code':200}]}
        self.run.return_value=self.success
        self.poll(minutes=1)
        self.assertEqual(self.state()['status'],'done');self.assertEqual(self.run.call_count,2)

    def test_read_only_recovery_view_displays_next_check_after402_without_triggering_a_request(self):
        import app
        def fail(**kwargs):
            with patch.object(llm,'chat',side_effect=payment()),patch.object(operations,'failure'):
                committee._ask('technical',{}, {'technical':'fixture'},{})
            return self.failure
        self.run.side_effect=fail;self.poll()
        alive=types.SimpleNamespace(is_alive=lambda:True,stop_flag=threading.Event())
        with patch.object(self.job.os.path,'isfile',return_value=True),patch.dict(self.job.market._day_cache,{self.day:True}), \
                patch.object(app,'MONITOR',alive):
            view=app.api_recovery_status({'account':'paper'}, {})
        self.assertEqual(view['state'],'waiting')
        self.assertEqual(view['next_check_at'],self.now.timestamp()+600)
        self.assertEqual(self.run.call_count,1);self.probe.assert_not_called()

    def test_repeated402_probes_are_bounded_and_never_mark_complete(self):
        self.run.return_value=self.failure
        self.probe.return_value={'ok':False,'results':[{'ok':False,'code':402}]}
        self.poll()
        for _ in range(9):self.poll(minutes=10)
        self.assertEqual(self.probe.call_count,6);self.assertEqual(self.run.call_count,1)
        self.assertEqual(self.state()['status'],'exhausted');self.assertEqual(self.state()['next_retry'],0)
        self.assertFalse((self.directory/'daily_close.done').exists())

    def test_402_wait_does_not_extend_the_existing_window_or_attempt_budget(self):
        def fail(**kwargs):
            with patch.object(llm,'chat',side_effect=payment()),patch.object(operations,'failure'):
                committee._ask('technical',{}, {'technical':'fixture'},{})
            return self.failure
        self.run.side_effect=fail
        self.poll()
        for _ in range(4):self.poll(minutes=10)
        self.assertEqual(self.run.call_count,3)
        self.assertEqual(self.state()['status'],'exhausted')
        # A fresh fixture day near the cutoff cannot schedule an out-of-window probe.
        self.now=self.now.replace(day=1,month=12,hour=16,minute=55)
        self.poll()
        self.assertEqual(self.state()['status'],'exhausted')
        self.assertEqual(self.state()['next_retry'],0)

    def test_history_does_not_poison_fresh_success_or_string402_probe(self):
        self.run.side_effect=[self.failure,self.success]
        self.poll();self.probe.return_value={'ok':False,'results':[{'ok':False,'code':'402'}]}
        self.poll(minutes=10);self.assertEqual(self.state()['status'],'retry_wait')
        self.probe.return_value={'ok':True,'results':[{'ok':True,'code':200}]}
        self.poll(minutes=10);self.assertEqual(self.state()['status'],'done');self.assertEqual(self.run.call_count,2)

    def test_502_503_probes_remain_bounded_recoverable(self):
        self.run.side_effect=[self.failure,self.success]
        self.poll();self.probe.return_value={'ok':False,'results':[{'ok':False,'code':502}]}
        self.poll(minutes=10);self.assertEqual(self.state()['status'],'retry_wait')
        self.probe.return_value={'ok':False,'results':[{'ok':False,'code':503}]}
        self.poll(minutes=10);self.assertEqual(self.state()['status'],'retry_wait')
        self.probe.return_value={'ok':True,'results':[{'ok':True,'code':200}]}
        self.poll(minutes=10);self.assertEqual(self.state()['status'],'done')


class TestBatch402ConnectionHTTP(Base):
    def test_authenticated_settings_entry_stops_on_current402_and_new_key_tests_afresh(self):
        import app
        config.save_config({'ai':{'llm_api_key':'FIRST_FAKE','llm_model':'decision-fixture','committee_model':'review-fixture'}})
        opener=MagicMock();opener.open.side_effect=payment()
        with patch.object(llm.urllib.request,'build_opener',return_value=opener), \
                patch.object(app.auth,'PASSWORD',secrets.token_urlsafe()),patch.object(llm,'_record_usage'), \
                patch.object(llm.agent,'build_context',side_effect=AssertionError('no market context')), \
                patch.object(llm.agent,'apply_decision',side_effect=AssertionError('no decisions')):
            server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler);port=server.server_port
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            def request(path,body=None,cookie=None):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    h={'Content-Type':'application/json'}
                    if cookie:h['Cookie']=cookie
                    c.request('POST',path,json.dumps(body or {}),h);r=c.getresponse()
                    return r.status,dict(r.getheaders()),json.loads(r.read())
                finally:c.close()
            try:
                self.assertEqual(request('/api/llm/test')[0],401);opener.open.assert_not_called()
                status,h,_=request('/api/login',{'password':app.auth.PASSWORD});self.assertEqual(status,200)
                cookie=h['Set-Cookie'].split(';')[0]
                status,_,result=request('/api/llm/test',cookie=cookie)
                self.assertEqual(status,200);self.assertEqual(opener.open.call_count,1)
                self.assertEqual(result['results'][0]['code'],402);self.assertFalse(result['ok'])
                config.save_config({'ai':{'llm_api_key':'NEW_FAKE'}})
                opener.open.side_effect=None;opener.open.return_value=good_response()
                status,_,result=request('/api/llm/test',cookie=cookie)
                self.assertTrue(result['ok']);self.assertEqual(len(result['results']),2)
                self.assertEqual(opener.open.call_count,3)
                self.assertNotIn('FAKE',json.dumps(result))
                self.assertEqual(db.all('SELECT * FROM orders'),[]);self.assertEqual(db.all('SELECT * FROM trades'),[])
                self.assertEqual(db.all('SELECT * FROM committee_runs'),[])
            finally:
                server.shutdown();server.server_close();thread.join(5)
                self.assertFalse(thread.is_alive())
                with socket.socket() as s:
                    s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',port))
