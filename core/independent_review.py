"""Append-only human annotations. Never imported by execution or trading gates."""
import math
import time
import uuid

from . import db

STATUSES = {"observe", "not_passed"}


def history(run_id):
    return db.all("SELECT * FROM committee_independent_reviews WHERE run_id=? ORDER BY id DESC", (run_id,))


def record(body, actor):
    if not actor:
        raise ValueError("需要已登录的维护者会话")
    fields = {"account", "run_id", "symbol", "run_ts", "status", "conclusion", "request_id", "previous_id"}
    if not isinstance(body, dict) or set(body) != fields:
        raise ValueError("独立复核参数不完整或包含额外字段")
    rid, previous = body["run_id"], body["previous_id"]
    if (type(rid) is not int or not 0 < rid <= 2**53-1
            or type(previous) is not int or not 0 <= previous <= 2**53-1):
        raise ValueError("会议编号或复核版本无效")
    if body["account"] != "paper" or not isinstance(body["status"], str) or body["status"] not in STATUSES:
        raise ValueError("只允许模拟盘继续观察或不通过的独立复核")
    conclusion = body["conclusion"]
    if not isinstance(conclusion, str) or not 1 <= len(conclusion.strip()) <= 500:
        raise ValueError("请填写 1–500 字的简短结论")
    key = body["request_id"]
    try:
        if not isinstance(key, str) or str(uuid.UUID(key)) != key:
            raise ValueError()
    except (ValueError, AttributeError):
        raise ValueError("无效的幂等请求编号") from None
    ts = body["run_ts"]
    if type(ts) not in (int, float) or not 0 < ts < 1e12 or not math.isfinite(ts):
        raise ValueError("会议时间无效")
    with db.tx() as c:
        run = c.execute("SELECT account,status,symbol,ts FROM committee_runs WHERE id=?", (rid,)).fetchone()
        if not run or run["account"] != "paper" or run["status"] != "error":
            raise ValueError("只能记录原状态为失败的模拟盘会议")
        if run["symbol"] != body["symbol"] or run["ts"] != ts:
            raise ValueError("会议股票或时间不匹配，请重新读取")
        existing = c.execute("SELECT * FROM committee_independent_reviews WHERE request_id=?", (key,)).fetchone()
        if existing:
            row = dict(existing)
            if (row["run_id"], row["status"], row["conclusion"], row["previous_id"], row["actor"]) != (
                    rid, body["status"], conclusion.strip(), previous, actor):
                raise ValueError("请求编号已用于另一条复核")
            return row
        latest = c.execute("SELECT id FROM committee_independent_reviews WHERE run_id=? ORDER BY id DESC LIMIT 1",
                           (rid,)).fetchone()
        if previous != (latest["id"] if latest else 0):
            raise ValueError("已有新的复核，请重新读取后再记录")
        cur = c.execute("INSERT INTO committee_independent_reviews"
                        "(run_id,created_at,status,conclusion,actor,request_id,previous_id) VALUES(?,?,?,?,?,?,?)",
                        (rid, time.time(), body["status"], conclusion.strip(), actor, key, previous))
        return dict(c.execute("SELECT * FROM committee_independent_reviews WHERE id=?", (cur.lastrowid,)).fetchone())
