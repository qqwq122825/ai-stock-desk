"""AI 自动驾驶：给网页"看"的接口 —— 今天 AI 做了什么（时间线）、自动流程每一环的状态。

设计（一个大脑，两只手）：
  大脑（两个账户共用）：选股 → 投研委员会 → AI 决策（每 N 分钟 + 异动唤醒）
  模拟盘这只手：AI 决策直接成交，止损/止盈/时间止损程序自动执行 —— 你只看
  实盘这只手：AI 决策只生成"待确认订单"，你确认后自己去券商 App 下单
"""
import json
import os
import re
import time

from . import db, market
from .config import DATA_DIR, load_config

ACT_CN = {"buy": "买入", "sell": "卖出"}


def _day_start(days):
    now = market.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return start - (days - 1) * 86400


def _fmt(ts):
    return market.datetime.fromtimestamp(ts, market.CN_TZ).strftime("%m-%d %H:%M")


def timeline(account="paper", days=3, limit=200):
    """把 选股 / 委员会 / AI 决策 / 成交 合成一条时间线（新→旧）。"""
    since = _day_start(days)
    ev = []
    for s in db.all("SELECT * FROM screens WHERE ts>=? AND COALESCE(NULLIF(account,''),'paper')=? ORDER BY id DESC",
                    (since, account)):
        st, rg = db.jloads(s["stats"], {}) or {}, db.jloads(s["regime"], {}) or {}
        top = db.all("SELECT name FROM candidates WHERE screen_id=? ORDER BY rank LIMIT 5", (s["id"],))
        ev.append({"ts": s["ts"], "kind": "screen", "icon": "🔍", "title": "选股：全市场 %s → 过滤后 %s → 候选 %s 只" % (
            st.get("universe", "?"), st.get("passed", "?"),
            db.one("SELECT COUNT(*) n FROM candidates WHERE screen_id=?", (s["id"],))["n"]),
            "detail": "大盘：%s（新开仓上限 %s%%）· 前几名：%s" % (
                rg.get("state", "?"), int(float(rg.get("position_cap", 0) or 0) * 100),
                "、".join(t["name"] for t in top) or "-"), "link": "screen"})
    for r in db.all("SELECT * FROM committee_runs WHERE ts>=? AND COALESCE(NULLIF(account,''),'paper')=? ORDER BY id DESC",
                    (since, account)):
        f = db.jloads(r["final"], {}) or {}
        st = {"approved": ("✅", "通过"), "rejected": ("❌", "否决"), "error": ("⚠️", "出错"),
              "running": ("⏳", "开会中"), "external": ("⏳", "外部AI开会中")}.get(r["status"], ("•", r["status"]))
        detail = f.get("thesis") or f.get("summary") or r["error"] or ""
        if r["status"] == "approved":
            detail = "入场≤%s 止损 %s 目标 %s · %s" % (f.get("entry_max"), f.get("stop_loss"), f.get("target"), detail)
        ev.append({"ts": r["ts"], "kind": "committee", "icon": st[0],
                   "title": "委员会#%d %s %s：%s%s" % (r["id"], r["name"] or "", r["symbol"], st[1],
                                                  " · 置信度 %.2f" % r["confidence"] if r["confidence"] is not None else ""),
                   "detail": detail[:220], "link": "committee", "run_id": r["id"], "trigger": r["trigger"]})
    for d in db.all("SELECT * FROM decisions WHERE ts>=? ORDER BY id DESC", (since,)):
        res = db.jloads(d["results"], {}) or {}
        acts = [a for a in res.get("actions", []) if a.get("account") == account]
        lines = []
        for a in acts:
            if a.get("status") == "filled":
                continue            # 成交单独作为事件显示
            nm = a.get("name") or a.get("symbol")
            if a.get("status") == "pending_confirm":
                lines.append("📝 %s" % a.get("summary"))
            elif a.get("status") == "committee_running":
                lines.append("⏳ 想%s %s：先送委员会#%s 审核" % (ACT_CN.get(a.get("action"), ""), nm, a.get("committee_run")))
            else:
                lines.append("🚫 没执行 %s %s：%s" % (ACT_CN.get(a.get("action"), ""), nm, a.get("error")))
        view = (d["market_view"] or "").strip()
        if not view and not lines:
            continue
        ev.append({"ts": d["ts"], "kind": "decision", "icon": "🧠",
                   "title": "AI 巡检（%s）%s" % (d["trigger"] or d["agent"] or "", "" if acts else "：不操作"),
                   "detail": view[:260], "lines": lines, "link": "ai"})
    for t in db.all("SELECT * FROM trades WHERE account=? AND ts>=? ORDER BY id DESC", (account, since)):
        src = {"ai": "AI", "stop": "止损", "plan": "持仓计划", "manual": "手动", "rule": "规则"}.get(t["source"], t["source"])
        pnl = "，盈亏 %+.2f" % t["pnl"] if t["pnl"] is not None else ""
        ev.append({"ts": t["ts"], "kind": "trade", "icon": "🟥" if t["side"] == "buy" else "🟩",
                   "title": "%s %s %s %d股 @%.3f%s" % (src, ACT_CN.get(t["side"], t["side"]), t["name"], t["shares"],
                                                      t["price"], pnl),
                   "detail": (t["note"] or "")[:200], "link": "orders", "side": t["side"], "pnl": t["pnl"]})
    if account == "live":
        for o in db.all("SELECT * FROM orders WHERE account='live' AND created_at>=? ORDER BY id DESC", (since,)):
            ev.append({"ts": o["created_at"], "kind": "order", "icon": "📝",
                       "title": "待确认单#%d %s %s %d股（%s）" % (o["id"], ACT_CN.get(o["side"], o["side"]), o["name"],
                                                          o["shares"], o["status"]),
                       "detail": (o["reason"] or "")[:200], "link": "orders"})
    ev.sort(key=lambda e: e["ts"], reverse=True)
    for e in ev:
        e["time"] = _fmt(e["ts"])
    return ev[:limit]


def _short(text):
    """仅展示简短的决策理由，不回传请求、服务异常或认证链接。"""
    if not isinstance(text, str):
        return ""
    text = " ".join(text.split())
    if re.search(r"https?://|bearer\s|sk-|token\s*[:=]|api[_ -]?key|密码|密钥", text, re.I):
        return ""
    return text[:160] + ("…" if len(text) > 160 else "")


def _positive(value):
    return type(value) is int and value > 0


def _symbol(value):
    return value if isinstance(value, str) and re.fullmatch(r"(sh|sz|bj)\d{6}", value) else ""


def _recent_actions():
    """限定账户和检索范围；无账户的观望不归给模拟盘。"""
    out = []
    for row in db.all("SELECT id,ts,payload,results,market_view FROM decisions ORDER BY id DESC LIMIT 30"):
        if len(out) >= 3:
            break
        result = db.jloads(row["results"])
        payload = db.jloads(row["payload"])
        if not isinstance(result, dict) or not isinstance(payload, dict):
            continue
        acts, req = result.get("actions"), payload.get("actions", [])
        if not isinstance(acts, list) or not isinstance(req, list) or result.get("decision_id") != row["id"]:
            continue
        if not all(isinstance(a, dict) for a in acts + req):
            continue
        base = {"id": row["id"], "at": row["ts"]}
        for a in acts:
            side = a.get("action")
            if a.get("account") != "paper" or side not in ("buy", "sell"):
                continue
            sym = _symbol(a.get("symbol"))
            item = dict(base, symbol=sym, side=side, name=_short(a.get("name"))[:22],
                        reason=_short(a.get("reason")), state="unknown")
            if a.get("status") == "filled":
                trade = a.get("trade")
                tid = trade.get("trade_id") if isinstance(trade, dict) else None
                if sym and _positive(tid) and db.one(
                        "SELECT id FROM trades WHERE id=? AND decision_id=? AND account='paper' AND source='ai' "
                        "AND symbol=? AND side=?", (tid, row["id"], sym, side)):
                    item.update(state="filled", trade_id=tid)
            elif a.get("status") == "rejected":
                src = a.get("denial_source")
                item.update(state="rejected", denial=src if src in (
                    "authorization", "confidence", "review", "entry", "risk", "execution") else "unknown")
            elif a.get("status") == "committee_running" and _positive(a.get("committee_run")):
                item.update(state="referred", run=a["committee_run"])
            out.append(item)
            if len(out) == 3:
                break
        if acts:
            continue
        if not req:
            out.append(dict(base, state="general", reason=_short(row["market_view"])))
        for a in req:
            if len(out) == 3:
                break
            if str(a.get("action")).lower() != "hold":
                continue
            accounts = a.get("accounts")
            if accounts is not None and (not isinstance(accounts, list) or "paper" not in accounts):
                continue
            out.append(dict(base, state="hold" if accounts else "general",
                            symbol=_symbol(a.get("symbol")), reason=_short(a.get("reason"))))
    return out


def _last_auto_trade():
    t = db.one("SELECT id,ts,account,name,symbol,side,shares,price,source,decision_id,note FROM trades "
               "WHERE account='paper' AND ((source='ai' AND decision_id>0 AND side IN ('buy','sell')) "
               "OR (source IN ('plan','rule') AND side='sell')) ORDER BY id DESC LIMIT 1")
    if t:
        t.update(note=_short(t["note"]), name=_short(t["name"])[:22], symbol=_symbol(t["symbol"]))
    return t


def _call_brief(now):
    """近七天的全系统接口证据；不把连通测试、其他业务或单次成功算作补审。"""
    from . import llm_usage
    raw, partial = llm_usage._tail(384 * 1024)
    latest, blocked = {}, {}
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            ts, source, ok = row["ts"], row["source"], row["ok"]
            if type(ts) not in (int, float) or not 0 < ts <= now:
                raise ValueError
            if ts < now - 7 * 86400:
                continue
            if type(ok) is not bool or not isinstance(source, str):
                raise ValueError
            if source not in llm_usage._sources or source.split(":")[0] not in ("decision", "committee"):
                continue
            group = source.split(":")[0]
            code = row.get("status")
            if code is not None and (type(code) is not int or not 100 <= code < 600 or (ok and not 200 <= code < 300)):
                raise ValueError
            state = "ok" if ok else "balance" if code == 402 else "failed"
            if state == "balance":
                blocked[group] = max(ts, blocked.get(group, 0))
            if group not in latest or ts > latest[group]["at"] or (ts == latest[group]["at"] and not ok):
                latest[group] = {"state": state, "at": ts}
        except (ValueError, KeyError, TypeError, RecursionError):
            partial = True
    for group, stamp in blocked.items():
        latest[group]["balance_at"] = stamp
        if stamp < latest[group]["at"] and latest[group]["state"] == "ok":
            latest[group]["state"] = "after_balance"
    return latest, partial


def _paper_recheck(now):
    """今日定时复核与其回执。未见回执时仅展示一条历史到期事实，不预测是否会触发。"""
    from . import committee
    dt = market.datetime.fromtimestamp(now, market.CN_TZ)
    if dt.weekday() >= 5:
        return
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    since = midnight - (3 if dt.weekday() == 0 else 1) * 86400
    hours = load_config()["committee"]["valid_hours"]
    if type(hours) not in (int, float) or not 0 < hours < float("inf"):
        return
    # 标记由服务端写入 results；payload 中模型自述不能作为复核依据。
    rows = db.all("SELECT id,ts,payload,results FROM decisions WHERE ts>=? AND ts<=? "
                  "AND results LIKE ? ORDER BY id DESC LIMIT 3", (midnight, now, '%"session_recheck"%'))
    matches = []
    for d in rows:
        res = db.jloads(d["results"])
        hint = res.get("session_recheck") if isinstance(res, dict) else None
        if isinstance(hint, dict) and hint.get("account") == "paper":
            matches.append((d, res, hint))
    if len(matches) > 1 or len(rows) == 3:
        return
    query = ("SELECT id,symbol,finished_at FROM committee_runs WHERE account='paper' AND mode='builtin' "
             "AND trigger=? AND intent='open' AND status='approved' AND decision='buy' "
             "AND finished_at>=? AND finished_at<?")
    params = ("每日收盘自动", since, since + 86400)
    before = now
    if matches:
        d, res, hint = matches[0]
        if (not _positive(hint.get("prior_run_id")) or not _symbol(hint.get("symbol"))
                or not _positive(res.get("decision_id")) or res["decision_id"] != d["id"]):
            return
        query += " AND id=? AND symbol=?"
        params += (hint["prior_run_id"], hint["symbol"])
        before = d["ts"]
    else:
        query += (" AND symbol IN (SELECT symbol FROM watchlist) AND id IN "
                  "(SELECT MAX(id) FROM committee_runs WHERE COALESCE(NULLIF(account,''),'paper')='paper' "
                  "GROUP BY symbol)")
    for old in db.all(query + " ORDER BY id DESC LIMIT 30", params):
        end = old["finished_at"] + hours * 3600
        if (not _symbol(old["symbol"]) or not _positive(old["id"]) or end >= before
                or committee._has_regular_session(old["finished_at"], end)):
            continue
        out = dict(account="paper", prior=old["id"], symbol=old["symbol"], expired_at=end, state="expired")
        if matches:
            out.update(id=d["id"], at=d["ts"], state="prompted")
            _recheck_outcome(out, db.jloads(d["payload"]), res, now)
        return out


def _recheck_outcome(out, payload, res, now):
    """提醒、观望、买入意向、审核结果、成交分开核实；不按同股最近一次成交猜关联。"""
    from . import committee
    sym = out["symbol"]

    def same(a):
        try:
            return market.normalize(a.get("symbol")) == sym
        except ValueError:
            return False

    req = payload.get("actions", []) if isinstance(payload, dict) else None
    acts = res.get("actions")
    if not (isinstance(req, list) and isinstance(acts, list) and all(isinstance(a, dict) for a in req + acts)):
        return
    asks = [a for a in req if same(a) and a.get("accounts") == ["paper"]]
    replies = [a for a in acts if same(a) and a.get("account") == "paper"]
    if len(asks) == 1 and not replies and str(asks[0].get("action")).lower() == "hold":
        out.update(state="hold", reason=_short(asks[0].get("reason")))
        return
    if len(replies) != 1 or replies[0].get("action") != "buy":
        return
    a = replies[0]
    if a.get("status") == "rejected":
        out.update(state="rejected", denial=committee._denial_source(replies))
        return
    rid = a.get("committee_run")
    if (len(asks) != 1 or str(asks[0].get("action")).lower() != "buy" or not _positive(rid)
            or rid <= out["prior"] or a.get("status") not in ("committee_running", "filled")):
        return
    run = db.one("SELECT ts,finished_at,status,decision FROM committee_runs WHERE id=? AND account='paper' "
                 "AND symbol=? AND mode='builtin' AND intent='open'", (rid, sym))
    if not run or not out["expired_at"] < run["ts"] <= now:
        return
    out.update(run=rid, state="referred")
    if not run["finished_at"] or not run["ts"] <= run["finished_at"] <= now:
        return
    if run["status"] in ("rejected", "error"):
        out.update(state="declined" if run["status"] == "rejected" else "error")
        return
    if run["status"] != "approved" or run["decision"] != "buy":
        return
    out.update(state="approved")
    did = out["id"]
    if a["status"] == "committee_running":
        follow = db.all("SELECT id,results FROM decisions WHERE id>? AND ts>=? AND ts<=? AND agent=? LIMIT 2",
                        (did, run["finished_at"], now, "committee#%d" % rid))
        if len(follow) != 1:
            return
        did = follow[0]["id"]
        result = db.jloads(follow[0]["results"])
        if not isinstance(result, dict) or result.get("decision_id") != did:
            return
        replies = result.get("actions")
        if not isinstance(replies, list) or len(replies) != 1 or not isinstance(replies[0], dict):
            return
        a = replies[0]
        if (a.get("account") != "paper" or a.get("symbol") != sym or a.get("action") != "buy"
                or not _positive(a.get("committee_run")) or a["committee_run"] != rid):
            return
        if a.get("status") == "rejected":
            out.update(state="rejected", denial=committee._denial_source(replies))
            return
    trade = a.get("trade")
    tid = trade.get("trade_id") if isinstance(trade, dict) else None
    if (a.get("status") == "filled" and _positive(tid) and trade.get("account") == "paper"
            and trade.get("side") == "buy" and trade.get("symbol") == sym and db.one(
                "SELECT id FROM trades WHERE id=? AND decision_id=? AND source='ai' AND account='paper' "
                "AND symbol=? AND side='buy' AND ts>=? AND ts<=?", (tid, did, sym, run["finished_at"], now))):
        out.update(state="filled", trade_id=tid)


def _balance_error(run):
    marker = db.jloads(run["final"])
    return (run["status"] == "error" and run["decision"] is None and isinstance(marker, dict)
            and marker.get("error") is True and marker.get("error_kind") == "balance"
            and type(marker.get("http_status")) is int and marker["http_status"] == 402)


def _balance_fill(out, finished, now):
    """必须是复审完成后的另一条内置决策，且会议号、决策号和成交号三者一致。"""
    rows = db.all("SELECT t.id AS tid,t.shares,t.price,d.id AS did,d.results FROM trades t JOIN decisions d ON d.id=t.decision_id "
                  "WHERE t.account='paper' AND t.symbol=? AND t.source='ai' AND t.side='buy' "
                  "AND d.id>? AND d.ts>=? AND d.ts<=t.ts AND t.ts<=? AND d.agent LIKE ? ORDER BY t.id LIMIT 20",
                  (out["symbol"], out["id"], finished, now, "llm:%"))
    for row in rows:
        res = db.jloads(row["results"])
        if (not isinstance(res, dict) or not _positive(res.get("decision_id")) or res["decision_id"] != row["did"]
                or not isinstance(res.get("actions"), list)):
            continue
        for a in res["actions"]:
            if (not isinstance(a, dict) or a.get("account") != "paper" or a.get("action") != "buy"
                    or a.get("symbol") != out["symbol"] or a.get("status") != "filled" or "recovery_of" in a
                    or not _positive(a.get("committee_run")) or a["committee_run"] != out["run"]):
                continue
            trade = a.get("trade")
            if (isinstance(trade, dict) and trade.get("symbol") == out["symbol"] and trade.get("side") == "buy"
                    and trade.get("account") == "paper" and _positive(trade.get("trade_id"))
                    and trade["trade_id"] == row["tid"] and _positive(trade.get("shares"))
                    and trade["shares"] == row["shares"] and type(trade.get("price")) in (int, float)
                    and trade["price"] > 0 and abs(trade["price"] - float(row["price"])) < 1e-6):
                out.update(state="filled", follow=row["did"], trade_id=row["tid"])
                return


def _paper_balance_review(now):
    """当日最近一场有明确 402 的模拟开仓门禁。只看服务端回执，不从模型文字、余额或其他调用推断。"""
    from . import committee
    dt = market.datetime.fromtimestamp(now, market.CN_TZ)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows = db.all("SELECT id,symbol,ts,finished_at,status,decision,final,committee_runs.trigger FROM committee_runs "
                  "WHERE account='paper' AND mode='builtin' AND intent='open' AND status='error' "
                  "AND (committee_runs.trigger LIKE ? OR committee_runs.trigger=?) "
                  "AND ts>=? AND finished_at>=ts AND finished_at<=? "
                  "ORDER BY id DESC LIMIT 20", ("门禁:llm:%", committee._WATCH_REVIEW, midnight, now))
    old = next((r for r in rows if _balance_error(r) and _symbol(r["symbol"]) and _positive(r["id"])
                and (r["trigger"].startswith("门禁:llm:") or (r["trigger"] == committee._WATCH_REVIEW
                    and committee._watch_origin(r, midnight)))), None)
    if not old:
        return
    prior, sym = old["id"], old["symbol"]
    out = dict(account="paper", prior=prior, symbol=sym, failed_at=old["finished_at"], state="interrupted")
    prefix = committee._PAPER_RETRY
    if old["trigger"] == committee._WATCH_REVIEW:
        out["source"] = "entry_watch"
        prefix = committee._WATCH_RETRY
    rows = db.all("SELECT id,ts,payload,results FROM decisions WHERE ts>=? AND ts<=? AND results LIKE ? "
                  "ORDER BY id DESC LIMIT 60", (old["finished_at"], now, '%"balance_recheck"%'))
    for d in rows:
        res = db.jloads(d["results"])
        hint = res.get("balance_recheck") if isinstance(res, dict) else None
        if (not isinstance(hint, dict) or hint.get("account") != "paper" or hint.get("symbol") != sym
                or not _positive(hint.get("prior_run_id")) or hint["prior_run_id"] != prior
                or not _positive(res.get("decision_id")) or res["decision_id"] != d["id"]):
            continue
        out.update(id=d["id"], at=d["ts"], state="prompted")
        payload = db.jloads(d["payload"])
        req = payload.get("actions") if isinstance(payload, dict) else None
        acts = res.get("actions")
        if not isinstance(req, list) or not isinstance(acts, list) or not all(isinstance(a, dict) for a in req + acts):
            return out

        def same(a):
            try:
                return market.normalize(a.get("symbol")) == sym
            except ValueError:
                return False

        asks = [a for a in req if same(a) and a.get("accounts") == ["paper"]]
        replies = [a for a in acts if same(a) and a.get("account") == "paper"]
        if len(asks) == 1 and not replies and str(asks[0].get("action")).lower() == "hold":
            out.update(state="hold", reason=_short(asks[0].get("reason")))
            return out
        if len(replies) != 1 or replies[0].get("action") != "buy":
            return out
        a = replies[0]
        if a.get("status") == "rejected":
            out.update(state="denied", denial=committee._denial_source(replies))
            return out
        rid = a.get("committee_run")
        if (len(asks) != 1 or str(asks[0].get("action")).lower() != "buy" or a.get("status") != "committee_running"
                or not _positive(a.get("recovery_of")) or a["recovery_of"] != prior
                or not _positive(rid) or rid <= prior):
            return out
        run = db.one("SELECT ts,finished_at,status,decision,final FROM committee_runs WHERE id=? AND symbol=? "
                     "AND account='paper' AND mode='builtin' AND intent='open' AND committee_runs.trigger=?",
                     (rid, sym, prefix + str(prior)))
        if not run or not d["ts"] <= run["ts"] <= now:
            return out
        out.update(run=rid, state="unverified")
        if run["status"] == "running" and not run["finished_at"]:
            out.update(state="reviewing")
        elif run["finished_at"] and run["ts"] <= run["finished_at"] <= now:
            state = committee._referral_state(run)
            if _balance_error(run):
                out.update(state="balance_again")
            elif state in ("error", "legacy_error"):
                out.update(state="error")
            elif state in ("noted", "pass", "wait"):
                out.update(state="wait" if state == "wait" else "declined")
            elif state == "approved" and run["decision"] == "buy":
                out.update(state="approved")
                _balance_fill(out, run["finished_at"], now)
        return out
    return out


def _paper_brief(now):
    # 独立降级：统计读取失败不能影响主快照，更不能触发一次模型请求。
    brief = {"account": "paper"}
    try:
        brief["items"] = _recent_actions()
    except Exception:
        brief["items"] = None
    try:
        brief["trade"] = _last_auto_trade()
    except Exception:
        brief["trade_unavailable"] = True
    try:
        brief["channels"], brief["partial"] = _call_brief(now)
    except Exception:
        brief["channels"] = None
    try:
        brief["recheck"] = _paper_recheck(now)
    except Exception:
        brief["recheck"] = None
    try:
        brief["balance_review"] = _paper_balance_review(now)
    except Exception:
        brief["balance_review_unavailable"] = True
    return brief


def status(monitor=None, account="paper"):
    """自动流程每一环的状态 + 今日统计，给"AI 自动驾驶"卡片用。"""
    cfg = load_config()
    from . import llm
    now = market.now()
    today = now.strftime("%Y%m%d")
    t0 = _day_start(1)
    trading_day = market.is_trading_day(now)
    hm = now.hour * 100 + now.minute
    last_dec = db.one("SELECT ts,trigger FROM decisions ORDER BY id DESC LIMIT 1")
    last_screen = db.one("SELECT ts FROM screens WHERE COALESCE(NULLIF(account,''),'paper')=? ORDER BY id DESC LIMIT 1", (account,))
    mon = monitor.status if monitor is not None else {}
    from . import close_job
    daily_state, daily_note = ("wait" if trading_day else "off"), ""
    try:
        job = close_job.read_state(today)
        if job:
            daily_state = {"done": "done", "running": "run", "retry_wait": "retry", "exhausted": "error"}[job["status"]]
            daily_note = job.get("message", "")
            if (job["status"] != "done" and (hm >= 1700 or not trading_day)
                    and not (job["status"] == "running" and close_job.busy())):
                daily_state, daily_note = "error", "收盘流程未完成；已过自动恢复窗口，需人工检查"
            elif job["status"] == "running" and not close_job.busy():
                daily_state, daily_note = "retry", "上次运行中断，等待检查点恢复"
        else:
            try:
                with open(os.path.join(DATA_DIR, "daily_close.done"), encoding="utf-8") as f:
                    legacy = f.read().strip() == today
            except FileNotFoundError:
                legacy = False
            if legacy:
                daily_state, daily_note = "error", "旧版执行标记，成功状态待核实；不自动重复审核"
    except (OSError, ValueError, TypeError):
        daily_state, daily_note = "error", "收盘检查点不可读，已停止自动补跑"
    iv = cfg["ai"].get("llm_interval_min") or 0
    llm_on = llm.enabled()

    def step(name, when, state, note=""):
        return {"name": name, "when": when, "state": state, "note": note}
    is_open = trading_day and bool(mon.get("market_open"))
    if not trading_day:
        phase, phase_note = "off", "今天休市"
    elif hm < 930:
        phase, phase_note = "wait", "9:30 开盘后开始"
    elif 1130 <= hm < 1300:
        phase, phase_note = "wait", "午休，13:00 继续"
    elif hm >= 1500:
        phase, phase_note = "done", "今天已收盘"
    elif is_open:
        phase, phase_note = "run", ""
    else:
        phase, phase_note = "wait", "等待监控更新"

    pre = db.one("SELECT ts FROM messages WHERE title LIKE '盘前外盘%' AND ok=1 AND ts>=? AND ts<? "
                 "ORDER BY ts DESC LIMIT 1", (t0, t0 + 86400))
    steps = [
        step("盘前简报", "09:00", "done" if pre else ("wait" if trading_day and hm < 930 else "off"),
             ("已推送 %s" % _fmt(pre["ts"])[6:]) if pre else
             ("未记录成功推送" if trading_day and hm >= 930 else "推送隔夜外盘、今日计划")),
        step("AI 巡检决策", "交易时段每 %d 分钟 + 异动唤醒" % iv if iv else "未开启定时",
             phase if llm_on and iv else "off",
             (phase_note if llm_on and iv else "") or ("上次：%s" % _fmt(last_dec["ts"]) if last_dec else "还没有决策")),
        step("盯盘 · 止损止盈", "交易时段每 %s 秒" % cfg["monitor"]["poll_interval_sec"], phase,
             phase_note or ("模拟盘自动执行" if cfg["plans"].get("auto_stop_loss_paper", True) else "只推送提醒")),
        step("收盘选股 + 委员会", "15:05（失败恢复至17:00）", daily_state,
             daily_note or mon.get("daily") or ("上次选股：%s" % _fmt(last_screen["ts"]) if last_screen else "还没选过")),
    ]
    today_cnt = {
        "decisions": db.one("SELECT COUNT(*) n FROM decisions WHERE ts>=?", (t0,))["n"],
        "committee": db.one("SELECT COUNT(*) n FROM committee_runs WHERE ts>=? AND COALESCE(NULLIF(account,''),'paper')=?", (t0, account))["n"],
        "approved": db.one("SELECT COUNT(*) n FROM committee_runs WHERE ts>=? AND COALESCE(NULLIF(account,''),'paper')=? AND status='approved'",
                           (t0, account))["n"],
    }
    for a in ("paper", "live"):
        today_cnt["trades_" + a] = db.one("SELECT COUNT(*) n FROM trades WHERE account=? AND ts>=?", (a, t0))["n"]
    today_cnt["pending"] = db.one("SELECT COUNT(*) n FROM orders WHERE account='live' AND status='pending_confirm'")["n"]
    result = {"ai_accounts": cfg["ai"]["accounts"], "llm_enabled": llm_on, "llm_model": cfg["ai"].get("llm_model"),
            "phase_note": phase_note, "trading_day": trading_day, "market_open": phase == "run",
            "session": mon.get("session"), "steps": steps, "today": today_cnt,
            "committee_required": cfg["committee"]["required_for_buy"]}
    if account == "paper":
        result["paper_brief"] = _paper_brief(now.timestamp())
    return result
