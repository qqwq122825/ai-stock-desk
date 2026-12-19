"""AI 决策管道：build_context() 给 AI 看的全部信息 → AI 输出决策 JSON → apply_decision() 风控+执行。

外部定时 AI（每10分钟）和内置大模型（异动触发）走同一套函数。决策 JSON 格式见 AGENT_PROMPT.md。
"""
import csv
import json
import logging
import math
import os
import time

from . import broker, db, indicators, market, notify, rules
from .broker import OrderError
from .config import DATA_DIR, load_config
from .decision_format import validate_decision

log = logging.getLogger("agent")
TICK_DIR = os.path.join(DATA_DIR, "ticks")


# ---------------- 秒级 tick 文件 ----------------
TICK_HEADER = ["ts", "time", "price", "volume", "amount"] + \
    ["b%d%s" % (i, k) for i in range(1, 6) for k in ("p", "v")] + \
    ["a%d%s" % (i, k) for i in range(1, 6) for k in ("p", "v")]


def tick_path(sym, day=None):
    day = day or market.now().strftime("%Y%m%d")
    return os.path.join(TICK_DIR, day, sym + ".csv")


def append_tick(q):
    path = tick_path(q["symbol"])
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    row = [round(q["fetched_at"], 1), q["time"], q["price"], q["volume"], round(q["amount"])]
    for p, v in q["bids"]:
        row += [p, v]
    for p, v in q["asks"]:
        row += [p, v]
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(TICK_HEADER)
        w.writerow(row)


def read_ticks(sym, n=200, day=None):
    path = tick_path(market.normalize(sym), day)
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))[-n:]
    out = []
    for r in rows:
        try:
            out.append({k: (float(v) if k != "time" else v) for k, v in r.items()})
        except ValueError:
            continue
    return out


def tick_stats(sym):
    ticks = read_ticks(sym, 400)
    if len(ticks) < 2:
        return None
    last = ticks[-1]
    res = {"ticks_today_file": tick_path(market.normalize(sym)), "last_time": last["time"]}
    for label, sec in (("1m", 60), ("5m", 300), ("15m", 900)):
        old = [t for t in ticks if last["ts"] - t["ts"] >= sec]
        if old and old[-1]["price"]:
            o = old[-1]
            res["chg_%s_pct" % label] = round((last["price"] / o["price"] - 1) * 100, 2)
            res["vol_%s_lots" % label] = int((last["volume"] - o["volume"]) / 100)
    return res


# ---------------- 上下文 ----------------
def _compact_quote(q):
    ob = indicators.orderbook(q)
    vwap = q["amount"] / q["volume"] if q["volume"] else None
    return {
        "name": q["name"], "price": q["price"], "pct": q["pct"], "open": q["open"], "high": q["high"],
        "low": q["low"], "prev_close": q["prev_close"], "limit_up": q["limit_up"], "limit_down": q["limit_down"],
        "vwap": round(vwap, 3) if vwap else None, "amount_yi": round(q["amount"] / 1e8, 2),
        "turnover_pct": q["turnover"], "vol_ratio": q["vol_ratio"], "pe": q["pe"], "pb": q["pb"],
        "total_mv_yi": q["total_mv"], "bid1": q["bids"][0], "ask1": q["asks"][0],
        "orderbook": ob, "suspended": q["suspended"], "quote_time": q["time"],
    }


_kcache = {}


def daily_kline(sym, count=150):
    key = (sym, market.today_str())
    if key not in _kcache:
        try:
            _kcache[key] = market.get_kline(sym, "day", count)
        except Exception as e:
            log.warning("日K获取失败 %s: %s", sym, e)
            return []
    return _kcache[key]


def model_risk_limits(risk):
    """只给模型解释单笔限额的零值约定，不写回配置，不产生买入许可。"""
    limit = risk.get("max_order_value")
    if type(limit) not in (int, float) or limit < 0 or (type(limit) is float and not math.isfinite(limit)):
        note = "单笔金额上限缺失或无效，不得推定为不限额。"
    elif limit == 0:
        note = "max_order_value=0 仅表示未另设单笔金额上限，不代表买入通道关闭，也不代表允许买入。"
    else:
        note = "max_order_value 是每笔买入金额的额外上限（元），不是可用资金或目标金额。"
    note += ("以本次结构化风控字段为准，不沿用历史决策或日志对限额的解释。"
             "大盘、情绪或委员会的适用仓位上限为 0 仍禁止开仓和加仓；授权、资金和其余风控仍须满足。")
    return dict(risk, max_order_value_note=note)


def _paper_session_recheck(cfg, screen, items, watch, quotes, snap, regime, emotion):
    """上一工作日的观察池或未覆盖盘中的过期批准：仅提示一次，不授权、不续签。"""
    from datetime import timedelta
    from . import close_job, committee
    now = market.now()
    hm = now.strftime("%H%M")
    gate = cfg["committee"]
    hours = gate["valid_hours"]
    if (not ("0940" <= hm < "1130" or "1300" <= hm < "1450")
            or not market.is_market_open(now) or now.weekday() >= 5
            or not gate["required_for_buy"] or not gate["auto_run_builtin"]
            or type(hours) not in (int, float) or not math.isfinite(hours) or hours <= 0
            or not snap["ai_controlled"] or screen.get("account") != "paper"):
        return
    day = now.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    since = market.datetime.combine(day, market.datetime.min.time(), market.CN_TZ).timestamp()
    if not since <= screen["ts_epoch"] < since + 86400:
        return
    state = close_job.read_state(day.strftime("%Y%m%d"))
    if not state:
        return
    cp = state["checkpoint"]
    part = cp.get("accounts", {}).get("paper")
    if (not part or "paper" not in cp.get("account_order", ["paper"])
            or part["screen"].get("account", "paper") != "paper"
            or type(screen["screen_id"]) is not int or screen["screen_id"] <= 0
            or part["screen"]["screen_id"] != screen["screen_id"]):
        return
    # 不把模型请求失败当成已经复核。只认本服务写入的决策回执，不读模型自由文本。
    for row in db.all("SELECT results FROM decisions WHERE ts>=?", (midnight,)):
        receipt = db.jloads(row["results"], {})
        if receipt.get("session_recheck") or receipt.get("observation_recheck"):
            return
    limits = [(regime, "state")]
    if _style_of("paper", cfg) == "momentum":
        limits.append((emotion, "stage"))
    for data, key in limits:
        if (not data or not data.get(key) or data.get("risk_error") or data.get("error")
                or type(data.get("position_cap")) not in (int, float) or not 0 < data["position_cap"] <= 1):
            return
    cap = min(data["position_cap"] for data, _ in limits)
    picked = {p["symbol"] for p in part["picked"]}
    watched = {w["symbol"] for w in watch}
    held = {p["symbol"] for p in snap["positions"]}
    if part.get("observation"):
        from . import observation
        if (not part.get("complete") or not observation.eligible(screen)
                or not since <= part.get("started_at", 0) < since + 86400):
            return
        obs = observation.public(part)
        if not obs or obs["status"] != "done":
            return
        ranks = {(x["symbol"], x["rank"]) for x in obs["items"] if x["view"] == "watch"}
        if not ranks:
            return
        # 正常巡检只读前十；跳过持仓等情况时初审可能顺延，单独核对同批原始排名。
        roster = screen["candidates"]
        if max(rank for _, rank in ranks) > len(roster):
            from . import screener
            full = screener.latest_candidates(len(part["screen"]["candidates"]), "paper")
            if not full or full.get("account") != "paper" or full.get("screen_id") != screen["screen_id"]:
                return
            roster = full["candidates"]
        syms = [c["symbol"] for c in roster if (c["symbol"], c["rank"]) in ranks
                and not committee.current_review(c["symbol"], "paper") and c["symbol"] not in held
                and (not cfg["risk"]["restrict_to_watchlist"] or c["symbol"] in watched)]
        if not syms:
            return
        fresh = market.get_quotes(syms)
        signals = {}
        for sym in syms:
            q = fresh.get(sym)
            if (not q or q.get("symbol") != sym or db.one(
                    "SELECT id FROM trades WHERE account='paper' AND symbol=? AND ts>=? LIMIT 1",
                    (sym, part["started_at"]))):
                continue
            try:
                price = _paper_buy_terms({"symbol": sym}, q, cfg)
                size_and_check("paper", {"action": "buy"}, dict(q, ask1=max(price, q["ask1"])),
                               snap, cfg, watched, regime_cap=cap)
            except OrderError:
                continue
            signals[sym] = {k: q.get(k) for k in ("price", "pct", "high", "low", "time", "vol_ratio")}
        if signals:
            return dict(source="observation", screen_id=screen["screen_id"], account="paper",
                        quotes=signals, authorized=False,
                        instruction='昨日只做过观察初审。用今日行情重新判断，仅限模拟盘；无把握就观望。'
                                    '有新意向须明确 accounts=["paper"]，本轮仅能发起正式审核，不能成交。')
        return
    for item in items:
        sym = item["symbol"]
        old = part["results"].get(sym) or {}
        if (item["current_review"] or sym not in picked or sym not in watched or sym in held
                or not quotes.get(sym) or type(old.get("run_id")) is not int or old["run_id"] <= 0
                or old.get("status") != "approved" or old.get("decision") != "buy"):
            continue
        run = db.one("SELECT id,ts,finished_at,account,intent,mode,trigger,status,decision FROM committee_runs "
                     "WHERE symbol=? AND COALESCE(NULLIF(account,''),'paper')=? ORDER BY id DESC LIMIT 1",
                     (sym, "paper"))
        if (not run or run["id"] != old["run_id"] or run["account"] != "paper"
                or run["mode"] != "builtin" or run["trigger"] != "每日收盘自动" or run["intent"] != "open"
                or run["status"] != "approved" or run["decision"] != "buy"
                or not since <= part["started_at"] <= run["ts"] <= run["finished_at"] < since + 86400):
            continue
        end = run["finished_at"] + hours * 3600
        if (end >= now.timestamp() or committee._has_regular_session(run["finished_at"], end)
                or db.one("SELECT id FROM trades WHERE account=? AND symbol=? AND ts>=? LIMIT 1",
                          ("paper", sym, run["finished_at"]))):
            continue
        # 只做只读预检，既不返回目标数量，也不替代实际委托的审核和风控。
        q = quotes[sym]
        try:
            price = _paper_buy_terms({"symbol": sym}, q, cfg)
            size_and_check("paper", {"action": "buy"}, dict(q, ask1=max(price, q["ask1"])),
                           snap, cfg, watched, regime_cap=cap)
        except OrderError:
            continue
        return {"symbol": sym, "account": "paper", "prior_run_id": run["id"], "authorized": False,
                "expired_at": market.datetime.fromtimestamp(end, market.CN_TZ).isoformat(),
                "instruction": "收盘批准未覆盖常规交易时段，现已失效。仅按当前行情和仓位独立判断，"
                               "说明观望或买入理由；不沿用旧价格、止损或数量。不确定就观望。"
                               "如买入必须明确 accounts=[\"paper\"] 并重新过会。"}


def build_context(with_ticks=True, with_intel=True, *, session_recheck=False):
    from . import news
    cfg = load_config()
    now = market.now()
    watch = db.all("SELECT * FROM watchlist ORDER BY added_at")
    positions = broker.get_positions()
    syms = list(dict.fromkeys([w["symbol"] for w in watch] + [p["symbol"] for p in positions]))
    idx_syms = [s for s, _ in market.INDEXES]
    quotes = market.quotes_cached(syms + idx_syms, max_age=10)
    today = market.today_str()
    since = market.day_start_ts()

    intel = {}
    if with_intel:
        try:
            intel = news.intel_many([s for s in syms if s in quotes],
                                    {s: quotes[s]["name"] for s in syms if s in quotes}, quotes)
        except Exception as e:
            log.warning("消息/资金面获取失败: %s", e)

    stocks = {}
    for s in syms:
        q = quotes.get(s)
        if not q:
            continue
        kl = indicators.merge_live(daily_kline(s), q, today)
        summ = indicators.summarize(kl)
        item = {"quote": _compact_quote(q), "daily": summ,
                "last5_days": [[b["t"], b["o"], b["c"], b["h"], b["l"]] for b in kl[-6:-1]],
                "in_watchlist": any(w["symbol"] == s for w in watch),
                "watch_note": next((w["note"] for w in watch if w["symbol"] == s), None),
                "lot": market.lot_rule(s)[0], "one_lot_cost": round(q["price"] * market.lot_rule(s)[0], 2)}
        if with_ticks:
            ts = tick_stats(s)
            if ts:
                item["intraday_ticks"] = ts
        if with_intel:
            try:
                from . import global_market
                ind = news.industry(s, q["name"])
                if ind:
                    item["industry"] = ind
                lk = global_market.link_for(ind)
                if lk:
                    item["overnight_link"] = lk
            except Exception as e:
                log.debug("外盘联动失败 %s: %s", s, e)
        if intel.get(s):
            item["intel"] = intel[s]
            chk = news.distribution_check(q, summ, intel[s])
            if chk:
                item["a_share_pattern"] = {"type": "疑似借利好出货" if chk[0] == "sell" else "疑似利空洗盘",
                                           "score": chk[1], "reasons": chk[2]}
        sig = db.all("SELECT ts,source,strategy,type,side,strength,message FROM alerts WHERE symbol=? AND ts>=?"
                     " ORDER BY ts DESC LIMIT 6", (s, since))
        if sig:
            item["signals_today"] = [dict(x, ts=market.datetime.fromtimestamp(x["ts"], market.CN_TZ).strftime("%H:%M:%S"))
                                     for x in sig]
        stocks[s] = item

    accounts = {}
    for a in ("paper", "live"):
        snap = broker.snapshot(a, quotes)
        snap["ai_controlled"] = a in cfg["ai"]["accounts"]
        snap["mode"] = "模拟盘：决策立即按盘口成交" if a == "paper" else "实盘：决策生成待确认订单，需人工确认"
        accounts[a] = snap

    def fmt_ts(x):
        return market.datetime.fromtimestamp(x, market.CN_TZ).strftime("%m-%d %H:%M")

    decisions = db.all("SELECT id,ts,agent,trigger,market_view,results FROM decisions ORDER BY id DESC LIMIT 5")
    for d in decisions:
        d["ts"] = fmt_ts(d["ts"])
        res = db.jloads(d.pop("results"), {}) or {}
        d["executed"] = [r.get("summary") for r in res.get("actions", []) if r.get("summary")]
    trades = db.all("SELECT ts,account,symbol,name,side,price,shares,pnl,source FROM trades WHERE ts>=? ORDER BY ts",
                    (since,))
    for t in trades:
        t["ts"] = fmt_ts(t["ts"])
    pending = db.all("SELECT id,created_at,symbol,name,side,shares,ref_price,status,reason FROM orders "
                     "WHERE status IN ('pending_confirm','confirmed','submitted') ORDER BY id DESC LIMIT 10")
    for o in pending:
        o["created_at"] = fmt_ts(o["created_at"])
    alerts = db.all("SELECT ts,source,strategy,symbol,name,type,side,strength,message FROM alerts WHERE ts>=? "
                    "ORDER BY ts DESC LIMIT 30", (time.time() - 3 * 3600,))
    for a in alerts:
        a["ts"] = fmt_ts(a["ts"])
    rl = db.all("SELECT id,symbol,type,params,action,enabled,note,created_by FROM rules ORDER BY id")
    for r in rl:
        r["params"] = db.jloads(r["params"], {})

    flash = []
    regime, cands, glob = None, None, None
    if with_intel:
        try:
            from . import global_market
            ov = global_market.overnight()
            if ov:
                glob = {"summary": ov["summary"], "as_of": ov["fetched"],
                        "quotes": {v["name"]: v["pct"] for v in ov["quotes"].values()},
                        "note": "美股收盘在北京时间4~5点，主要影响A股当天开盘；午后影响减弱"}
        except Exception as e:
            log.warning("外盘获取失败: %s", e)
        try:
            flash = [("%s %s" % (x["time"], x["text"])) for x in news.flash_news(15)]
        except Exception as e:
            log.warning("快讯获取失败: %s", e)
        try:
            from . import screener
            regime = screener.market_regime()
        except Exception as e:
            regime = {"error": str(e)[:100]}
    paper_screen = None
    cands = {}
    try:
        from . import screener
        for ac in cfg["ai"]["accounts"]:      # 每个账户自己的候选池
            lc = screener.latest_candidates(10, ac)
            if lc:
                from . import committee
                items = [{k: c.get(k) for k in ("rank", "symbol", "name", "industry", "score", "price", "reasons")}
                         for c in lc["candidates"]]
                if ac == "paper":
                    paper_screen = lc
                cands[ac] = {"screen_time": lc["ts"], "items": items}
                reviews = committee.candidate_reviews(ac, [c["symbol"] for c in items], cfg["committee"]["valid_hours"])
                for item in items:
                    item["current_review"] = reviews.get(item["symbol"])
        cands = cands or None
    except Exception:
        pass
    from . import plans as plans_mod
    active_plans = []
    for p in plans_mod.get_active():
        price = (quotes.get(p["symbol"]) or {}).get("price")
        active_plans.append(plans_mod.brief(p, price))
    planned = {(p["account"], p["symbol"]) for p in active_plans}
    no_plan = [{"account": p["account"], "symbol": p["symbol"], "name": p["name"]} for p in positions
               if (p["account"], p["symbol"]) not in planned]
    runs = db.all("SELECT id,ts,account,symbol,name,status,decision,confidence,mode FROM committee_runs "
                  "ORDER BY id DESC LIMIT 8")
    for r in runs:
        r["ts"] = market.datetime.fromtimestamp(r["ts"], market.CN_TZ).strftime("%m-%d %H:%M")

    emotion = _emotion_brief(cfg)
    extra = {}
    if session_recheck and with_intel and paper_screen:
        try:
            hint = _paper_session_recheck(cfg, paper_screen, cands["paper"]["items"], watch, quotes,
                                          accounts["paper"], regime, emotion)
            if hint and hint.get("source") == "observation":
                extra["observation_recheck"] = hint
            elif hint:
                stock = stocks[hint["symbol"]]
                if (stock.get("watch_note") or "").startswith("模拟盘委员会#%d通过：" % hint["prior_run_id"]):
                    stock["watch_note"] = "历史收盘批准已过期，不可用作买入依据"
                extra["session_recheck"] = hint
        except Exception as exc:
            log.warning("跳过模拟盘收盘过期提示: %s", type(exc).__name__)
    if session_recheck and with_intel and not extra:
        try:
            from . import committee
            hint = committee.paper_balance_candidate(cfg, quotes)
            if hint and hint["symbol"] in stocks:
                _paper_buy_terms(hint, quotes[hint["symbol"]], cfg)
                extra["balance_recheck"] = hint
        except OrderError:
            pass  # 无有效卖盘时不提示。
        except Exception as exc:
            log.warning("跳过模拟盘额度复审提示: %s", type(exc).__name__)
    return {
        **extra,
        "now": now.strftime("%Y-%m-%d %H:%M:%S %a"),
        "market_regime": regime,
        "trading_style": {ac: _style_of(ac, cfg) for ac in ("paper", "live")},
        "emotion": emotion,
        "global_overnight": glob,
        "position_plans": active_plans,
        "entry_watch": _entry_watch(),
        "positions_without_plan": no_plan,
        "candidates": cands,
        "committee_recent": runs,
        "committee_required_for_buy": cfg["committee"]["required_for_buy"],
        "trading_boards": [market.BOARD_NAMES[b] for b in cfg["universe"]["boards"]],
        "flash_news": flash,
        "session": market.session_label(now),
        "market_open": market.is_market_open(now),
        "indexes": {s: {"name": n, "price": quotes[s]["price"], "pct": quotes[s]["pct"],
                        "amount_yi": round(quotes[s]["amount"] / 1e8)}
                    for s, n in market.INDEXES if s in quotes},
        "accounts": accounts,
        "stocks": stocks,
        "alerts_last_3h": alerts,
        "trades_today": trades,
        "open_orders": pending,
        "recent_decisions": decisions,
        "rules": rl,
        "journal_recent": journal_recent(),
        "risk_limits": model_risk_limits(cfg["risk"]),
        "fees": cfg["fees"],
        "ai_accounts": cfg["ai"]["accounts"],
    }


# ---------------- 交易日志（AI 跨会话记忆）----------------
JOURNAL_DIR = os.path.join(DATA_DIR, "journal")


def journal_append(text, author="ai"):
    os.makedirs(JOURNAL_DIR, exist_ok=True)
    now = market.now()
    path = os.path.join(JOURNAL_DIR, now.strftime("%Y-%m-%d") + ".md")
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n### %s · %s\n%s\n" % (now.strftime("%H:%M"), author, text.strip()))
    return path


def journal_recent(max_chars=3000, days=3):
    """最近几天的日志（新→旧），截断到 max_chars。"""
    if not os.path.isdir(JOURNAL_DIR):
        return ""
    files = sorted(f for f in os.listdir(JOURNAL_DIR) if f.endswith(".md"))[-days:]
    out = ""
    for fn in reversed(files):
        with open(os.path.join(JOURNAL_DIR, fn), encoding="utf-8") as f:
            out += "## %s\n%s\n" % (fn[:-3], f.read()[-max_chars:])
        if len(out) >= max_chars:
            break
    return out[:max_chars]


# ---------------- inbox：上次决策之后的新情况 ----------------
def inbox():
    last = db.one("SELECT id,ts,agent,trigger FROM decisions ORDER BY id DESC LIMIT 1")
    since = last["ts"] if last else market.day_start_ts()
    alerts = db.all("SELECT ts,source,strategy,symbol,name,type,side,strength,message,price,action_result "
                    "FROM alerts WHERE ts>? ORDER BY ts", (since,))
    for a in alerts:
        a["ts"] = market.datetime.fromtimestamp(a["ts"], market.CN_TZ).strftime("%H:%M:%S")
    orders = db.all("SELECT id,symbol,name,side,shares,status,message,updated_at FROM orders WHERE updated_at>?",
                    (since,))
    trades = db.all("SELECT account,symbol,name,side,price,shares,pnl,source FROM trades WHERE ts>?", (since,))
    return {
        "now": market.now().strftime("%Y-%m-%d %H:%M:%S"), "session": market.session_label(),
        "last_decision": dict(last, ts=market.datetime.fromtimestamp(last["ts"], market.CN_TZ)
                              .strftime("%m-%d %H:%M")) if last else None,
        "new_alerts": alerts, "order_updates": orders, "new_trades": trades,
        "wake_reason": os.environ.get("AI_TRIGGER"), "wake_symbols": os.environ.get("AI_SYMBOLS"),
    }


# ---------------- 日报 ----------------
def daily_report(day=None):
    day = day or market.today_str()
    t0 = market.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=market.CN_TZ).timestamp()
    t1 = t0 + 86400
    trades = db.all("SELECT * FROM trades WHERE ts>=? AND ts<? ORDER BY ts", (t0, t1))
    decs = db.all("SELECT id,ts,agent,trigger,market_view,results FROM decisions WHERE ts>=? AND ts<? ORDER BY ts",
                  (t0, t1))
    alerts = db.all("SELECT source,strategy,type,side,COUNT(*) n FROM alerts WHERE ts>=? AND ts<? "
                    "GROUP BY source,strategy,type,side ORDER BY n DESC", (t0, t1))
    accts = {}
    for a in ("paper", "live"):
        e = db.all("SELECT equity FROM equity WHERE account=? AND ts<? ORDER BY ts DESC LIMIT 1", (a, t1))
        p = db.all("SELECT equity FROM equity WHERE account=? AND ts<? ORDER BY ts DESC LIMIT 1", (a, t0))
        tr = [t for t in trades if t["account"] == a]
        accts[a] = {"equity_close": e[0]["equity"] if e else None, "equity_prev": p[0]["equity"] if p else None,
                    "trades": len(tr), "fees": round(sum(t["fee"] for t in tr), 2),
                    "realized_pnl": round(sum(t["pnl"] or 0 for t in tr), 2)}
        if accts[a]["equity_close"] and accts[a]["equity_prev"]:
            accts[a]["day_pct"] = round((accts[a]["equity_close"] / accts[a]["equity_prev"] - 1) * 100, 2)
    rejected = 0
    for d in decs:
        res = db.jloads(d.pop("results"), {}) or {}
        d["ts"] = market.datetime.fromtimestamp(d["ts"], market.CN_TZ).strftime("%H:%M")
        d["actions"] = [a.get("summary") or ("拒绝:" + str(a.get("error"))) for a in res.get("actions", [])]
        rejected += sum(1 for a in res.get("actions", []) if a.get("status") == "rejected")
    for t in trades:
        t["ts"] = market.datetime.fromtimestamp(t["ts"], market.CN_TZ).strftime("%H:%M:%S")
    return {"date": day, "accounts": accts, "decisions": len(decs), "rejected_actions": rejected,
            "decision_log": decs, "trades": trades, "signal_counts": alerts,
            "current": {a: broker.snapshot(a) for a in ("paper", "live")}}


# ---------------- 风控 ----------------
def _entry_watch():
    """委员会说「等回踩再买」、程序正在盯的票（到价会自动重开委员会复审）。"""
    try:
        from . import watch
        return [watch.brief(w) for w in watch.active()]
    except Exception:
        return []


def _style_of(acct, cfg):
    from .config import style
    return style(acct, cfg)


def _emotion_brief(cfg):
    """有账户用情绪短线时，给 AI 看情绪周期和热门题材。"""
    if not any(_style_of(a, cfg) == "momentum" for a in ("paper", "live")):
        return None
    try:
        from . import emotion
        e = emotion.sentiment()
        if e.get("error"):
            return e
        if e.get("risk_error"):
            return {"stage": e.get("stage"), "position_cap": 0, "error": e["risk_error"]}
        return {"stage": e["stage"], "position_cap": e["position_cap"], "tip": e["tip"], "reasons": e["reasons"],
                "hot_themes": [{"name": t["name"], "zt": t["zt"], "max_lb": t["max_lb"],
                                "leaders": [x["name"] for x in t["leaders"]]} for t in e["themes"][:6]]}
    except Exception as ex:
        return {"error": str(ex)[:100]}


def size_and_check(acct, act, q, snap, cfg, watch_syms, regime_cap=None, cap_pct=None, stop=None):
    """计算股数并做风控，返回股数；不通过抛 OrderError。
    regime_cap：大盘状态对应的总仓位上限；cap_pct：委员会给的该票仓位上限；stop：止损价（风险定仓用）。
    定仓说明写回 act["_sizing"]。"""
    risk = cfg["risk"]
    side, sym = act["action"], q["symbol"]
    if snap["today_trades"] >= risk["max_daily_trades"]:
        raise OrderError("今日成交已达上限 %d 笔" % risk["max_daily_trades"])
    pos = next((p for p in snap["positions"] if p["symbol"] == sym), None)
    price = q["ask1"] or q["price"] if side == "buy" else q["bid1"] or q["price"]
    if side == "sell":
        if not pos:
            raise OrderError("没有持仓")
        avail = pos["sellable"] if acct == "paper" else pos["shares"]
        if avail <= 0:
            raise OrderError("T+1：今日买入的不能卖")
        if act.get("shares"):
            n = int(act["shares"])
        elif act.get("position_pct"):
            n = int(avail * float(act["position_pct"]))
        else:
            n = avail
        n = min(n, avail)
        mn, step = market.lot_rule(sym)
        if n < avail:  # 部分卖出需整手；清仓可零股
            n = n // 100 * 100 if step == 100 else n
        if n <= 0:
            raise OrderError("卖出数量不足一手")
        return n
    # ---- buy ---- 开/加仓必须有有效总上限；卖出不依赖行情择时。
    if type(regime_cap) not in (float, int) or not 0 <= regime_cap <= 1:
        raise OrderError("风控：大盘/情绪仓位上限不可用，暂停开仓和加仓")
    if cap_pct is not None and (type(cap_pct) not in (float, int) or not 0 <= cap_pct <= 1):
        raise OrderError("风控：委员会仓位上限无效，暂停开仓和加仓")
    if cap_pct == 0:
        raise OrderError("风控：委员会仓位上限为0%，禁止买入")
    if risk["block_st"] and "ST" in q["name"].upper():
        raise OrderError("风控：禁止买入 ST")
    b = market.board(sym)
    if b not in cfg["universe"]["boards"]:
        raise OrderError("无交易权限：%s（已开通：%s）" % (market.BOARD_NAMES[b],
                                                  "/".join(market.BOARD_NAMES[x] for x in cfg["universe"]["boards"])))
    if risk["restrict_to_watchlist"] and sym not in watch_syms:
        raise OrderError("风控：只允许买入自选股")
    from .config import style as _style
    mom = _style(acct, cfg) == "momentum"
    chase = min(cfg["momentum"]["max_chase_pct"], risk["max_chase_pct"]) if mom else risk["max_chase_pct"]
    if q["pct"] >= chase:
        raise OrderError("风控：当日已涨 %.2f%%，超过追高上限 %.1f%%" % (q["pct"], chase))
    if snap["day_pnl_pct"] is not None and snap["day_pnl_pct"] / 100 <= risk["daily_loss_limit_pct"]:
        raise OrderError("风控熔断：当日亏损 %.2f%%，禁止新买入" % snap["day_pnl_pct"])
    held = [p["symbol"] for p in snap["positions"]]
    if sym not in held and len(held) >= risk["max_positions"]:
        raise OrderError("风控：持仓只数已达上限 %d" % risk["max_positions"])
    equity = snap["equity"]
    sz = cfg["sizing"]
    notes = []
    # 1) 调用方请求的数量（作为上限）
    if act.get("shares"):
        n_req = int(act["shares"])
    elif act.get("amount"):
        n_req = int(float(act["amount"]) / price)
    elif act.get("position_pct"):
        n_req = int(equity * float(act["position_pct"]) / price)
    else:
        n_req = None
    # 2) 加仓：只允许反马丁（赚钱才加、越加越少），禁止亏损补仓
    if pos:
        if pos["pnl_pct"] < 0:
            raise OrderError("禁止亏损补仓（马丁格尔）：当前浮亏 %.2f%%" % pos["pnl_pct"])
        if not sz["pyramid_enabled"]:
            raise OrderError("未开启金字塔加仓（设置 sizing.pyramid_enabled）")
        if pos["pnl_pct"] < sz["pyramid_min_profit_pct"]:
            raise OrderError("反马丁：浮盈 %.2f%% 未达 %s%%，暂不加仓" % (pos["pnl_pct"], sz["pyramid_min_profit_pct"]))
        buys = db.all("SELECT shares FROM trades WHERE account=? AND symbol=? AND side='buy' AND ts>=? ORDER BY ts",
                      (acct, sym, (pos.get("opened_at") or 0) - 1))
        adds = max(0, len(buys) - 1)
        if adds >= sz["pyramid_max_adds"]:
            raise OrderError("金字塔已加仓 %d 次，达到上限" % adds)
        last = buys[-1]["shares"] if buys else pos["shares"]
        n_pyr = int(last * sz["pyramid_add_ratio"])
        n_req = min(n_req, n_pyr) if n_req else n_pyr
        notes.append("金字塔第%d次加仓：上次%d股×%.0f%%=%d股" % (adds + 1, last, sz["pyramid_add_ratio"] * 100, n_pyr))
        if sz["pyramid_raise_stop"]:
            stop = max(float(stop or 0), pos["avg_cost"])   # 加仓后止损提到保本，加仓部分的风险按保本价算
    # 3) 定仓方式
    if sz["mode"] == "risk":
        dflt = cfg["momentum"]["stop_pct"] if mom else cfg["plans"]["default_stop_pct"]
        stop = float(stop) if stop else round(price * (1 + dflt / 100), 3)
        per = price - stop
        if per <= 0:
            raise OrderError("止损价 %.3f 不低于买入价 %.3f，无法按风险定仓" % (stop, price))
        budget = equity * sz["risk_per_trade_pct"] / 100
        n_risk = int(budget / per)
        n = min(n_req, n_risk) if n_req is not None else n_risk
        notes.append("单笔风险 %.0f元(%.1f%%)÷每股风险 %.3f(止损%.3f)=%d股" % (budget, sz["risk_per_trade_pct"], per,
                                                                       stop, n_risk))
    else:
        n = n_req if n_req is not None else int(equity * 0.2 / price)
    act["_sizing"] = "；".join(notes)
    cur_val = pos["market_value"] if pos else 0
    max_val = equity * min(risk["max_position_pct"], 1 if cap_pct is None else cap_pct) - cur_val
    room = equity * regime_cap - snap["market_value"]
    if room < max_val:
        max_val = room
        if room <= 0:
            raise OrderError("大盘/情绪总仓位上限 %.0f%%，已用 %.0f%%" % (regime_cap * 100,
                                                                 snap["market_value"] / equity * 100))
    if risk["max_order_value"]:
        max_val = min(max_val, risk["max_order_value"])
    cash = snap["cash"]
    max_val = min(max_val, cash - broker.calc_fees(sym, "buy", cash) - 1) if acct == "paper" else max_val
    n = min(n, int(max_val / price)) if max_val > 0 else 0
    n = broker.round_buy_shares(sym, n)
    if n <= 0:
        lot = market.lot_rule(sym)[0]
        raise OrderError("不足一手（一手约 %.0f 元，单票上限 %.0f%%，可用 %.0f）%s"
                         % (price * lot, risk["max_position_pct"] * 100, cash,
                            ("；" + act["_sizing"] + "。可把止损设近一些，或调高单笔风险") if act.get("_sizing") else ""))
    return n


# ---------------- 执行决策 ----------------
def _paper_buy_terms(act, quote, cfg):
    """仅缩紧模拟买入：审核前和回调后均以有效盘口核对原请求。"""
    from . import plans
    symbol = market.normalize(act["symbol"])
    if (not plans.paper_quote_current(quote, symbol, market.today_str())
            or not math.isfinite(quote["ask1"]) or quote["ask1"] <= 0):
        raise OrderError("模拟买入：当前盘口过期、不匹配或无卖盘，等待新决策")
    kind = act.get("price_type", "market")
    limit = act.get("limit_price")
    if kind not in ("market", "limit") or (kind == "limit" and limit is None):
        raise OrderError("模拟买入：委托类型无效或缺少限价")
    for key in ("shares", "amount", "position_pct", "limit_price"):
        if act.get(key) is not None and float(act[key]) <= 0:
            raise OrderError("模拟买入：%s 上限必须大于零" % key)
    price = broker.paper_buy_price(quote, cfg["paper"]["slippage_pct"])
    if not math.isfinite(price) or price <= 0:
        raise OrderError("模拟买入：预计成交价无效")
    if limit is not None and price > float(limit):
        raise OrderError("模拟买入：含滑点价格 %.3f 超出原限价 %.3f" % (price, float(limit)))
    return price


def _paper_buy_size(act, n, quote, price, equity):
    """不能用股数/金额覆盖委员会或请求中的仓位上限；实际成交额不含手续费。"""
    if act.get("shares") is not None:
        n = min(n, int(act["shares"]))
    if act.get("amount") is not None:
        n = min(n, int(float(act["amount"]) / price))
    if act.get("position_pct") is not None:
        n = min(n, int(equity * float(act["position_pct"]) / price))
    n = broker.round_buy_shares(quote["symbol"], n)
    if n <= 0:
        raise OrderError("模拟买入：原请求上限按含滑点价格不足一手")
    return n


def _check_paper_sell_quote(act, quote):
    """只允许使用同一只股票当日有效的买盘。"""
    from . import plans
    symbol = market.normalize(act["symbol"])
    if (not plans.paper_quote_current(quote, symbol, market.today_str())
            or quote["bid1"] <= 0 or not market.is_market_open()):
        raise OrderError("模拟卖出：休市、行情过期、标的不符或无买盘，等待新决策")


def _paper_sell_terms(act, quote, snap):
    """只修改当前账户的动作副本。明确给出的部分减仓不能退化为清仓。"""
    _check_paper_sell_quote(act, quote)
    kind, limit = act.get("price_type", "market"), act.get("limit_price")
    if kind not in ("limit", "market") or (kind == "limit" and limit is None):
        raise OrderError("模拟卖出：委托类型无效或缺少限价")
    if limit is not None:
        if float(limit) <= 0:
            raise OrderError("模拟卖出：限价必须大于零")
        act.update(price_type="limit", limit_price=float(limit))
    qty, pct = act.get("shares"), act.get("position_pct")
    if qty is None and pct is None:
        raise OrderError("模拟卖出：请明确股数或持仓比例，全卖用 position_pct=1")
    if act.get("amount") is not None or (qty is not None and int(qty) <= 0):
        raise OrderError("模拟卖出：不按金额卖出，股数须大于零")
    if pct is not None:
        if not 0 < float(pct) <= 1:
            raise OrderError("模拟卖出：持仓比例须大于零且不超过 1")
        if qty is not None:
            avail = next((p["sellable"] for p in snap["positions"] if p["symbol"] == quote["symbol"]), 0)
            act["shares"] = min(int(qty), int(avail * float(pct)))
            if act["shares"] <= 0:
                raise OrderError("模拟卖出：按可卖持仓比例计算不足一股")


def apply_decision(dec, agent="external", trigger="timer", *, expected_review_id=None, session_recheck=None,
                   balance_recheck=None, observation_recheck=None):
    if isinstance(dec, str):
        from .llm import parse_json
        dec = parse_json(dec)
    validate_decision(dec)  # 先预检整批，再写决策、规则或触发委员会。
    cfg = load_config()
    agent = dec.get("agent") or agent
    trigger = dec.get("trigger") or trigger
    did = db.run("INSERT INTO decisions(ts,agent,trigger,market_view,payload,results) VALUES(?,?,?,?,?,?)",
                 (time.time(), agent, trigger, dec.get("market_view", ""), json.dumps(dec, ensure_ascii=False), "{}"))
    results = {"decision_id": did, "watchlist": [], "rules": [], "actions": []}

    if session_recheck:
        results["session_recheck"] = {k: session_recheck[k] for k in ("symbol", "prior_run_id", "account")}

    if balance_recheck:
        # 服务端提示与实际送审回执分开；模型原文不能自行标记为额度恢复。
        results["balance_recheck"] = {k: balance_recheck[k] for k in ("symbol", "prior_run_id", "account")}

    observed = set()
    if observation_recheck:
        observed = set(observation_recheck["quotes"])
        results["observation_recheck"] = dict(screen_id=observation_recheck["screen_id"], symbols=sorted(observed))

    for w in dec.get("watchlist_add") or []:
        try:
            s = market.normalize(w["symbol"] if isinstance(w, dict) else w)
            q = market.get_quote(s)
            db.run("INSERT OR REPLACE INTO watchlist VALUES(?,?,?,?,?)",
                   (s, q["name"], (w.get("note") if isinstance(w, dict) else "") or "", agent, time.time()))
            results["watchlist"].append("加入自选 %s %s" % (s, q["name"]))
        except Exception as e:
            results["watchlist"].append("加入自选失败 %s: %s" % (w, e))
    for s in dec.get("watchlist_remove") or []:
        try:
            db.run("DELETE FROM watchlist WHERE symbol=?", (market.normalize(s),))
            results["watchlist"].append("移出自选 %s" % s)
        except Exception as e:
            results["watchlist"].append("移出失败 %s: %s" % (s, e))
    for r in dec.get("rules_add") or []:
        try:
            rid = rules.add_rule(r["symbol"], r["type"], r.get("params"), r.get("action", "notify"),
                                 r.get("cooldown_min", 30), r.get("note", ""), created_by=agent)
            results["rules"].append("新增规则 #%d %s %s %s" % (rid, r["symbol"], r["type"], r.get("params")))
        except Exception as e:
            results["rules"].append("新增规则失败: %s" % e)
    for rid in dec.get("rules_remove") or []:
        db.run("DELETE FROM rules WHERE id=?", (int(rid),))
        results["rules"].append("删除规则 #%s" % rid)

    for p in dec.get("plans") or []:
        try:
            from . import plans as plans_mod
            pid = plans_mod.update(p.get("account", "paper"), p["symbol"], p, author=agent)
            results.setdefault("plans", []).append("更新持仓计划 #%d %s" % (pid, p["symbol"]))
        except Exception as e:
            results.setdefault("plans", []).append("更新计划失败 %s: %s" % (p.get("symbol"), e))

    watch_syms = {w["symbol"] for w in db.all("SELECT symbol FROM watchlist")}
    caps = {}

    def regime_cap_for(acct):
        """总仓位上限：波段看大盘状态；情绪短线再和情绪周期取小。"""
        if acct not in caps:
            try:
                from . import screener
                caps[acct] = screener.position_cap(acct)["cap"]
            except Exception as e:
                log.warning("大盘/情绪状态获取失败，暂停开仓和加仓: %s", type(e).__name__)
                caps[acct] = None
        return caps[acct]
    for act in dec.get("actions") or []:
        side = (act.get("action") or "hold").lower()
        if side not in ("buy", "sell"):
            continue
        conf = float(act.get("confidence", 1))
        for acct in act.get("accounts") or cfg["ai"]["accounts"]:
            r = {"account": acct, "symbol": act.get("symbol"), "action": side, "reason": act.get("reason", "")}
            # 来源只取实际拒绝分支，不信任模型字段、理由或异常文案。
            denial_source = None
            try:
                if acct not in cfg["ai"]["accounts"]:
                    denial_source = "authorization"
                    raise OrderError("账户 %s 未授权给 AI（设置 ai.accounts）" % acct)
                reminder = session_recheck or balance_recheck
                rechecking = (reminder and side == "buy"
                              and market.normalize(act["symbol"]) == reminder["symbol"])
                researching = bool(observed and side == "buy" and market.normalize(act["symbol"]) in observed)
                if rechecking or researching:
                    if (act.get("accounts") != ["paper"] or not cfg["committee"]["required_for_buy"]
                            or not cfg["committee"]["auto_run_builtin"]):
                        denial_source = "authorization"
                        raise OrderError("复核仅限明确指定模拟盘并启用重新审议的买入")
                if conf < cfg["risk"]["min_confidence"]:
                    denial_source = "confidence"
                    raise OrderError("置信度 %.2f 低于阈值 %.2f" % (conf, cfg["risk"]["min_confidence"]))
                q = market.get_quote(act["symbol"])
                paper_buy = acct == "paper" and side == "buy"
                if paper_buy and expected_review_id is None:
                    denial_source = "execution"
                    paper_price = _paper_buy_terms(act, q, cfg)
                    denial_source = None
                r["symbol"], r["name"] = q["symbol"], q["name"]
                snap = broker.snapshot(acct)
                cap_pct = None
                if side == "buy" and (cfg["committee"]["required_for_buy"] or expected_review_id is not None):
                    from . import committee, llm
                    run = committee.current_review(act["symbol"] if paper_buy else q["symbol"], acct)
                    if researching or (rechecking and balance_recheck):
                        denial_source = "review"
                        if (not paper_buy or expected_review_id is not None
                                or any(p["symbol"] == q["symbol"] for p in snap["positions"])):
                            raise OrderError("复核条件已变化，本轮不买")
                        if researching:
                            if (run or not market.is_market_open() or not llm.enabled()
                                    or any(a.get("symbol") == q["symbol"] and a.get("committee_run")
                                           for a in results["actions"])):
                                raise OrderError("观察标的已有会议或已不满足正式送审条件，本轮不买")
                        elif not run or run["status"] != "error" or run["id"] != balance_recheck["prior_run_id"]:
                            raise OrderError("额度复审条件已变化，本轮不买")
                        # 只为仍能通过当前盘口、资金和风险预检的明确新意向申请复审。
                        denial_source = "risk"
                        size_quote = dict(q, ask1=max(q["ask1"], paper_price))
                        n = size_and_check(acct, dict(act, action="buy"), size_quote, snap, cfg, watch_syms,
                                           regime_cap=regime_cap_for(acct), stop=act.get("stop_loss"))
                        _paper_buy_size(act, n, q, paper_price, snap["equity"])
                        denial_source = "execution"
                        _paper_buy_terms(act, q, cfg)
                        denial_source = "review"
                        if researching:
                            started = committee.run_async(q["symbol"], "paper", "open", trigger="观察池正式复核")
                            if not started["started"]:
                                raise OrderError("已有新会议，未重复送审，本轮不买")
                            r.update(status="committee_running", committee_run=started["run_id"], summary=None,
                                     error="观察池已送正式审核 #%d，仅审核，须等待新决策" % started["run_id"])
                        else:
                            started = committee.retry_paper_balance(balance_recheck, q)
                            if not started or not started["started"]:
                                raise OrderError("额度复审条件已变化或已有新会议，本轮不买")
                            r.update(status="committee_running", committee_run=started["run_id"],
                                     recovery_of=run["id"], summary=None,
                                     error="额度故障后已重新送审 #%d，仅审核不补单，须等待新决策" % started["run_id"])
                        results["actions"].append(r)
                        continue
                    if rechecking and run and run["id"] <= session_recheck["prior_run_id"]:
                        denial_source = "review"
                        raise OrderError("过期复核不得复用旧批准")
                    if expected_review_id is not None and (not run or run["id"] != expected_review_id):
                        denial_source = "review"
                        raise OrderError("投研委员会#%d不再是当前授权，忽略旧会议回调" % expected_review_id)
                    if run and (run["status"] != "approved" or not run["finished_at"]):
                        r["committee_run"] = run["id"]
                        reason = ("等回踩" if run.get("decision") == "wait" else
                                  {"rejected": "未通过", "error": "审核出错，等待重试",
                                   "running": "审核中", "external": "等待外部审核"}.get(run["status"], "未形成有效批准"))
                        denial_source = "review"
                        raise OrderError("最新投研委员会#%d：%s；本次不买" % (run["id"], reason))
                    if not run:
                        if cfg["committee"]["auto_run_builtin"] and llm.enabled():
                            request = {"accounts": [acct], "position_pct": act.get("position_pct")}
                            if paper_buy:
                                # 只透传原始上限；账户、方向、批准号和价格仍由本次流程确定。
                                for key in ("shares", "amount", "price_type", "limit_price"):
                                    if act.get(key) is not None:
                                        request[key] = act[key]
                            started = committee.run_async(q["symbol"], acct, "add" if any(
                                p["symbol"] == q["symbol"] for p in snap["positions"]) else "open",
                                trigger="门禁:" + agent, then_execute=request)
                            r.update(status="committee_running", summary=None, committee_run=started["run_id"],
                                     error="未过投研委员会，已%s内置委员会#%d审核，通过后自动执行"
                                           % ("启动" if started["started"] else "在进行", started["run_id"]))
                            results["actions"].append(r)
                            continue
                        denial_source = "review"
                        raise OrderError("新建仓/加仓需先通过投研委员会：python3 agent_cli.py committee start %s"
                                         % q["symbol"])
                    if paper_buy and expected_review_id is not None:
                        r["committee_run"] = run["id"]
                        denial_source = "execution"
                        paper_price = _paper_buy_terms(act, q, cfg)
                        denial_source = None
                    cap_pct = (run["final"] or {}).get("position_pct")
                    ent = (run["final"] or {}).get("entry_max")
                    px = q["ask1"] or q["price"]
                    if paper_buy:
                        px = max(px, paper_price)
                    if ent and px > float(ent) * 1.01:
                        denial_source = "entry"
                        raise OrderError("现价 %.3f 高于委员会#%d 入场上限 %.3f，不追" % (px, run["id"], float(ent)))
                    r["committee_run"] = run["id"]
                stop = None
                if side == "buy":
                    # 止损价优先级：本次动作指定 > 委员会结论 > 已有持仓计划 > 默认止损%
                    stop = act.get("stop_loss")
                    if not stop and r.get("committee_run"):
                        stop = (run["final"] or {}).get("stop_loss")
                    if not stop:
                        from . import plans as plans_mod
                        ap = plans_mod.get_active(acct, q["symbol"])
                        stop = ap[0]["stop_loss"] if ap else None
                ab = dict(act, action=side)
                if acct == "paper" and side == "sell":
                    _paper_sell_terms(ab, q, snap)
                denial_source = "risk"
                size_quote = dict(q, ask1=max(q["ask1"], paper_price)) if paper_buy else q
                n = size_and_check(acct, ab, size_quote, snap, cfg, watch_syms,
                                   regime_cap=regime_cap_for(acct) if side == "buy" else None, cap_pct=cap_pct, stop=stop)
                denial_source = None
                if ab.get("_sizing"):
                    r["sizing"] = ab["_sizing"]
                if acct == "paper":
                    price_type, limit_price = ab.get("price_type", "market"), ab.get("limit_price")
                    if paper_buy:
                        denial_source = "risk"
                        n = _paper_buy_size(act, n, q, paper_price, snap["equity"])
                        # 快照、择时和定仓可能耗时，再核对同一授权及报价，不沿用旧批准或换价执行。
                        if r.get("committee_run"):
                            denial_source = "review"
                            current = committee.current_review(q["symbol"], acct)
                            if (not current or current["id"] != r["committee_run"]
                                    or current["status"] != "approved" or not current["finished_at"]):
                                raise OrderError("模拟买入：撮合前审核已过期或被替代")
                        denial_source = "execution"
                        if _paper_buy_terms(act, q, cfg) != paper_price:
                            raise OrderError("模拟买入：定仓期间盘口已变化，等待新决策")
                        price_type, limit_price = "limit", paper_price
                    else:
                        # 定仓阶段也可能跨越收盘或报价有效期。
                        _check_paper_sell_quote(ab, q)
                    denial_source = "execution"
                    t = broker.paper_execute(q["symbol"], side, n, quote=q, price_type=price_type,
                                             limit_price=limit_price, source="ai", decision_id=did,
                                             note=act.get("reason", "")[:200])
                    denial_source = None
                    r.update(status="filled", trade=t,
                             summary="模拟盘%s %s %d股 @%.3f%s" % ("买入" if side == "buy" else "卖出", q["name"],
                                                             t["shares"], t["price"],
                                                             "，盈亏%.2f" % t["pnl"] if t["pnl"] is not None else ""))
                    if side == "buy" and act.get("stop_loss") and not r.get("committee_run"):
                        from . import plans as plans_mod
                        try:
                            plans_mod.update(acct, q["symbol"], {"stop_loss": float(act["stop_loss"])}, author=agent)
                        except ValueError as e:      # 计划默认止损更紧（如情绪短线 -4%）：保留更紧的，不影响已成交
                            r["plan_note"] = str(e)
                else:
                    ref = q["ask1"] if side == "buy" else q["bid1"]
                    denial_source = "execution"
                    o = broker.create_live_order(q["symbol"], q["name"], side, n, ref or q["price"],
                                                 reason=act.get("reason", ""), confidence=conf, source="ai",
                                                 decision_id=did, limit_price=act.get("limit_price"))
                    denial_source = None
                    r.update(status="pending_confirm", order_id=o["id"],
                             summary="实盘待确认#%d %s %s %d股 参考价%.3f" % (o["id"], "买入" if side == "buy" else "卖出",
                                                                    q["name"], n, o["ref_price"]))
            except Exception as e:
                r.update(status="rejected", error=str(e), summary=None)
                if side == "buy":
                    r["denial_source"] = denial_source if denial_source and isinstance(e, OrderError) else "unknown"
            results["actions"].append(r)

    # 推送
    done = [a for a in results["actions"] if a["status"] in ("filled", "pending_confirm")]
    rejected = [a for a in results["actions"] if a["status"] == "rejected"]
    if (done and cfg["notify"]["ai_summary"]) or dec.get("notify"):
        url = cfg["server"]["public_url"].rstrip("/")
        tok = cfg["server"]["token"]
        lines = ["**%s**" % dec.get("market_view", "")[:300], ""]
        for a in done:
            lines.append("- %s  \n  理由：%s" % (a["summary"], a["reason"][:150]))
        for a in rejected:
            lines.append("- ❌ %s %s 被拒：%s" % (a["action"], a.get("name") or a["symbol"], a["error"]))
        if any(a["status"] == "pending_confirm" for a in done):
            lines.append("\n👉 [去确认实盘订单](%s/?%s#orders)" % (url, "token=" + tok if tok else ""))
        if dec.get("notify"):
            lines.append("\n" + str(dec["notify"]))
        title = "AI决策(%s)：%s" % (trigger[:20], "，".join(a["summary"] for a in done)[:60] or "提醒")
        accts = {a.get("account") for a in done}
        notify.send(title, "\n".join(lines), kind="trade" if done else "ai_note",
                    account="live" if "live" in accts else ("paper" if done else None))

    if dec.get("journal"):
        try:
            results["journal"] = journal_append(str(dec["journal"]), agent)
        except OSError as e:
            results["journal"] = "写日志失败: %s" % e
    db.run("UPDATE decisions SET results=? WHERE id=?", (json.dumps(results, ensure_ascii=False), did))
    return results
