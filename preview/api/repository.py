"""Paper-only queries against the isolated MySQL preview schema, not the trading DB."""
import os
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB = "stock_desk_preview"
USER = "stock_preview_ro"
CN = timezone(timedelta(hours=8))
POOL = """
SELECT s.ts AS screen_ts,c.symbol,c.name,c.`rank`,c.score,r.id AS review_id,r.status
FROM (SELECT id,ts FROM screens WHERE account='paper' ORDER BY id DESC LIMIT 1) s
LEFT JOIN candidates c ON c.screen_id=s.id
LEFT JOIN committee_runs r ON r.id=(
    SELECT MAX(m.id) FROM committee_runs m WHERE m.account='paper' AND m.symbol=c.symbol
)
ORDER BY c.`rank`,c.symbol LIMIT 20
"""
DETAIL = """
SELECT id,symbol,name,status,error FROM committee_runs
WHERE account='paper' AND id=%s
"""


def connection_factory(env=None):
    """Validate configuration once. Never inherit MySQL defaults or attempt TCP."""
    env = os.environ if env is None else env
    sock = env.get("PREVIEW_DB_SOCKET", "")
    password = env.get("PREVIEW_DB_PASSWORD")
    if (env.get("PREVIEW_DB_NAME", DB) != DB or env.get("PREVIEW_DB_USER", USER) != USER
            or not sock or not Path(sock).is_absolute() or not password):
        raise ValueError("需要预览库专用的本地 socket 和只读账户，不能使用其他数据库")
    import pymysql

    def connect():
        return pymysql.connect(unix_socket=sock, database=DB, user=USER, password=password,
                               charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
                               connect_timeout=3, read_timeout=5, write_timeout=5,
                               autocommit=True, local_infile=False)
    return connect


def safe_error(value):
    """Expose a category, never raw provider errors (may include keys/URLs)."""
    if not value:
        return None
    for code, msg in (("429", "服务限流"), ("402", "额度不足"),
                      ("401", "认证失败"), ("403", "访问被拒绝")):
        if re.search(r"\b" + code + r"\b", str(value)):
            return f"HTTP {code}：{msg}"
    if re.search(r"超时|timeout|timed out", str(value), re.I):
        return "服务连接超时"
    return "审核未完成；详细故障信息未在预览版公开"


class Repository:
    def __init__(self, connect):
        self.connect = connect

    def read(self, sql, params=()):
        # One connection per request; never share a cursor between HTTP threads.
        with closing(self.connect()) as conn, conn.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall()

    def health(self):
        # Also verifies that the read-only account can see the three expected tables.
        self.read("SELECT 1 FROM screens s JOIN candidates c ON c.screen_id=s.id "
                  "JOIN committee_runs r ON r.symbol=c.symbol WHERE 1=0")
        return {"ok": True, "database": "mysql", "account": "paper"}

    def candidates(self):
        rows = self.read(POOL)
        ts = rows[0]["screen_ts"] if rows else None
        return {"as_of": datetime.fromtimestamp(float(ts), CN).isoformat() if ts is not None else None,
                "items": [{"symbol": r["symbol"], "name": r["name"], "rank": int(r["rank"]),
                           "score": float(r["score"]) if r["score"] is not None else None,
                           "review": {"id": int(r["review_id"]), "status": r["status"]}
                           if r["review_id"] is not None else None} for r in rows if r["symbol"]]}

    def review(self, rid):
        rows = self.read(DETAIL, (rid,))
        if not rows:
            return None
        r = rows[0]
        return {"id": int(r["id"]), "symbol": r["symbol"], "name": r["name"],
                "status": r["status"], "error": safe_error(r["error"])}
