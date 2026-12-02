"""Synthetic meetings only; real authenticated HTTP handler, no worker entry points."""
import contextlib
import http.client
import json
import secrets
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_core import Base, db, config
from core import independent_review, committee, llm, market, broker, watch
import app


class ReviewFixture(Base):
    def setUp(self):
        super().setUp()
        self.guards = contextlib.ExitStack()
        self.addCleanup(self.guards.close)
        for module, names in ((committee, ('run_async', 'run_builtin', 'retry_run', 'start_external', 'finalize')),
                              (llm, ('chat', 'decide_async')), (market, ('get_quotes', 'get_kline')),
                              (broker, ('paper_execute', 'create_live_order', 'apply_fill')),
                              (watch, ('on_finalize',))):
            for name in names:
                self.guards.enter_context(patch.object(module, name, side_effect=AssertionError('Forbidden side effect')))
        self.rid = self.seed()

    def seed(self, account='paper', status='error'):
        return db.run('INSERT INTO committee_runs(ts,symbol,name,account,status,error,final) VALUES(?,?,?,?,?,?,?)',
                      (1700000200.0, 'sh600123', '虚构样本', account, status, 'fixture error', '{"thesis":"original"}'))

    def body(self, rid=None, **changes):
        return dict(account='paper', run_id=rid or self.rid, symbol='sh600123', run_ts=1700000200.0,
                    status='observe', conclusion='样本仍需核验。', request_id=str(uuid.uuid4()), previous_id=0, **changes)

    def snapshot(self):
        tables = db.all("SELECT name FROM sqlite_master WHERE type='table'")
        return {t['name']: db.all('SELECT * FROM "%s"' % t['name']) for t in tables
                if t['name'] not in ('sqlite_sequence', 'committee_independent_reviews')}

class TestIndependentReview(ReviewFixture):
    def test_append_idempotency_and_stale_update_preserve_all_original_data(self):
        before = self.snapshot()
        body = self.body()
        first = independent_review.record(body, 'fixture-session')
        self.assertEqual(first, independent_review.record(body, 'fixture-session'))
        with self.assertRaises(ValueError):
            independent_review.record({**body, 'conclusion': 'different'}, 'fixture-session')
        with self.assertRaises(ValueError):
            independent_review.record(self.body(), 'fixture-session')
        second = independent_review.record({**self.body(), 'status': 'not_passed', 'previous_id': first['id']}, 'fixture-session')
        self.assertEqual([r['id'] for r in independent_review.history(self.rid)], [second['id'], first['id']])
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(committee.approved_run('sh600123', 'paper'))

    def test_invalid_accounts_states_and_original_statuses_never_write(self):
        before = self.snapshot()
        for account in ('live', '', None, 'other'):
            rid = self.seed(account=account)
            with self.assertRaises(ValueError): independent_review.record(self.body(rid), 'fixture')
        for state in ('approved', 'rejected', 'running', 'external', 'wait', None):
            rid = self.seed(status=state)
            with self.assertRaises(ValueError): independent_review.record(self.body(rid), 'fixture')
        for state in ('approved', 'wait', 'rejected', '', None, [], {}):
            with self.assertRaises(ValueError): independent_review.record({**self.body(), 'status': state}, 'fixture')
        self.assertEqual(independent_review.history(self.rid), [])
        self.assertEqual(db.all('SELECT * FROM entry_watch'), before['entry_watch'])
        self.assertEqual(db.all('SELECT * FROM orders'), before['orders'])

    def test_malformed_identity_payload_and_untrusted_actor_never_write(self):
        for change in ({'run_id': True}, {'run_id': '1'}, {'run_id': -1}, {'run_id': 100000},
                       {'account': 'live'}, {'symbol': 'sz000123'}, {'run_ts': True}, {'run_ts': float('nan')},
                       {'run_ts': 9}, {'previous_id': True}, {'conclusion': ''}, {'conclusion': 'x'*501},
                       {'conclusion': []}, {'request_id': 'bad'}, {'actor': 'forged'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                independent_review.record({**self.body(), **change}, 'fixture')
        with self.assertRaises(ValueError): independent_review.record(self.body(), None)
        for payload in (None, [], {}, {'run_id': self.rid}):
            with self.assertRaises(ValueError): independent_review.record(payload, 'fixture')
        self.assertEqual(independent_review.history(self.rid), [])

    def test_concurrent_same_request_has_one_receipt(self):
        body = self.body()
        with ThreadPoolExecutor(max_workers=4) as pool:
            receipts = list(pool.map(lambda _: independent_review.record(body, 'fixture'), range(8)))
        self.assertEqual(len({x['id'] for x in receipts}), 1)
        self.assertEqual(len(independent_review.history(self.rid)), 1)

    def test_read_contract_keeps_original_failure_separate_from_annotations(self):
        note = independent_review.record(self.body(), 'fixture')
        detail = app.api_committee_get({}, {}, str(self.rid))
        listing = app.api_committee_list({'account': 'paper'}, {})[0]
        self.assertEqual(detail['status'], 'error')
        self.assertEqual(detail['error'], 'fixture error')
        self.assertEqual(detail['final'], {'thesis': 'original'})
        self.assertEqual(detail['independent_reviews'], [note])
        self.assertEqual(listing['independent_review'], note)


class TestIndependentReviewHTTP(ReviewFixture):
    def setUp(self):
        super().setUp()
        self.guards.enter_context(patch.object(app.auth, 'PASSWORD', secrets.token_urlsafe()))
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(('127.0.0.1', self.port))

    def request(self, method, path, body=None, cookie=None, headers=None):
        h = {'Content-Type': 'application/json', **(headers or {})}
        if cookie: h['Cookie'] = cookie
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            c.request(method, path, json.dumps(body) if body is not None else None, h)
            r = c.getresponse(); return r.status, dict(r.getheaders()), r.read()
        finally: c.close()

    def login(self):
        status, headers, _ = self.request('POST', '/api/login', {'password': app.auth.PASSWORD})
        self.assertEqual(status, 200)
        return headers['Set-Cookie'].split(';')[0]

    def test_http_login_and_explicit_save_reject_anonymous_live_and_cross_origin(self):
        path = '/api/committee/independent-review'
        before = self.snapshot()
        self.assertEqual(self.request('POST', path, self.body())[0], 401)
        cookie = self.login()
        self.assertEqual(self.request('GET', '/')[0], 302)
        self.assertEqual(self.request('GET', '/', cookie=cookie)[0], 200)
        self.assertEqual(self.request('GET', '/v2/', cookie=cookie)[0], 200)
        for headers in ({'Origin': 'https://example.invalid'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'Content-Type': 'text/plain'}, {'Origin': 'null'}):
            self.assertEqual(self.request('POST', path, self.body(), cookie, headers)[0], 403)
        live = self.seed(account='live')
        for body in ({**self.body(), 'account': 'live'}, self.body(live), {**self.body(), 'status': 'wait'}):
            self.assertEqual(self.request('POST', path, body, cookie)[0], 400)
        # Seed was intentional; no other business table changes are permitted.
        before = self.snapshot()
        body = self.body()
        status, _, data = self.request('POST', path, body, cookie)
        self.assertEqual(status, 200)
        note = json.loads(data)
        self.assertTrue(note['actor'].startswith('web-session:'))
        self.assertNotIn(cookie, data.decode())
        self.assertEqual(json.loads(self.request('POST', path, body, cookie)[2]), note)
        self.assertEqual(self.snapshot(), before)
        detail = json.loads(self.request('GET', '/api/committee/'+str(self.rid), cookie=cookie)[2])
        self.assertEqual((detail['status'], detail['error']), ('error', 'fixture error'))
        self.assertEqual(detail['independent_reviews'], [note])

    def test_token_guard_remains_required_after_login(self):
        cookie = self.login()
        config.save_config({'server': {'token': 'synthetic-token'}})
        self.assertEqual(self.request('POST', '/api/committee/independent-review', self.body(), cookie)[0], 401)
        self.assertEqual(self.request('POST', '/api/committee/independent-review', self.body(), cookie,
                                      {'X-Token': 'synthetic-token'})[0], 200)
