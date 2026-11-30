#!/usr/bin/env python3
"""An isolated, socket-only Oracle MySQL 8/9 preview; never reads project data."""
from pathlib import Path
import argparse
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
TMP = Path('/tmp').resolve()
DB = 'stock_desk_preview'
USER = 'stock_preview_ro'


def binary(name):
    path = shutil.which(name)
    if not path:
        raise SystemExit('Missing MySQL program: ' + name)
    return str(Path(path).resolve())


def env(root):
    # In particular: no inherited MYSQL_PWD, MYSQL_HOME or login-path.
    return {'PATH': os.environ['PATH'], 'HOME': str(root),
            'MYSQL_TEST_LOGIN_FILE': str(root / 'unused.login')}


def guard(path):
    root = Path(path).resolve()
    if (root.parent != TMP or not re.fullmatch(r'stock-vue-mysql-[a-zA-Z0-9_\-]+', root.name)
            or not root.is_dir() or root.stat().st_uid != os.geteuid()
            or root.stat().st_mode & 0o077 or not (root / 'preview.marker').is_file()):
        raise SystemExit('Expected the private directory printed by sandbox.py start')
    return root


def mysql(root, sql, login=None, check=True):
    opts = ['--defaults-file=' + str(root / (login + '.cnf'))] if login else ['--no-defaults', '--user=root']
    cmd = [binary('mysql'), *opts, '--protocol=SOCKET', '--socket=' + str(root / 'mysql.sock'),
           '--connect-timeout=3', '--default-character-set=utf8mb4', '--batch', '--skip-column-names']
    p = subprocess.run(cmd, input=sql, text=True, capture_output=True, env=env(root))
    if check and p.returncode:
        # Do not relay bootstrap statements, auth material or raw SQL errors.
        raise RuntimeError('MySQL command failed (%s): inspect the private instance log' % p.returncode)
    return p


def assert_instance(root):
    out = mysql(root, 'SELECT @@datadir, @@socket, @@skip_networking;', 'admin').stdout.strip().split('\t')
    if len(out) != 3 or (Path(out[0]).resolve(), Path(out[1]).resolve(), out[2]) != (
            root / 'data', root / 'mysql.sock', '1'):
        raise RuntimeError('Refusing: server identity does not match this private sandbox')


def check(root):
    assert_instance(root)
    rows = mysql(root, 'SELECT COUNT(*) FROM stock_desk_preview.candidates WHERE screen_id=20;', 'reader').stdout.strip()
    if rows != '5':
        raise RuntimeError('unexpected fixture count')
    denied = mysql(root, "UPDATE stock_desk_preview.committee_runs SET status=status WHERE 1=0;", 'reader', check=False)
    if not denied.returncode or '1142' not in denied.stderr:
        raise RuntimeError('read-only grant check failed')
    print('socket-only: yes | paper fixture rows: 5 | UPDATE denied: 1142', file=sys.stderr)


def start():
    if os.geteuid() == 0:
        raise SystemExit('Run this preview as a regular, unprivileged Unix user.')
    server = binary('mysqld')
    binary('mysql')
    version = subprocess.check_output([server, '--no-defaults', '--version'], text=True)
    if not re.search(r'\bVer (8|9)\.', version) or 'MariaDB' in version:
        raise SystemExit('This preview requires Oracle MySQL 8.x or 9.x')
    root = Path(tempfile.mkdtemp(prefix='stock-vue-mysql-', dir=TMP))
    print('Creating private demo at ' + str(root), file=sys.stderr)
    for d in ('data', 'tmp', 'files'):
        (root / d).mkdir(mode=0o700)
    (root / 'preview.marker').write_text('isolated-stock-preview-v1\n')
    # All writable storage, socket, logs and credentials are inside this directory.
    common = [server, '--no-defaults', '--basedir=' + str(Path(server).parent.parent),
              '--datadir=' + str(root / 'data'), '--socket=' + str(root / 'mysql.sock'),
              '--pid-file=' + str(root / 'mysqld.pid'), '--tmpdir=' + str(root / 'tmp'),
              '--log-error=' + str(root / 'mysqld.log'), '--secure-file-priv=' + str(root / 'files'),
              '--skip-networking', '--mysqlx=OFF', '--skip-log-bin', '--innodb-buffer-pool-size=64M']
    subprocess.run(common + ['--initialize-insecure'], cwd=root, env=env(root), check=True)
    proc = subprocess.Popen(common, cwd=root, env=env(root), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        for _ in range(120):
            if proc.poll() is not None:
                raise RuntimeError('mysqld exited; see private log: ' + str(root / 'mysqld.log'))
            if (root / 'mysql.sock').is_socket() and mysql(root, 'SELECT 1;', check=False).returncode == 0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('Timed out waiting for the new MySQL socket')
        # Random hex avoids quoting ambiguities. No credential in argv or stdout.
        admin, reader = secrets.token_hex(24), secrets.token_hex(24)
        mysql(root, f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{admin}';")
        for label, user, password in [('admin','root',admin), ('reader',USER,reader)]:
            (root / (label+'.cnf')).write_text(f"[client]\nuser={user}\npassword={password}\n")
        assert_instance(root)
        mysql(root, (HERE/'schema.sql').read_text(encoding='utf-8'), 'admin')
        mysql(root, (HERE/'fixtures.sql').read_text(encoding='utf-8'), 'admin')
        mysql(root, f"CREATE USER '{USER}'@'localhost' IDENTIFIED BY '{reader}';\n" +
              (HERE/'grants.sql').read_text(encoding='utf-8'), 'admin')
        vals = {'PREVIEW_DB_SOCKET': str(root/'mysql.sock'), 'PREVIEW_DB_NAME':DB,
                'PREVIEW_DB_USER':USER, 'PREVIEW_DB_PASSWORD':reader}
        (root/'runtime.env').write_text(''.join(f'export {k}={shlex.quote(v)}\n' for k,v in vals.items()))
        check(root)
        print(root)
    except BaseException:
        # Only the exact child started by this call; keep files for diagnosis.
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=45)
        raise


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='mode', required=True)
    sub.add_parser('start')
    for cmd in ('check','stop'):
        sub.add_parser(cmd).add_argument('directory')
    a = parser.parse_args()
    if a.mode == 'start':
        start()
    else:
        root = guard(a.directory)
        if a.mode == 'check':
            check(root)
        else:
            assert_instance(root)
            mysql(root, 'SHUTDOWN;', 'admin')
            for _ in range(180):
                if not (root/'mysqld.pid').exists() and not (root/'mysql.sock').exists():
                    print('Stopped isolated preview; files retained at', root)
                    return
                time.sleep(.25)
            raise SystemExit('Shutdown requested; still waiting for private socket/pid cleanup')


if __name__ == '__main__':
    main()
