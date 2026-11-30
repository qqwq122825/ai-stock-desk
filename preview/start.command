#!/bin/bash
# Run as a regular user. Do not source this script.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"; export PATH
PORT="${PREVIEW_HTTP_PORT:-18768}"
PY="${PREVIEW_PYTHON:-python3}"
for tool in "$PY" node npm mysql mysqld; do
  command -v "$tool" >/dev/null || { echo "缺少工具：$tool，请看 preview/README.md"; exit 1; }
done
"$PY" - "$PORT" <<'PY'
import socket,sys
p=int(sys.argv[1])
if not 1024<=p<=65535: raise SystemExit('请使用 1024–65535 的本地端口')
with socket.socket() as s:
    try:s.bind(('127.0.0.1',p))
    except OSError:raise SystemExit(f'本机端口 {p} 已被使用：若已经启动预览，可直接打开原网页；否则用 PREVIEW_HTTP_PORT 选其他端口。')
PY
if [ ! -x preview/.venv/bin/python ]; then "$PY" -m venv preview/.venv; fi
py="$PWD/preview/.venv/bin/python"
"$py" -m pip --disable-pip-version-check install --require-hashes -r preview/requirements.txt
(cd preview/frontend && npm ci --include=dev --no-fund --no-audit && npm run build)
DB_DIR=$("$py" preview/db/sandbox.py start)
cleanup() { "$py" preview/db/sandbox.py stop "$DB_DIR" || echo "请按 README 手动停止该预览实例：$DB_DIR" >&2; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
# This private path was just produced by our child under a new 0700 directory.
. "$DB_DIR/runtime.env"
printf '\nVue + MySQL 模拟盘预览：http://127.0.0.1:%s/ （Ctrl-C 停止本次服务和数据库）\n' "$PORT"
"$py" -m preview.api.server --port "$PORT"
