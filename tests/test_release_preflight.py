"""Exercise the documented CLI with synthetic files, never production state."""
import copy
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / 'tools/release_preflight.py'


def manifest():
    return dict(schema_version=1, mode='prepare_only', site='gp.jk92.cc',
                repository='qqwq122825/ai-stock-desk', ref='refs/heads/main', sha='1'*40,
                release_id='offline-fixture', activation='disabled')


def evidence(digest):
    runtime = dict(revision='2'*40, backend='mysql', data_path='/fixture/private-data',
                   entry_path='/fixture/actual-code/app.py', code_root='/fixture/actual-code',
                   startup=dict(host='127.0.0.1', port=18686, monitor_enabled=True))
    source = dict(origin='resolved_process_entry', process_cwd='/fixture/parallel-checkout',
                  argv_entry='/fixture/actual-code/app.py', resolved_entry='/fixture/actual-code/app.py',
                  code_root='/fixture/actual-code', git_head='2'*40, git_state='clean',
                  entry_sha256='a'*64, tree_sha256='b'*64, consistent_snapshot=True, loaded_bytes_proven=True)
    return dict(schema_version=2, kind='offline_fixture', manifest_sha256=digest, runtime=runtime,
                source=source, basis=dict(origin='independent_reproduction', revision='2'*40,
                    entry_sha256='a'*64, tree_sha256='b'*64, reproduced=True),
                rollback=dict(runtime=copy.deepcopy(runtime), rehearsed=True, origin='independent_restore_receipt',
                    entry_sha256='a'*64, artifact_tree_sha256='b'*64, restored_tree_sha256='b'*64, environment_matched=True),
                staging=dict(fixture_only=True, no_monitor=True, host_forwarding_passed=True,
                             api_auth_passed=True, business_state_unchanged=True),
                claims=dict(approval='unverified', authenticity='unverified', ci='unverified'))


class ReleaseFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='release-input-fixture-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.m = self.root/'manifest.json'
        self.e = self.root/'evidence.json'
        self.h = self.root/'history.json'
        self.write(self.m, manifest())
        self.write(self.e, evidence(hashlib.sha256(self.m.read_bytes()).hexdigest()))
        self.write(self.h, dict(schema_version=1, kind='offline_fixture_history',
            repository='qqwq122825/ai-stock-desk', ref='refs/heads/main', commits=['1'*40,'2'*40]))

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value), encoding='utf-8')

    def cli(self, operation='preflight', *args):
        env = {k: os.environ[k] for k in ('PATH', 'LANG', 'TMPDIR') if k in os.environ}
        env.update(AI_STOCK_DATA_DIR=str(self.root/'ignored-business-data'),
                   PYTHONDONTWRITEBYTECODE='1')
        history_args = ['--history', str(self.h)] if operation == 'preflight' else []
        r = subprocess.run([sys.executable, '-B', str(ENTRY), operation, '--manifest', str(self.m), *history_args, *args],
                           cwd=self.root, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(r.stderr, '')
        result = json.loads(r.stdout)
        self.assertIs(result['deployment_allowed'], False)
        self.assertEqual(result['proof_scope'], 'offline_input_validation_only')
        return r.returncode, result

class TestReleasePreflight(ReleaseFixture):
    def test_checked_in_zero_sha_example_is_inert(self):
        self.m.write_bytes((ROOT/'release/manifest.example.json').read_bytes())
        code, out = self.cli('validate')
        self.assertEqual(code, 2)
        self.assertIn('immutable_nonzero_full_sha_required', out['blockers'])

    def test_valid_shape_is_not_a_release_permit(self):
        code, out = self.cli('validate')
        self.assertEqual(code, 0)
        self.assertTrue(out['schema_valid'])
        self.assertIn('approval_unverified', out['blockers'])
        code, out = self.cli()
        self.assertEqual(code, 2)
        self.assertIn('runtime_evidence_missing', out['blockers'])

    def test_all_fixture_claims_still_cannot_grant_deployment(self):
        code, out = self.cli('preflight', '--evidence', str(self.e))
        self.assertEqual(code, 2)
        self.assertTrue(out['offline_checks_passed'])
        self.assertEqual(set(out['blockers']), {'protected_ref_membership_unverified', 'approval_unverified',
            'manifest_authenticity_unverified', 'ci_unverified', 'trusted_server_publisher_unavailable',
            'process_source_not_server_verified','rollback_not_server_verified'})

    def test_well_formed_commit_outside_configured_history_is_rejected(self):
        h = json.loads(self.h.read_text()); h['commits'] = ['4'*40]; self.write(self.h,h)
        code,out = self.cli('preflight','--evidence',str(self.e))
        self.assertEqual(code,2)
        self.assertFalse(out['offline_checks_passed'])
        self.assertIn('candidate_outside_configured_history',out['blockers'])
        for bad in (dict(command='anything'),dict(ref='refs/tags/v1'),dict(commits=['bad']),dict(commits=['1'*40]*2)):
            self.write(self.h,{**h,**bad})
            self.assertFalse(self.cli('preflight','--evidence',str(self.e))[1]['schema_valid'])

    def test_manifest_unknown_fields_refs_shas_types_and_activation_are_rejected(self):
        mutations = [dict(command='do-not-execute'), dict(workflow='deploy'), dict(approval=True),
            dict(schema_version=True), dict(schema_version=2), dict(activation='enabled'), dict(activation=True),
            dict(mode='deploy'), dict(site='other.invalid'), dict(site='gp.jk92.cc.evil.invalid'),
            dict(repository='other/repo'), dict(ref='main'), dict(ref='refs/heads/feature'),
            dict(ref='refs/tags/v1'), dict(ref='refs/heads/main;echo marker'), dict(sha='a'*7),
            dict(sha='A'*40), dict(sha='0'*40), dict(sha=True), dict(release_id='../escape'),
            dict(release_id='$(do-not-execute)'), dict(release_id=''), dict(release_id='x'*65)]
        for patch in mutations:
            with self.subTest(patch=patch):
                self.write(self.m, {**manifest(), **patch})
                code, out = self.cli('validate')
                self.assertEqual(code, 2)
                self.assertFalse(out['schema_valid'])
        m = manifest(); del m['ref']; self.write(self.m, m)
        self.assertEqual(self.cli('validate')[0], 2)

    def test_malformed_duplicate_nonfinite_and_oversize_json_fail_closed(self):
        for text in ('{', '[]', 'null', '{"sha":"x","sha":"y"}', 'NaN', 'Infinity', ' '*65537):
            self.m.write_text(text)
            self.assertEqual(self.cli('validate')[0], 2)
        self.m.write_bytes(b'\xff')
        self.assertEqual(self.cli('validate')[0], 2)

    def test_unknown_nested_fields_and_forged_trust_are_rejected(self):
        base = json.loads(self.e.read_text())
        for target in ('', 'runtime', 'runtime.startup', 'source', 'basis', 'rollback', 'rollback.runtime',
                       'rollback.runtime.startup', 'staging', 'claims'):
            e = copy.deepcopy(base); obj = e
            for part in target.split('.') if target else []: obj = obj[part]
            obj['unknown'] = 'not-authorized'
            self.write(self.e, e)
            self.assertEqual(self.cli('preflight', '--evidence', str(self.e))[0], 2)
            self.assertFalse(self.cli('preflight', '--evidence', str(self.e))[1]['schema_valid'])
        for key in ('approval', 'authenticity', 'ci'):
            e = copy.deepcopy(base); e['claims'][key] = 'verified'; self.write(self.e, e)
            self.assertIn('self_asserted_trust_forbidden', self.cli('preflight','--evidence',str(self.e))[1]['blockers'])

    def test_evidence_omissions_mismatches_and_bad_staging_block(self):
        base = json.loads(self.e.read_text())
        for field, value, expected in (
            ('manifest_sha256','3'*64,'manifest_digest_mismatch'),
            ('runtime.backend','unknown','runtime_facts_missing'),
            ('runtime.data_path',None,'runtime_facts_missing'),
            ('runtime.revision',None,'runtime_facts_missing'),
            ('runtime.startup.monitor_enabled',None,'runtime_facts_missing'),
            ('rollback.rehearsed',False,'rollback_not_matched_or_rehearsed'),
            ('rollback.runtime.backend','sqlite','rollback_not_matched_or_rehearsed'),
            ('rollback.runtime.startup.monitor_enabled',False,'rollback_not_matched_or_rehearsed'),
            *((f'staging.{key}',False,'staging_checks_incomplete') for key in base['staging'])):
            with self.subTest(field=field):
                e = copy.deepcopy(base); obj = e; parts = field.split('.')
                for key in parts[:-1]: obj = obj[key]
                obj[parts[-1]] = value; self.write(self.e, e)
                code, out = self.cli('preflight','--evidence',str(self.e))
                self.assertEqual(code, 2); self.assertIn(expected, out['blockers'])
                self.assertFalse(out['offline_checks_passed'])

    def test_cwd_is_not_entry_and_parallel_checkout_or_main_cannot_replace_it(self):
        e = json.loads(self.e.read_text())
        self.assertNotEqual(e['source']['process_cwd'], e['source']['code_root'])
        self.assertTrue(self.cli('preflight','--evidence',str(self.e))[1]['offline_checks_passed'])
        for replacement in ('/fixture/parallel-checkout', '/fixture/current-main'):
            altered = copy.deepcopy(e)
            altered['runtime']['code_root'] = replacement
            altered['runtime']['entry_path'] = replacement+'/app.py'
            altered['rollback']['runtime'] = copy.deepcopy(altered['runtime'])
            self.write(self.e,altered)
            out = self.cli('preflight','--evidence',str(self.e))[1]
            self.assertFalse(out['offline_checks_passed'])
            self.assertIn('runtime_source_substitution_or_path_mismatch',out['blockers'])
        for claimed_origin in ('cwd', 'git_head_only', 'parallel_checkout', 'current_main'):
            altered = copy.deepcopy(e); altered['source']['origin'] = claimed_origin; self.write(self.e,altered)
            self.assertIn('independent_process_source_required',self.cli('preflight','--evidence',str(self.e))[1]['blockers'])

    def test_partial_blob_matches_detached_unknown_head_or_dirty_entry_never_establish_basis(self):
        base = json.loads(self.e.read_text())
        for field,value,reason in (
            ('source.git_state','unknown','actual_entry_tree_not_confirmed_clean'),
            ('source.git_state','dirty','actual_entry_tree_not_confirmed_clean'),
            ('source.git_head','5'*40,'exact_running_basis_not_reproduced'),
            ('source.git_head',None,'resolved_process_source_incomplete'),
            ('source.tree_sha256','c'*64,'exact_running_basis_not_reproduced'),
            ('source.entry_sha256','c'*64,'exact_running_basis_not_reproduced'),
            ('source.loaded_bytes_proven',None,'resolved_process_source_incomplete'),
            ('source.consistent_snapshot',False,'resolved_process_source_incomplete'),
            ('source.argv_entry',None,'resolved_process_source_incomplete'),
            ('basis.reproduced',False,'exact_running_basis_not_reproduced'),
            ('basis.tree_sha256',None,'exact_running_basis_not_reproduced'),
            ('basis.revision','5'*40,'running_basis_outside_configured_history')):
            with self.subTest(field=field):
                e = copy.deepcopy(base); section,key=field.split('.'); e[section][key]=value;self.write(self.e,e)
                out=self.cli('preflight','--evidence',str(self.e))[1]
                self.assertFalse(out['offline_checks_passed']);self.assertIn(reason,out['blockers'])

    def test_rollback_boolean_alone_cannot_replace_an_exact_restore_receipt(self):
        base=json.loads(self.e.read_text())
        for key,value in (('entry_sha256',None),('artifact_tree_sha256','c'*64),
                          ('restored_tree_sha256','c'*64),('environment_matched',False)):
            e=copy.deepcopy(base);e['rollback'][key]=value;self.write(self.e,e)
            out=self.cli('preflight','--evidence',str(self.e))[1]
            self.assertFalse(out['offline_checks_passed']);self.assertIn('exact_rollback_not_verified',out['blockers'])
        old=copy.deepcopy(base);old['schema_version']=1;self.write(self.e,old)
        self.assertIn('unsupported_evidence_schema',self.cli('preflight','--evidence',str(self.e))[1]['blockers'])
        for section in ('source','basis'):
            missing=copy.deepcopy(base);del missing[section];self.write(self.e,missing)
            self.assertFalse(self.cli('preflight','--evidence',str(self.e))[1]['schema_valid'])

    def test_input_links_devices_and_missing_files_are_not_followed(self):
        self.m.unlink()
        self.m.symlink_to(self.e)
        self.assertEqual(self.cli('validate')[0], 2)
        self.m.unlink(); os.link(self.e, self.m)
        self.assertEqual(self.cli('validate')[0], 2)
        self.m.unlink(); os.mkfifo(self.m)
        self.assertEqual(self.cli('validate')[0], 2)
        self.m.unlink()
        self.assertEqual(self.cli('validate')[0], 2)

    def test_cli_rejects_commands_abbreviations_unknown_options_and_does_not_echo_values(self):
        for operation, args in [('deploy',()), ('restart',()), ('validate',('--execute','FAKE-SECRET-MARKER')),
                                ('validate',('--evidence',str(self.e))), ('preflight',('--approv','yes'))]:
            code, out = self.cli(operation,*args)
            self.assertEqual(code, 2)
            self.assertNotIn('FAKE-SECRET-MARKER',json.dumps(out))

    def test_documented_entrypoint_has_no_writes_network_exec_or_data_discovery(self):
        canary = self.root/'ignored-business-data'; canary.mkdir()
        (canary/'stock.db').write_bytes(b'synthetic database canary, not SQLite')
        (canary/'config.json').write_text('synthetic config canary')
        before = {str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        code, out = self.cli('preflight','--evidence',str(self.e))
        self.assertEqual(code, 2); self.assertTrue(out['offline_checks_passed'])
        after = {str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        audit = '''import os,runpy,sys
def guard(event,args):
 if event.startswith('socket.') or event in ('subprocess.Popen','os.system','os.exec','os.posix_spawn'):
  raise AssertionError('network or process execution attempted')
 if event=='open' and args[2] & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):
  raise AssertionError('write attempted')
sys.addaudithook(guard)
sys.argv=sys.argv[1:]
runpy.run_path(sys.argv[0],run_name='__main__')
'''
        r = subprocess.run([sys.executable,'-B','-c',audit,str(ENTRY),'preflight','--manifest',str(self.m),'--evidence',str(self.e),'--history',str(self.h)],
            capture_output=True,text=True,cwd=self.root,env={**os.environ,'AI_STOCK_DATA_DIR':str(canary)},timeout=10)
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertFalse(json.loads(r.stdout)['deployment_allowed'])
        self.assertEqual(r.stderr,'')


class TestReleaseStagingHostFixture(ReleaseFixture):
    """Real app entry, fixture data, random loopback port, monitor explicitly off."""
    def test_public_host_forwarding_on_loopback_and_cli_still_blocks_production(self):
        data = self.root/'staging-data'; data.mkdir()
        self.write(data/'config.json', {'server': {'token': 'synthetic-fixture-token'}})
        password = secrets.token_urlsafe()
        script = '''import app,sys
def forbidden(*a,**kw):raise AssertionError('Monitor must remain disabled in staging')
app.Monitor.start=forbidden
Original=app.ThreadingHTTPServer
class Server(Original):
 def __init__(self,*a,**kw):
  super().__init__(*a,**kw);print(self.server_port,flush=True)
app.ThreadingHTTPServer=Server
sys.argv=['app.py','--host','127.0.0.1','--port','0','--no-monitor']
app.main()
'''
        env = {k:os.environ[k] for k in ('PATH','LANG','TMPDIR') if k in os.environ}
        env.update(AI_STOCK_DATA_DIR=str(data),AI_STOCK_PASSWORD=password,PYTHONPATH=str(ROOT))
        child = subprocess.Popen([sys.executable,'-B','-c',script],cwd=ROOT,env=env,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        port = None
        def request(method,path,body=None,cookie=None,token=None):
            c = http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            headers={'Host':'gp.jk92.cc','X-Forwarded-Proto':'https','Origin':'https://gp.jk92.cc'}
            if cookie:headers['Cookie']=cookie
            if token:headers['X-Token']=token
            if body is not None:headers['Content-Type']='application/json'
            try:
                c.request(method,path,json.dumps(body) if body is not None else None,headers)
                r=c.getresponse();return r.status,dict(r.getheaders()),r.read()
            finally:c.close()
        try:
            port = int(child.stdout.readline())
            before = {p.name:p.read_bytes() for p in data.iterdir() if p.name in ('stock.db','config.json')}
            self.assertEqual(request('GET','/login')[0],200)
            self.assertEqual(request('GET','/api/committee')[0],401)
            status,headers,_ = request('GET','/')
            self.assertEqual((status,headers['Location']),(302,'/login'))
            status,headers,_ = request('POST','/api/login',{'password':password})
            self.assertEqual(status,200)
            cookie = headers['Set-Cookie'].split(';')[0]
            self.assertIn('HttpOnly',headers['Set-Cookie'])
            self.assertEqual(request('GET','/api/committee',cookie=cookie)[0],401)
            status,_,payload = request('GET','/api/committee',cookie=cookie,token='synthetic-fixture-token')
            self.assertEqual(status,200)
            self.assertEqual(json.loads(payload),[])
            for name, content in before.items():self.assertEqual((data/name).read_bytes(),content)
            self.assertFalse((data/'daily_close.done').exists())
            e = json.loads(self.e.read_text())
            e['staging']['host_forwarding_passed'] = True
            e['staging']['api_auth_passed'] = True
            self.write(self.e,e)
            code,out = self.cli('preflight','--evidence',str(self.e))
            self.assertEqual(code,2);self.assertFalse(out['deployment_allowed'])
        finally:
            child.terminate()
            try:child.wait(timeout=10)
            except subprocess.TimeoutExpired:child.kill();child.wait(timeout=5)
            child.stdout.close()
            if port:
                with socket.socket() as s:
                    s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',port))


if __name__ == '__main__':
    unittest.main()
