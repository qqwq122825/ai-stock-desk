"""Loopback smoke check for this project's *seeded preview* only (no mutations)."""
import argparse
import json
import urllib.error
import urllib.request

def run(port):
    base=f'http://127.0.0.1:{port}'
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def get(path):
        try:
            with client.open(base+path, timeout=6) as r:
                return r.status,r.read()
        except urllib.error.HTTPError as exc:
            with exc:return exc.code,exc.read()
    code,root=get('/')
    assert code==200 and b'id="app"' in root,'Vue entry missing'
    code,body=get('/api/v1/health')
    assert code==200, f'health HTTP {code}'
    code,body=get('/api/v1/candidates')
    assert code==200
    data=json.loads(body)
    assert data['as_of'] and [x['symbol'] for x in data['items']]==[f'demo{i:04d}' for i in range(1,6)]
    assert [x['review']['id'] if x['review'] else None for x in data['items']]==[101,102,103,104,None]
    for i,status in enumerate(['approved','running','error','rejected'],101):
        code,raw=get('/api/v1/reviews/'+str(i)); d=json.loads(raw)
        assert code==200 and d['id']==i and d['status']==status
        if status=='error': assert d['error']
    assert get('/api/v1/reviews/105')[0]==404, 'live review escaped paper scope'
    assert get('/api/v1/reviews/9999')[0]==404
    print('Vue entry: 200; MySQL health: 200; latest paper candidates: 5; paper review details: 4; live/unknown review: 404')
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--port',type=int,default=18768)
    run(p.parse_args().port)
