"""Optional full browser acceptance. Run inside the verified loopback process-tree guard."""
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
CHILD = r'''
import json,os,pathlib,sys
import app
from core import committee,llm,market,broker,watch
from core import db

def forbidden(*a,**kw):
 pathlib.Path(os.environ['SIDE_EFFECT_MARKER']).write_text('forbidden entry called')
 raise AssertionError('Forbidden model/market/review/order entry')
for module,names in [(committee,['run_async','run_builtin','retry_run','start_external','finalize']),
 (llm,['chat','decide_async']),(market,['get_quotes','get_kline']),
 (broker,['paper_execute','create_live_order','apply_fill']),(watch,['on_finalize'])]:
 for name in names:setattr(module,name,forbidden)
app.Monitor.start=forbidden
db.init_db()
ids=[]
for account,status,symbol,name in [('paper','error','sh600123','虚构失败样本'),('live','error','sh600123','虚构实盘样本'),('paper','approved','sz000321','虚构正常样本')]:
 ids.append(db.run('INSERT INTO committee_runs(ts,symbol,name,account,status,error,final) VALUES(?,?,?,?,?,?,?)',
 (1700000200.0,symbol,name,account,status,'fixture original error','{"thesis":"original fixture"}')))
def snapshot():
 return {r['name']:db.all('SELECT * FROM "'+r['name']+'"') for r in db.all("SELECT name FROM sqlite_master WHERE type='table'") if r['name'] not in ['sqlite_sequence','committee_independent_reviews']}
pathlib.Path(os.environ['SNAPSHOT']).write_text(json.dumps(snapshot(),sort_keys=True))
Original=app.ThreadingHTTPServer
class Server(Original):
 def __init__(self,*a,**kw):
  super().__init__(*a,**kw)
  print(json.dumps({'port':self.server_port,'ids':ids}),flush=True)
app.ThreadingHTTPServer=Server
sys.argv=['app.py','--host','127.0.0.1','--port','0','--no-monitor']
app.main()
'''


def main():
    with tempfile.TemporaryDirectory(prefix='paper-review-browser-') as d:
        temp = Path(d)
        password = secrets.token_urlsafe()
        env = {k: os.environ[k] for k in ('PATH', 'LANG', 'TMPDIR') if k in os.environ}
        env.update(AI_STOCK_DATA_DIR=d, AI_STOCK_PASSWORD=password, PYTHONPATH=str(ROOT),
                   SIDE_EFFECT_MARKER=str(temp/'forbidden'), SNAPSHOT=str(temp/'before.json'))
        log = (temp/'server.log').open('w+')
        server = subprocess.Popen([sys.executable, '-B', '-c', CHILD], cwd=ROOT, env=env,
                                  stdout=subprocess.PIPE, stderr=log, text=True)
        port = None
        checks = []
        try:
            meta = json.loads(server.stdout.readline())
            port = meta['port']; rid, live, approved = meta['ids']
            base = 'http://127.0.0.1:'+str(port)
            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path='/usr/bin/chromium', headless=True,
                    args=['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking'])
                context = browser.new_context()
                assert context.request.post(base+'/api/committee/independent-review',data={}).status == 401
                checks.append('ANONYMOUS_REJECTED')
                assert context.request.post(base+'/api/login',data={'password':password}).status == 200
                forbidden_requests = []
                posts = []
                def route(request_route):
                    req = request_route.request; u = urlsplit(req.url)
                    if u.hostname != '127.0.0.1' or u.port != port:
                        forbidden_requests.append('nonloopback'); return request_route.abort()
                    if req.method == 'POST':
                        if u.path != '/api/committee/independent-review':
                            forbidden_requests.append(u.path); return request_route.abort()
                        posts.append(req.post_data_json)
                    if u.path == '/api/status':return request_route.fulfill(json={'now':'fixture','monitor':{}})
                    if u.path == '/api/recovery/status':
                        return request_route.fulfill(json={'account':'paper' if 'paper' in u.query else 'live', 'state':'off','label':'fixture monitor off','monitor_running':False,'pending_symbols':[]})
                    if u.path.startswith('/api/') and u.path != '/api/committee' and not u.path.startswith('/api/committee/'):
                        forbidden_requests.append(u.path); return request_route.abort()
                    return request_route.continue_()
                context.route('**/*', route)
                page = context.new_page()
                page.on('dialog', lambda dialog: dialog.accept())
                page.goto(base+'/#committee')
                page.locator('#clist .click').filter(has_text='#'+str(rid)+' ').click()
                expect(page.get_by_role('button', name='保存独立复核')).to_be_visible()
                assert page.locator('#independent-status').input_value() == ''
                assert page.locator('#independent-conclusion').input_value() == ''
                page.locator('#independent-status').select_option('observe')
                page.locator('#independent-conclusion').fill('虚构样本需继续核验 <b>原文</b>')
                page.get_by_role('button',name='保存独立复核').click()
                expect(page.locator('#cdetail')).to_contain_text('虚构样本需继续核验 <b>原文</b>')
                assert page.locator('#cdetail b').filter(has_text='原文').count() == 0
                assert len(posts)==1
                checks.append('LEGACY_EXPLICIT_SAVE_ESCAPES_TEXT')
                detail = context.request.get(base+'/api/committee/'+str(rid)).json()
                assert detail['status']=='error' and detail['error']=='fixture original error'
                assert detail['independent_review']['status']=='observe'
                # Same receipt through the same authenticated endpoint, not another meeting.
                repeated = context.request.post(base+'/api/committee/independent-review',data=posts[0]).json()
                assert repeated['id']==detail['independent_review']['id']
                checks.append('HTTP_RECEIPT_IDEMPOTENT')
                page.goto(base+'/v2/#paper/reviews')
                row=page.locator('tr').filter(has_text='虚构失败样本').first
                row.get_by_role('button',name='查看详情').click()
                form=page.get_by_role('region',name='独立复核')
                expect(form).to_be_visible()
                assert form.get_by_label('复核状态').input_value()==''
                assert form.get_by_label('简短结论').input_value()==''
                form.get_by_label('复核状态').select_option('not_passed')
                form.get_by_label('简短结论').fill('虚构样本条件尚未满足。')
                form.get_by_role('button',name='保存独立复核').click()
                expect(form).to_contain_text('虚构样本条件尚未满足。')
                detail=context.request.get(base+'/api/committee/'+str(rid)).json()
                assert detail['status']=='error' and len(detail['independent_reviews'])==2
                assert detail['independent_review']['status']=='not_passed'
                assert len(posts)==2
                checks.append('VUE_EXPLICIT_SAVE_AND_APPEND_ONLY_HISTORY')
                page.goto(base+'/v2/#live/reviews')
                page.get_by_role('button',name='查看详情').click()
                expect(page.get_by_role('region',name='会议详情')).to_be_visible()
                assert page.get_by_role('button',name='保存独立复核').count()==0
                page.goto(base+'/v2/#paper/reviews')
                row=page.locator('tr').filter(has_text='虚构正常样本').first
                row.get_by_role('button',name='查看详情').click()
                expect(page.get_by_role('region',name='会议详情')).to_be_visible()
                assert page.get_by_role('button',name='保存独立复核').count()==0
                checks.append('LIVE_AND_NONFAILED_HAVE_NO_FORM')
                assert not forbidden_requests, forbidden_requests
                assert not (temp/'forbidden').exists()
                context.close(); browser.close()
            with sqlite3.connect(temp/'stock.db') as c:
                c.row_factory=sqlite3.Row
                before=json.loads((temp/'before.json').read_text())
                after={name:[dict(r) for r in c.execute('SELECT * FROM "'+name+'"')] for name in before}
                assert after==before
            checks.append('NO_MODEL_MARKET_RETRY_WATCH_ORDER_OR_BUSINESS_MUTATION')
        finally:
            server.terminate()
            try:server.wait(timeout=15)
            except subprocess.TimeoutExpired:server.kill();server.wait(timeout=5)
            server.stdout.close();log.close()
            if port:
                with socket.socket() as sock:
                    sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);sock.bind(('127.0.0.1',port))
                checks.append('SERVER_TERMINATED_PORT_RELEASED')
        for check in checks:print(check+'=PASS')
        print('BROWSER_ASSERTIONS',len(checks))


if __name__=='__main__':main()
