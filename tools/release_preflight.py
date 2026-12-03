#!/usr/bin/env python3
"""Phase 1, offline input validation only. No deploy command or production permit."""
import argparse
import hashlib
import json
import os
import posixpath
import re
import stat
import sys

LIMIT = 65536
MANIFEST_KEYS = {'schema_version', 'mode', 'site', 'repository', 'ref', 'sha', 'release_id', 'activation'}
RUNTIME_KEYS = {'revision', 'backend', 'data_path', 'startup', 'entry_path', 'code_root'}
SOURCE_KEYS = {'origin', 'process_cwd', 'argv_entry', 'resolved_entry', 'code_root', 'git_head',
               'git_state', 'entry_sha256', 'tree_sha256', 'consistent_snapshot', 'loaded_bytes_proven'}
STAGING_KEYS = {'fixture_only', 'no_monitor', 'host_forwarding_passed', 'api_auth_passed', 'business_state_unchanged'}
TRUST_BLOCKERS = ['protected_ref_membership_unverified', 'approval_unverified',
                  'manifest_authenticity_unverified', 'ci_unverified', 'trusted_server_publisher_unavailable',
                  'process_source_not_server_verified', 'rollback_not_server_verified']


class Invalid(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Invalid(code)


def exact(obj, keys):
    require(type(obj) is dict and set(obj) == set(keys), 'unknown_or_missing_fields')


def sha(value, length=40):
    return type(value) is str and re.fullmatch('[0-9a-f]{%d}' % length, value) is not None and value != '0'*length


def pairs(items):
    obj = {}
    for key, value in items:
        require(key not in obj, 'duplicate_json_key')
        obj[key] = value
    return obj


def load(path):
    """Only explicit, bounded regular files; no stdin, links, devices or discovery."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= LIMIT,
                'input_not_bounded_regular_file')
        raw = os.read(fd, LIMIT + 1)
        require(len(raw) <= LIMIT, 'input_too_large')
    finally:
        os.close(fd)
    def constant(_):
        raise Invalid('nonfinite_json_number')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=constant), hashlib.sha256(raw).hexdigest()


def validate_manifest(m):
    exact(m, MANIFEST_KEYS)
    require(type(m['schema_version']) is int and m['schema_version'] == 1, 'unsupported_schema')
    require(m['mode'] == 'prepare_only' and m['activation'] == 'disabled', 'activation_forbidden')
    require(m['site'] == 'gp.jk92.cc', 'site_not_allowed')
    require(m['repository'] == 'qqwq122825/ai-stock-desk', 'repository_not_allowed')
    require(m['ref'] == 'refs/heads/main', 'ref_not_allowed')
    require(sha(m['sha']), 'immutable_nonzero_full_sha_required')
    require(type(m['release_id']) is str and re.fullmatch('[a-z0-9][a-z0-9-]{0,63}', m['release_id']) is not None,
            'invalid_release_id')


def local_path(path):
    require(path is None or (type(path) is str and path.startswith('/') and not path.startswith('//')
            and len(path) <= 1024 and posixpath.normpath(path) == path
            and not any(ord(c) < 32 for c in path)), 'invalid_local_path')


def runtime(r):
    exact(r, RUNTIME_KEYS)
    require(r['revision'] is None or sha(r['revision']), 'invalid_runtime_revision')
    require(type(r['backend']) is str and r['backend'] in ('unknown', 'sqlite', 'mysql'), 'invalid_backend')
    for name in ('data_path', 'entry_path', 'code_root'):
        local_path(r[name])
    startup = r['startup']
    exact(startup, {'host', 'port', 'monitor_enabled'})
    require(startup['host'] in ('127.0.0.1', '::1'), 'nonloopback_startup_host')
    require(type(startup['port']) is int and 0 < startup['port'] <= 65535, 'invalid_startup_port')
    require(startup['monitor_enabled'] is None or type(startup['monitor_enabled']) is bool, 'invalid_monitor_flag')


def validate_evidence(e):
    exact(e, {'schema_version', 'kind', 'manifest_sha256', 'runtime', 'source', 'basis', 'rollback', 'staging', 'claims'})
    require(type(e['schema_version']) is int and e['schema_version'] == 2, 'unsupported_evidence_schema')
    require(e['kind'] == 'offline_fixture', 'only_offline_fixture_evidence_supported')
    require(sha(e['manifest_sha256'], 64), 'invalid_manifest_digest')
    runtime(e['runtime'])
    source = e['source']
    exact(source, SOURCE_KEYS)
    require(source['origin'] == 'resolved_process_entry', 'independent_process_source_required')
    for name in ('process_cwd', 'argv_entry', 'resolved_entry', 'code_root'):
        local_path(source[name])
    require(source['git_head'] is None or sha(source['git_head']), 'invalid_source_head')
    require(source['git_state'] in ('clean', 'dirty', 'unknown'), 'invalid_git_state')
    for name in ('entry_sha256', 'tree_sha256'):
        require(source[name] is None or sha(source[name], 64), 'invalid_source_fingerprint')
    for name in ('consistent_snapshot', 'loaded_bytes_proven'):
        require(source[name] is None or type(source[name]) is bool, 'invalid_source_observation')
    basis = e['basis']
    exact(basis, {'origin', 'revision', 'entry_sha256', 'tree_sha256', 'reproduced'})
    require(basis['origin'] == 'independent_reproduction', 'independent_reproduction_required')
    require(basis['revision'] is None or sha(basis['revision']), 'invalid_basis_revision')
    for name in ('entry_sha256', 'tree_sha256'):
        require(basis[name] is None or sha(basis[name], 64), 'invalid_basis_fingerprint')
    require(type(basis['reproduced']) is bool, 'invalid_reproduction_claim')
    exact(e['rollback'], {'runtime', 'rehearsed', 'origin', 'entry_sha256', 'artifact_tree_sha256',
                          'restored_tree_sha256', 'environment_matched'})
    runtime(e['rollback']['runtime'])
    require(type(e['rollback']['rehearsed']) is bool, 'invalid_rollback_claim')
    require(e['rollback']['origin'] == 'independent_restore_receipt', 'independent_rollback_receipt_required')
    for name in ('entry_sha256', 'artifact_tree_sha256', 'restored_tree_sha256'):
        require(e['rollback'][name] is None or sha(e['rollback'][name], 64), 'invalid_rollback_fingerprint')
    require(type(e['rollback']['environment_matched']) is bool, 'invalid_rollback_environment_claim')
    exact(e['staging'], STAGING_KEYS)
    require(all(type(v) is bool for v in e['staging'].values()), 'invalid_staging_claim')
    exact(e['claims'], {'approval', 'authenticity', 'ci'})
    # A file cannot promote itself to an authenticated attestation.
    require(all(v == 'unverified' for v in e['claims'].values()), 'self_asserted_trust_forbidden')


def validate_history(h):
    exact(h, {'schema_version', 'kind', 'repository', 'ref', 'commits'})
    require(type(h['schema_version']) is int and h['schema_version'] == 1, 'unsupported_history_schema')
    require(h['kind'] == 'offline_fixture_history', 'only_offline_history_supported')
    require(h['repository'] == 'qqwq122825/ai-stock-desk' and h['ref'] == 'refs/heads/main', 'history_source_not_allowed')
    commits = h['commits']
    require(type(commits) is list and 1 <= len(commits) <= 512 and all(sha(x) for x in commits)
            and len(set(commits)) == len(commits), 'invalid_history_commits')


def preflight(e, digest, h, candidate):
    issues = []
    if h is None:
        issues.append('code_history_missing')
    elif candidate not in h['commits']:
        issues.append('candidate_outside_configured_history')
    if e is None:
        return issues + ['runtime_evidence_missing', 'rollback_evidence_missing', 'staging_evidence_missing']
    if e['manifest_sha256'] != digest:
        issues.append('manifest_digest_mismatch')
    r = e['runtime']
    if (r['revision'] is None or r['backend'] == 'unknown' or r['data_path'] is None
            or r['startup']['monitor_enabled'] is None or r['entry_path'] is None or r['code_root'] is None):
        issues.append('runtime_facts_missing')
    source, basis = e['source'], e['basis']
    if (any(source[k] is None for k in SOURCE_KEYS - {'origin', 'git_state'})
            or source['consistent_snapshot'] is not True or source['loaded_bytes_proven'] is not True):
        issues.append('resolved_process_source_incomplete')
    if (source['code_root'] is None or source['resolved_entry'] != posixpath.join(source['code_root'], 'app.py')
            or r['entry_path'] != source['resolved_entry'] or r['code_root'] != source['code_root']):
        issues.append('runtime_source_substitution_or_path_mismatch')
    if source['git_state'] != 'clean':
        issues.append('actual_entry_tree_not_confirmed_clean')
    if (not basis['reproduced'] or basis['revision'] is None or basis['revision'] != r['revision']
            or basis['revision'] != source['git_head'] or basis['entry_sha256'] is None
            or basis['tree_sha256'] is None or basis['entry_sha256'] != source['entry_sha256']
            or basis['tree_sha256'] != source['tree_sha256']):
        issues.append('exact_running_basis_not_reproduced')
    if h is None or basis['revision'] not in h['commits']:
        issues.append('running_basis_outside_configured_history')
    if e['rollback']['runtime'] != r or not e['rollback']['rehearsed']:
        issues.append('rollback_not_matched_or_rehearsed')
    rollback = e['rollback']
    if (not rollback['environment_matched'] or rollback['entry_sha256'] is None
            or rollback['entry_sha256'] != source['entry_sha256'] or rollback['artifact_tree_sha256'] is None
            or rollback['artifact_tree_sha256'] != source['tree_sha256']
            or rollback['restored_tree_sha256'] != rollback['artifact_tree_sha256']):
        issues.append('exact_rollback_not_verified')
    if not all(e['staging'].values()):
        issues.append('staging_checks_incomplete')
    return issues


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's usual error can echo arbitrary CLI values, including secrets.
        raise Invalid('invalid_arguments')


def main(argv=None):
    result = {'proof_scope': 'offline_input_validation_only', 'deployment_allowed': False,
              'schema_valid': False, 'offline_checks_passed': False}
    try:
        parser = Parser(description=__doc__, allow_abbrev=False)
        parser.add_argument('operation', choices=['validate', 'preflight'])
        parser.add_argument('--manifest', required=True)
        parser.add_argument('--evidence')
        parser.add_argument('--history')
        args = parser.parse_args(argv)
        m, digest = load(args.manifest)
        validate_manifest(m)
        require(args.operation == 'preflight' or (args.evidence is None and args.history is None), 'evidence_requires_preflight')
        e = None
        h = None
        if args.evidence is not None:
            e, _ = load(args.evidence)
            validate_evidence(e)
        if args.history is not None:
            h, _ = load(args.history)
            validate_history(h)
        result['schema_valid'] = True
        if args.operation == 'validate':
            result.update(offline_checks_passed=True, blockers=list(TRUST_BLOCKERS))
            code = 0  # This means shape only, and is NEVER a deployment permit.
        else:
            issues = preflight(e, digest, h, m['sha'])
            result.update(offline_checks_passed=not issues, blockers=issues + TRUST_BLOCKERS)
            code = 2  # Even perfect fixtures cannot authorize a release.
    except Invalid as exc:
        result['blockers'] = [str(exc)]
        code = 2
    except (OSError, UnicodeError, ValueError, RecursionError, OverflowError, TypeError):
        result['blockers'] = ['input_unreadable_or_invalid_json']
        code = 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == '__main__':
    sys.exit(main())
