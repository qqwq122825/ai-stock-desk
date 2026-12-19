"""11-Agent 投研委员会（建仓/加仓前的门禁）。

流程：
  ① 5 位分析师并行：technical 技术 / capital 资金 / news 消息 / fundamental 基本面 / sentiment 情绪题材
  ② 多空辩论：bull 多头 ⇄ bear 空头，debate_rounds 轮，每轮必须反驳对方
  ③ research_manager 研究主管：裁判
  ④ trader 交易员：入场/止损/目标/仓位
  ⑤ risk 风控官：一票否决
  ⑥ pm 组合经理：最终拍板 + 持仓计划（失效条件/观察点）

两种运行方式，产出完全一样（都写 committee_runs / committee_opinions）：
  内置：run_builtin(symbol) —— Python 直接调用 OpenAI 兼容接口（DeepSeek/通义）
  外部：start_external(symbol) 生成档案 → 外部 AI 依次扮演角色，用 submit_opinion() 提交 → submit_final()
角色提示词在 prompts/committee_roles.md，两种方式共用。
"""
import json
import logging
import math
import os
import re
import threading
import time
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor

from . import agent, broker, db, indicators, market, news
from .config import BASE_DIR, DATA_DIR, load_config
from .model_errors import ModelOutputError

log = logging.getLogger("committee")

ROLES_PATH = os.path.join(BASE_DIR, "prompts", "committee_roles.md")
ANALYSTS = ["technical", "capital", "news", "fundamental", "sentiment"]
ROLE_NAMES = {"technical": "技术分析师", "capital": "资金分析师", "news": "消息分析师", "fundamental": "基本面分析师",
              "sentiment": "情绪题材分析师", "bull": "多头研究员", "bear": "空头研究员",
              "research_manager": "研究主管", "trader": "交易员", "risk": "风控官", "pm": "组合经理"}
ORDER = ANALYSTS + ["bull", "bear", "research_manager", "trader", "risk", "pm"]
DOSSIER_DIR = os.path.join(DATA_DIR, "committee")


def load_roles():
    with open(ROLES_PATH, encoding="utf-8") as f:
        text = f.read()
    parts = re.split(r"^## +(\w+)\s*$", text, flags=re.M)
    roles = {}
    for i in range(1, len(parts) - 1, 2):
        roles[parts[i]] = parts[i + 1].strip()
    return roles


def system_prompt(role, roles=None):
    roles = roles or load_roles()
    return roles.get("_common", "") + "\n\n---\n" + roles[role]


# ---------------- 档案 ----------------
class MarketDataUnavailable(RuntimeError):
    pass


def required_market_data(sym):
    """只有档案必需的报价和日 K 故障才触发行情恢复；不包含可选新闻、周 K。"""
    try:
        q = market.get_quote(sym)
        bars = market.get_kline(sym, "day", 150)
        if not q or not bars:
            raise ValueError("empty market data")
    except (ValueError, OSError):
        raise MarketDataUnavailable("行情或日 K 暂不可用") from None
    return q, bars


def build_dossier(sym, account="paper", intent="open"):
    from . import screener
    sym = market.normalize(sym)
    q, bars = required_market_data(sym)
    kl = indicators.merge_live(bars, q, market.today_str())
    try:
        wk = market.get_kline(sym, "week", 60)
    except Exception:
        wk = []
    it = news.intel(sym, q["name"], q, news_n=12)
    chk = news.distribution_check(q, indicators.summarize(kl), it)
    fund = news.fundamentals(sym) if market.board(sym) != "etf" else {"note": "ETF 无个股财务"}
    try:
        regime = screener.market_regime()
    except Exception as e:
        regime = {"error": str(e)}
    sector = None
    try:
        secs = screener.sectors()
        ind = fund.get("industry")
        if ind and ind in secs:
            sector = dict(secs[ind], name=ind)
    except Exception:
        pass
    from .config import style as account_style
    st = account_style(account)
    emo = None
    if st == "momentum":
        try:
            from . import emotion
            e = emotion.sentiment()
            emo = {k: e.get(k) for k in ("stage", "position_cap", "tip", "reasons", "error")}
            top_n = int(load_config()["momentum"].get("theme_top", 5))       # 和选股用同一个范围，免得选出来的票被委员会以"不在热门题材"否掉
            emo["theme_top_n"] = top_n
            emo["themes_hot"] = [{"rank": t["rank"], "name": t["name"], "zt": t["zt"], "max_lb": t["max_lb"]}
                                 for t in (e.get("themes") or []) if t["rank"] <= top_n]
            emo["this_stock"] = emotion.theme_of(sym, fund.get("industry"))
        except Exception as ex:
            emo = {"error": str(ex)}
    snap = broker.snapshot(account)
    cand = None
    try:
        lc = screener.latest_candidates(50, account)
        if lc:
            cand = next((c for c in lc["candidates"] if c["symbol"] == sym), None)
    except Exception:
        pass
    if emo is not None and cand:                 # 选股时已经算过题材排名：情绪数据拿不到/行业名对不上时用它补上
        m = cand.get("metrics") or {}
        ts = emo.get("this_stock") if isinstance(emo.get("this_stock"), dict) else {}
        if m.get("theme_rank") and not ts.get("rank"):
            emo["this_stock"] = dict(ts, industry=cand.get("industry"), rank=m["theme_rank"], source="选股时的题材排名")
    if emo is not None and isinstance(emo.get("this_stock"), dict) and emo.get("theme_top_n"):
        rk = emo["this_stock"].get("rank")
        emo["this_stock"]["in_hot_theme"] = bool(rk and rk <= emo["theme_top_n"])     # 程序算好，角色不用自己判断
    plan = db.one("SELECT * FROM plans WHERE account=? AND symbol=? AND status='active'", (account, sym))
    glob = None
    try:
        from . import global_market
        ov = global_market.overnight()
        if ov:
            glob = {"summary": ov["summary"], "quotes": {v["name"]: v["pct"] for v in ov["quotes"].values()},
                    "this_stock": global_market.link_for(fund.get("industry") or q["name"], ov)}
    except Exception:
        pass
    return {
        "symbol": sym, "name": q["name"], "board": market.BOARD_NAMES[market.board(sym)], "intent": intent,
        "as_of": market.now().strftime("%Y-%m-%d %H:%M"), "session": market.session_label(),
        "quote": agent._compact_quote(q),
        "daily": indicators.summarize(kl),
        "daily_last20": [[b["t"][5:], b["o"], b["c"], b["h"], b["l"], int(b["v"])] for b in kl[-20:]],
        "weekly": indicators.summarize(wk) if wk else None,
        "intel": it,
        "a_share_pattern": {"type": "疑似借利好出货" if chk[0] == "sell" else "疑似利空洗盘", "score": chk[1],
                            "reasons": chk[2]} if chk else None,
        "trading_style": st, "emotion": emo,
        "fundamentals": fund, "sector": sector, "market_regime": regime, "global_overnight": glob,
        "screener": cand,
        "account": {"account": account, "equity": snap["equity"], "cash": snap["cash"],
                    "positions": [{k: p[k] for k in ("symbol", "name", "shares", "avg_cost", "pnl_pct", "weight_pct")}
                                  for p in snap["positions"]],
                    "day_pnl_pct": snap["day_pnl_pct"]},
        "existing_plan": plan,
        "risk_limits": agent.model_risk_limits(load_config()["risk"]), "lot": market.lot_rule(sym)[0],
        "one_lot_cost": round(q["price"] * market.lot_rule(sym)[0], 2),
    }


# ---------------- 存储 ----------------
def _new_run(sym, name, account, intent, mode, trigger, price=None):
    """先建会议记录（网页立刻能看到），档案稍后补上。"""
    return db.run("INSERT INTO committee_runs(ts,symbol,name,account,intent,mode,trigger,status,price)"
                  " VALUES(?,?,?,?,?,?,?,?,?)",
                  (time.time(), sym, name, account, intent, mode, trigger, "running", price))


def _save_dossier(rid, dossier):
    os.makedirs(DOSSIER_DIR, exist_ok=True)
    path = os.path.join(DOSSIER_DIR, "run_%d_dossier.json" % rid)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dossier, f, ensure_ascii=False, indent=1, default=str)
    db.run("UPDATE committee_runs SET dossier_path=?,name=?,price=? WHERE id=?",
           (path, dossier.get("name"), (dossier.get("quote") or {}).get("price"), rid))


def _create_run(sym, name, account, intent, mode, trigger, price, dossier):
    rid = _new_run(sym, name, account, intent, mode, trigger, price)
    _save_dossier(rid, dossier)
    return rid


# 进行中会议的进度（内存，给网页显示）：run_id -> {stage, step, total, started}
PROGRESS = {}


def _progress(rid, step, total, stage):
    PROGRESS[rid] = {"stage": stage, "step": step, "total": total,
                     "started": PROGRESS.get(rid, {}).get("started", time.time())}
    log.info("委员会#%d [%d/%d] %s", rid, step, total, stage)


def save_opinion(run_id, role, op, rnd=1):
    if role not in ROLE_NAMES:
        raise ValueError("未知角色 %s，可选：%s" % (role, ", ".join(ORDER)))
    if isinstance(op, str):
        op = json.loads(op)
    db.run("INSERT INTO committee_opinions(run_id,role,round,ts,stance,score,confidence,summary,content)"
           " VALUES(?,?,?,?,?,?,?,?,?)",
           (run_id, role, rnd, time.time(), op.get("stance"), _f(op.get("score")), _f(op.get("confidence")),
            op.get("summary", "")[:300], json.dumps(op, ensure_ascii=False)))
    return op


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def validate_role_output(role, op):
    """仅验证会被持久化或执行的结构，不改变投票、置信度门槛或仓位计算。"""
    def invalid():
        raise ModelOutputError("委员会角色输出字段格式无效") from None

    if not isinstance(op, dict) or not op or op.get("error"):
        invalid()
    for key in ("stance", "summary"):
        if key in op and not isinstance(op[key], str):
            invalid()
    for key in ("score", "confidence", "max_position_pct", "position_pct", "entry_max",
                "stop_loss", "target", "trailing_pct", "max_hold_days"):
        if op.get(key) is not None:
            value = op[key]
            if type(value) not in (int, float):
                invalid()
            try:
                if not math.isfinite(value):
                    invalid()
            except OverflowError:
                invalid()
            if key in ("confidence", "max_position_pct", "position_pct") and not 0 <= value <= 1:
                invalid()
    if role == "risk" and type(op.get("veto")) is not bool:
        invalid()
    if role == "pm":
        decision = op.get("decision")
        if not isinstance(decision, str) or decision.lower() not in ("buy", "add", "wait", "pass"):
            invalid()
        if decision.lower() in ("buy", "add") and op.get("confidence") is None:
            invalid()


def finalize(run_id, final):
    """组合经理结论落库。决定是否通过门禁。"""
    cfg = load_config()["committee"]
    run = db.one("SELECT * FROM committee_runs WHERE id=?", (run_id,))
    if not run:
        raise ValueError("没有这个委员会会议 #%s" % run_id)
    risk = db.one("SELECT content FROM committee_opinions WHERE run_id=? AND role='risk' ORDER BY id DESC LIMIT 1",
                  (run_id,))
    risk = db.jloads(risk["content"], {}) if risk else {}
    message = ""
    try:
        if isinstance(final, str):
            from .llm import parse_json
            final = parse_json(final)
        if any(isinstance(op, dict) and op.get("error") for op in (final, risk)):
            if any(isinstance(op, dict) and op.get("error_kind") == "format" for op in (final, risk)):
                raise ModelOutputError("委员会格式无效")
            message = "模型调用失败，未形成有效委员会结论；请检查接口故障记录"
        else:
            validate_role_output("pm", final)
            # 外部非买入结论维持原行为；没有有效风控意见绝不能批准买入。
            if risk or final["decision"].lower() in ("buy", "add"):
                validate_role_output("risk", risk)
    except ModelOutputError:
        message = "模型回复格式无效，未形成有效委员会结论；未批准交易"
    if message:
        db.run("UPDATE committee_runs SET status='error',error=?,finished_at=? WHERE id=?",
               (message, time.time(), run_id))
        return {"run_id": run_id, "status": "error", "decision": "pass", "summary": message, "error": True}
    decision = (final.get("decision") or "pass").lower()
    conf = _f(final.get("confidence")) or 0
    notes = []
    if risk.get("veto") and decision in ("buy", "add"):
        decision = "pass"; notes.append("风控官否决：%s" % risk.get("veto_reason"))
    if decision in ("buy", "add") and conf < cfg["min_confidence"]:
        decision = "pass"; notes.append("组合经理置信度 %.2f < %.2f" % (conf, cfg["min_confidence"]))
    if risk.get("max_position_pct") is not None:
        risk_cap = float(risk["max_position_pct"])
        if final.get("position_pct") is not None:
            final["position_pct"] = min(float(final["position_pct"]), risk_cap)
        elif decision in ("buy", "add"):
            # 未指定仓位沿用旧的自动执行缺省值，风险官只能再收紧。
            final["position_pct"] = min(0.2, risk_cap)
    if decision in ("buy", "add") and final.get("position_pct") == 0:
        decision = "pass"; notes.append("本次会议允许仓位为零，不授权买入")
    final["decision"] = decision
    if notes:
        final["gate_notes"] = notes
    status = "approved" if decision in ("buy", "add") else "rejected"
    if run["status"] == "running" or run["status"] == "external":
        save_opinion(run_id, "pm", final, 1)
    if status == "rejected" and decision == "wait":
        from . import watch
        wid = watch.on_finalize(dict(run), final)
        if wid:
            final["entry_watch"] = wid
    db.run("UPDATE committee_runs SET status=?,decision=?,confidence=?,final=?,finished_at=? WHERE id=?",
           (status, decision, conf, json.dumps(final, ensure_ascii=False), time.time(), run_id))
    return dict(final, run_id=run_id, status=status)


def current_review(sym, account="paper"):
    """只看本账户本标的最新发起的会议，再查有效期；绝不回退到旧批准。"""
    r = db.one("SELECT * FROM committee_runs WHERE symbol=? AND COALESCE(NULLIF(account,''),'paper')=? "
               "ORDER BY id DESC LIMIT 1", (market.normalize(sym), account or "paper"))
    if not r:
        return None
    return _unexpired(r, load_config()["committee"]["valid_hours"], time.time())


def _unexpired(row, hours, now):
    stamp = row["finished_at"] or row["ts"]
    if not stamp or stamp + hours * 3600 < now:
        return None
    return dict(row, final=db.jloads(row["final"], {}), expires_at=stamp + hours * 3600)


def candidate_reviews(account, symbols, hours):
    """批量只读，与买入门禁同一版本规则。空值不是许可；备注不参与授权。"""
    symbols = tuple(dict.fromkeys(symbols))
    if not symbols:
        return {}
    slots = ",".join("?" for _ in symbols)
    rows = db.all("SELECT id,symbol,ts,finished_at,status,decision,final FROM committee_runs "
                  "WHERE id IN (SELECT MAX(id) FROM committee_runs WHERE COALESCE(NULLIF(account,''),'paper')=? "
                  "AND symbol IN (" + slots + ") GROUP BY symbol)", (account, *symbols))
    out = {}
    now = time.time()
    for row in rows:
        r = _unexpired(row, hours, now)
        if not r:
            continue
        ok = r["status"] == "approved" and bool(r["finished_at"])
        brief = {"id": r["id"], "status": r["status"], "decision": r["decision"], "authorized": ok,
                 "expires_at": market.datetime.fromtimestamp(r["expires_at"], market.CN_TZ).isoformat()}
        if ok:
            brief.update({k: r["final"].get(k) for k in ("entry_max", "stop_loss", "target", "position_pct")})
        out[r["symbol"]] = brief
    return out


def approved_run(sym, account="paper"):
    r = current_review(sym, account)
    return r if r and r["status"] == "approved" and r["finished_at"] else None


def get_run(run_id):
    r = db.one("SELECT * FROM committee_runs WHERE id=?", (run_id,))
    if not r:
        return None
    r["final"] = db.jloads(r["final"], {})
    r["opinions"] = db.all("SELECT role,round,ts,stance,score,confidence,summary,content FROM committee_opinions "
                           "WHERE run_id=? ORDER BY id", (run_id,))
    for o in r["opinions"]:
        o["content"] = db.jloads(o["content"], {})
        o["role_name"] = ROLE_NAMES.get(o["role"], o["role"])
    p = PROGRESS.get(run_id)
    if p:
        r["progress"] = dict(p, elapsed=round(time.time() - p["started"]))
    elif r["status"] == "running" and time.time() - (r["ts"] or 0) > 900:
        r["progress"] = {"stage": "可能已中断（程序重启过？）", "step": 0, "total": 1, "elapsed": 0, "stale": True}
    return r


# ---------------- 内置模式 ----------------
class BalanceUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("委员会模型返回 402，余额或额度不足，本批暂停")


class ReviewBatch:
    """一次收盘批次或一场模拟盘审核。首个真实请求检查 402 后开放并发，不额外付费试探。"""
    def __init__(self):
        from threading import Event, Lock
        self._first = Lock()
        self._ready = Event()
        self._blocked = Event()

    def check(self):
        if self._blocked.is_set():
            raise BalanceUnavailable()

    def chat(self, send):
        if not self._ready.is_set():
            with self._first:
                if not self._ready.is_set():
                    try:
                        return self._send(send)
                    finally:
                        # 首次请求结束即可放行；若为 402，_send 已先关闭本批。
                        self._ready.set()
        return self._send(send)

    def _send(self, send):
        from . import operations
        self.check()
        try:
            result = send()
        except Exception as exc:
            if getattr(exc, "code", None) != 402:
                raise
            self._blocked.set()
            operations.failure("committee", exc)
            raise BalanceUnavailable() from None
        # 已经在途的请求无法撤回，但不能在收到 402 后继续辩论或覆盖故障。
        self.check()
        return result


def _ask(role, payload, roles, cfg):
    from . import llm
    from . import operations
    cfg = dict(cfg, _usage_source="committee:" + role)
    batch = cfg.pop("_review_batch", None)
    msgs = [{"role": "system", "content": system_prompt(role, roles)},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False, default=str)}]
    last = None
    for attempt in range(2):
        try:
            reply = batch.chat(lambda: llm.chat(msgs, cfg)) if batch else llm.chat(msgs, cfg)
            answer = llm.parse_json(reply)
            validate_role_output(role, answer)
            operations.success("committee")
            return answer
        except BalanceUnavailable:
            raise
        except Exception as e:
            last = e
            if attempt == 1 or getattr(e, "code", None) in (401, 402, 403):
                break
            if isinstance(e, ModelOutputError):
                msgs.append({"role": "user", "content": "上次回复格式无效。请按角色要求返回单个完整的 JSON 对象，不要附解释，不要把数值或布尔字段写成对象。"})
            time.sleep(2)
    operations.failure("committee", last)
    invalid = isinstance(last, ModelOutputError)
    return {"stance": "中性", "score": 0, "confidence": 0,
            "summary": "模型回复格式无效" if invalid else "模型接口调用失败",
            "points": [], "error": True, "error_kind": "format" if invalid else "request"}


def _brief(op):
    keep = ("stance", "score", "confidence", "summary", "points", "rebuttals", "verdict", "key_bull", "key_bear",
            "main_force", "catalyst", "risk_events", "red_flags", "theme_stage", "market_fit", "support",
            "resistance", "action", "entry_max", "stop_loss", "target", "hold_days", "position_pct",
            "risk_reward", "veto", "veto_reason", "max_position_pct", "upside_target", "downside_risk")
    return {k: op[k] for k in keep if k in op}


def run_builtin(sym, account="paper", intent="open", trigger="manual", progress=None, rid=None, *, batch=None):
    from . import llm
    if not llm.enabled():
        raise RuntimeError("内置大模型未启用，请用外部模式：agent_cli.py committee start %s" % sym)
    ai_cfg = dict(load_config()["ai"])
    watch_review = (account == "paper" and intent == "open" and isinstance(trigger, str)
                    and (trigger == _WATCH_REVIEW or trigger.startswith(_WATCH_RETRY)))
    # 所有独立模拟审核都须遇 402 停止（含网页手动重试），是否允许自动复审另行严格判断。
    single_paper = batch is None and account == "paper"
    if single_paper:
        batch = ReviewBatch()
    if batch is not None:
        batch.check()
        ai_cfg["_review_batch"] = batch
    if ai_cfg.get("committee_model"):
        ai_cfg["llm_model"] = ai_cfg["committee_model"]
    rounds = load_config()["committee"]["debate_rounds"]
    roles = load_roles()
    sym = market.normalize(sym)
    total = 2 + rounds + 4      # 档案、分析师、N轮辩论、主管、交易员、风控、组合经理
    if rid is None:
        rid = _new_run(sym, _name(sym), account, intent, "builtin", trigger)
    ext = progress or (lambda m: None)

    def say(step, stage):
        _progress(rid, step, total, stage)
        ext("#%d %s" % (rid, stage))
    try:
        say(1, "准备档案：行情、资金、新闻、财务、大盘…")
        dossier = build_dossier(sym, account, intent)
        _save_dossier(rid, dossier)
        say(2, "5 位分析师并行分析中…")
        with ThreadPoolExecutor(max_workers=5) as ex:
            ops = dict(zip(ANALYSTS, ex.map(lambda r: _ask(r, {"dossier": dossier}, roles, ai_cfg), ANALYSTS)))
        for r, op in ops.items():
            save_opinion(rid, r, op)
        reports = {ROLE_NAMES[r]: _brief(op) for r, op in ops.items()}
        debate = []
        for rnd in range(1, rounds + 1):
            say(2 + rnd, "多空辩论 第 %d/%d 轮…" % (rnd, rounds))
            bull = _ask("bull", {"round": rnd, "dossier_core": _core(dossier), "analyst_reports": reports,
                                 "debate_so_far": debate}, roles, ai_cfg)
            save_opinion(rid, "bull", bull, rnd)
            debate.append({"role": "多头", "round": rnd, **_brief(bull)})
            bear = _ask("bear", {"round": rnd, "dossier_core": _core(dossier), "analyst_reports": reports,
                                 "debate_so_far": debate}, roles, ai_cfg)
            save_opinion(rid, "bear", bear, rnd)
            debate.append({"role": "空头", "round": rnd, **_brief(bear)})
        say(3 + rounds, "研究主管裁判中…")
        mgr = _ask("research_manager", {"dossier_core": _core(dossier), "analyst_reports": reports,
                                        "debate": debate}, roles, ai_cfg)
        save_opinion(rid, "research_manager", mgr)
        say(4 + rounds, "交易员制定买入方案…")
        trader = _ask("trader", {"dossier_core": _core(dossier), "research_manager": _brief(mgr),
                                 "account": dossier["account"], "risk_limits": dossier["risk_limits"]}, roles, ai_cfg)
        save_opinion(rid, "trader", trader)
        say(5 + rounds, "风控官审查中…")
        risk = _ask("risk", {"dossier_core": _core(dossier), "trader_plan": _brief(trader),
                             "account": dossier["account"], "market_regime": dossier["market_regime"],
                             "risk_limits": dossier["risk_limits"], "fundamentals": dossier["fundamentals"]},
                    roles, ai_cfg)
        save_opinion(rid, "risk", risk)
        say(6 + rounds, "组合经理拍板中…")
        pm = _ask("pm", {"dossier_core": _core(dossier), "analyst_reports": reports, "debate": debate,
                         "research_manager": _brief(mgr), "trader": _brief(trader), "risk": _brief(risk),
                         "account": dossier["account"], "existing_plan": dossier["existing_plan"]}, roles, ai_cfg)
        res = finalize(rid, pm)
        ext("#%d 结论：%s（%s）" % (rid, res["decision"], res.get("summary", "")))
        PROGRESS.pop(rid, None)
        return res
    except Exception as e:
        PROGRESS.pop(rid, None)
        if single_paper and isinstance(e, BalanceUnavailable):
            marker = json.dumps({"error": True, "error_kind": "balance", "http_status": 402})
            db.run("UPDATE committee_runs SET status='error',error=?,finished_at=?,final=? "
                   "WHERE id=? AND status='running'", (str(e), time.time(), marker, rid))
        else:
            db.run("UPDATE committee_runs SET status='error',error=?,finished_at=? WHERE id=?", (str(e), time.time(), rid))
            if watch_review and isinstance(e, MarketDataUnavailable):
                from . import operations
                operations.failure("market", e)  # 行情故障不是模型 402，不触发额度复审。
        raise


def _core(d):
    """给后面角色的精简档案（避免上下文过长）。"""
    return {k: d.get(k) for k in ("symbol", "name", "board", "intent", "as_of", "quote", "daily", "a_share_pattern",
                                  "sector", "lot", "one_lot_cost", "trading_style", "emotion")} | {
        "market_state": (d.get("market_regime") or {}).get("state"),
        "overnight_link": (d.get("global_overnight") or {}).get("this_stock"),
        "flow": (d.get("intel") or {}).get("flow_today"), "main_5d_yi": (d.get("intel") or {}).get("main_5d_yi"),
        "news_today": (d.get("intel") or {}).get("news_today")}


_running = {}      # (account, symbol) -> (thread, run_id)
_running_lock = threading.RLock()


_PAPER_RETRY = "模拟盘额度复审#"
_WATCH_REVIEW = "等回踩到价复审"
_WATCH_RETRY = "等回踩" + _PAPER_RETRY  # 延续等回踩前缀：复审再判 wait 时不得循环登记。


def _watch_origin(run, day):
    """仅认同日实际到价、与原始 wait 和本次中断会议双向匹配的模拟盘盯盘记录。"""
    return db.one("SELECT w.id,w.kind,w.entry,w.stop,w.expires_at FROM entry_watch w "
                  "JOIN committee_runs r ON r.id=w.run_id AND r.account=w.account AND r.symbol=w.symbol "
                  "WHERE w.account='paper' AND w.symbol=? AND w.status='triggered' AND w.rerun_id=? "
                  "AND r.status='rejected' AND r.decision='wait' AND r.mode='builtin' AND r.intent='open' "
                  "AND r.id<w.rerun_id AND r.finished_at<=w.updated_at AND w.created_at<=w.updated_at "
                  "AND w.updated_at>=? AND w.updated_at<=? AND w.expires_at>=?",
                  (run["symbol"], run["id"], day, run["ts"], run["ts"]))


def paper_balance_candidate(cfg, quotes=None):
    """只认当日首次开仓门禁或到价复审的明确 402；不从文案、收盘或重试记录推断。"""
    now = market.now()
    hm = now.strftime("%H%M")
    iv = cfg["ai"].get("llm_interval_min")
    gate = cfg["committee"]
    if (type(iv) is not int or iv <= 0 or "paper" not in cfg["ai"]["accounts"]
            or not gate["required_for_buy"] or not gate["auto_run_builtin"]
            or now.weekday() >= 5 or not ("0940" <= hm < "1130" or "1300" <= hm < "1450")
            or not market.is_market_open(now)):
        return
    day = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cutoff = now.timestamp() - max(10, iv) * 60
    rows = db.all("SELECT id,symbol,ts,finished_at,final,committee_runs.trigger FROM committee_runs WHERE account='paper' "
                  "AND mode='builtin' AND intent='open' AND status='error' AND decision IS NULL "
                  "AND (committee_runs.trigger LIKE ? OR committee_runs.trigger=?) "
                  "AND ts>=? AND finished_at<=? ORDER BY id DESC LIMIT 20", ("门禁:llm:%", _WATCH_REVIEW, day, cutoff))
    for row in rows:
        marker = db.jloads(row["final"])
        if (not isinstance(marker, dict) or marker.get("error") is not True
                or marker.get("error_kind") != "balance" or type(marker.get("http_status")) is not int
                or marker["http_status"] != 402
                or not row["ts"] <= row["finished_at"]):
            continue
        sym, rid = row["symbol"], row["id"]
        current = current_review(sym, "paper")
        if (not current or current["id"] != rid or current["status"] != "error"
                or not (current["trigger"].startswith("门禁:llm:") or current["trigger"] == _WATCH_REVIEW)
                or db.one("SELECT id FROM trades WHERE account='paper' AND symbol=? AND ts>=? LIMIT 1",
                          (sym, row["ts"]))
                or db.one("SELECT symbol FROM positions WHERE account='paper' AND symbol=? AND shares>0", (sym,))
                or not db.one("SELECT symbol FROM watchlist WHERE symbol=?", (sym,))):
            continue
        extra = {}
        if row["trigger"] == _WATCH_REVIEW:
            from . import watch
            w = _watch_origin(row, day)
            q = (quotes or {}).get(sym)
            if (not w or w["expires_at"] < now.timestamp() or w["kind"] not in ("pullback", "breakout")
                    or not q or not 0 < w["stop"] < w["entry"] or not w["stop"] < (q.get("low") or 0) <= q["price"]
                    or watch.triggered(w, q)[0] != "hit"):
                continue
            # 提示和实际送审前都用本轮行情复核；不重新激活旧盯盘或另行拉取行情。
            try:
                if agent._paper_buy_terms({"symbol": sym}, q, cfg) > w["entry"] * 1.01:
                    continue
            except agent.OrderError:
                continue
            extra["watch_id"] = w["id"]
        # 若额度在终审时耗尽，不能以复审绕过已经记录的风控否决。
        risk = db.one("SELECT content FROM committee_opinions WHERE run_id=? AND role='risk' ORDER BY id DESC LIMIT 1",
                      (rid,))
        if risk:
            op = db.jloads(risk["content"])
            if (not isinstance(op, dict) or op.get("error") or op.get("veto") is not False
                    or op.get("max_position_pct") == 0):
                continue
        return {**extra, "symbol": sym, "prior_run_id": rid, "account": "paper", "authorized": False,
                "instruction": "上次开仓审核因模型额度不足中止，不是批准。请按当前行情独立判断，"
                               "没有新买点就观望。仅当仍有买入理由且明确指定模拟盘时可重新申请；"
                               "本轮只重新审核，不执行旧单或本轮申请，获批仍须等待新的决策。"}


def retry_paper_balance(hint, quote=None):
    """只为新定时决策补一次全新审核，绝不携带旧下单动作。与网页手动重试共用同一把锁。"""
    from . import llm
    with _running_lock:
        quotes = {quote["symbol"]: quote} if quote else None
        if not llm.enabled() or not hint or paper_balance_candidate(load_config(), quotes) != hint:
            return
        sym = hint["symbol"]
        cur = _running.get(("paper", sym))
        if cur and cur[0].is_alive():
            return
        prefix = _WATCH_RETRY if "watch_id" in hint else _PAPER_RETRY
        return run_async(sym, "paper", "open", trigger=prefix + str(hint["prior_run_id"]))


def retry_run(run_id, account="paper"):
    """手动重试失败会议；保留历史，同一旧记录重复点击复用较新会议，不下单。"""
    if account not in ("paper", "live") or isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        raise ValueError("无效的会议或账户")
    with _running_lock:
        old = db.one("SELECT * FROM committee_runs WHERE id=?", (run_id,))
        if not old or (old.get("account") or "paper") != account:
            raise ValueError("没有这个账户的会议")
        if old["status"] != "error":
            raise ValueError("只能重试出错的会议；已通过、未通过或运行中的会议不会重新提交")
        latest = db.one("SELECT id,status FROM committee_runs WHERE symbol=? "
                        "AND COALESCE(NULLIF(account,''),'paper')=? ORDER BY id DESC LIMIT 1",
                        (old["symbol"], account))
        if latest and latest["id"] != run_id:
            return {"started": False, "run_id": latest["id"], "status": latest["status"]}
        result = run_async(old["symbol"], account, old.get("intent") or "open",
                           trigger="网页重试#%d" % run_id)
        current = db.one("SELECT status FROM committee_runs WHERE id=?", (result["run_id"],))
        return dict(result, status=current["status"] if current else "running")


def run_async(sym, account="paper", intent="open", trigger="auto", then_execute=None):
    # ThreadingHTTPServer 可同时收到重复点击；检查、创建、登记、启动必须串行。
    with _running_lock:
        return _run_async_locked(sym, account, intent, trigger, then_execute)


def _run_async_locked(sym, account="paper", intent="open", trigger="auto", then_execute=None):
    """后台跑内置委员会，立刻返回 {"started": bool, "run_id": int}。
    同一只股票已在开会时不重复开，返回进行中的会议号。then_execute=dict(决策动作) 时，通过后自动执行。"""
    sym = market.normalize(sym)
    cur = _running.get((account, sym))
    if cur and cur[0].is_alive():
        return {"started": False, "run_id": cur[1]}
    rid = _new_run(sym, _name(sym), account, intent, "builtin", trigger)
    _progress(rid, 0, 1, "排队中…")

    def _go():
        try:
            res = run_builtin(sym, account, intent, trigger, rid=rid)
            if then_execute and res["status"] == "approved":
                requested = then_execute.get("position_pct")
                allowed = res.get("position_pct")
                pct = min(1.0 if requested is None else float(requested), 0.2 if allowed is None else float(allowed))
                if pct <= 0:
                    log.info("委员会#%d 自动执行跳过：允许仓位为零", rid)
                    return
                act = dict(then_execute, symbol=sym, action="buy",
                           position_pct=pct,
                           confidence=res.get("confidence", 0.7),
                           reason="投研委员会#%d通过：%s" % (res["run_id"], res.get("thesis", "")[:120]))
                if account != "paper":
                    act.pop("shares", None)
                    act.pop("amount", None)
                agent.apply_decision({"market_view": "委员会#%d 自动执行" % res["run_id"], "actions": [act]},
                                     agent="committee#%d" % res["run_id"], trigger=trigger, expected_review_id=res["run_id"])
            else:
                from . import notify
                notify.send("投研委员会#%d：%s %s" % (res["run_id"], res.get("decision"), _name(sym)),
                            "**%s**  \n%s" % (res.get("summary", ""), "；".join(res.get("gate_notes", []))),
                            kind="committee_pass" if res.get("status") == "approved" else "committee_reject",
                            account=account)
        except Exception as e:
            log.error("委员会失败 %s: %s", sym, e)
            PROGRESS.pop(rid, None)
            # 前置配置错误也可能发生在 run_builtin 的 try 之前；不能遗留 running。
            # 通知失败则保留已经形成的通过/否决结果。
            db.run("UPDATE committee_runs SET status='error',error=?,finished_at=? "
                   "WHERE id=? AND status='running'",
                   ("审核执行失败，请检查模型连接和运行日志后重试", time.time(), rid))
    t = threading.Thread(target=_go, daemon=True, name="committee-%d" % rid)
    _running[(account, sym)] = (t, rid)
    try:
        t.start()
    except Exception:
        _running.pop((account, sym), None)
        PROGRESS.pop(rid, None)
        db.run("UPDATE committee_runs SET status='error',error=?,finished_at=? WHERE id=?",
               ("审核线程启动失败，请稍后重试", time.time(), rid))
        raise
    return {"started": True, "run_id": rid}


def _name(sym):
    r = db.one("SELECT name FROM quotes WHERE symbol=?", (sym,)) or \
        db.one("SELECT name FROM candidates WHERE symbol=? ORDER BY screen_id DESC LIMIT 1", (sym,)) or \
        db.one("SELECT name FROM watchlist WHERE symbol=?", (sym,))
    return r["name"] if r and r["name"] else sym


# ---------------- 外部模式 ----------------
def start_external(sym, account="paper", intent="open", trigger="external"):
    d = build_dossier(sym, account, intent)
    rid = _create_run(d["symbol"], d["name"], account, intent, "external", trigger, d["quote"]["price"], d)
    db.run("UPDATE committee_runs SET status='external' WHERE id=?", (rid,))
    return {"run_id": rid, "dossier_file": os.path.relpath(os.path.join(DOSSIER_DIR, "run_%d_dossier.json" % rid),
                                                           BASE_DIR),
            "roles_file": os.path.relpath(ROLES_PATH, BASE_DIR), "order": ORDER,
            "debate_rounds": load_config()["committee"]["debate_rounds"],
            "how": ("依次扮演角色（读 roles_file 中对应段落 + _common），每个角色写一个 JSON，用 "
                    "`agent_cli.py committee opinion %d <role> <file|->` 提交；5个分析师可并行（如有子代理）；"
                    "bull/bear 按轮次用 --round；最后组合经理用 `agent_cli.py committee final %d <file|->`" % (rid, rid)),
            "dossier": d}


# ---------------- 统计：哪个 agent 准 ----------------
def _has_regular_session(start, end):
    """是否覆盖工作日常规盘中时段。只排除周末，不把有重叠等同于实际开市。"""
    first = market.datetime.fromtimestamp(start, market.CN_TZ)
    for i in range(8):  # 一周内必然会遇到工作日；无需访问行情或节假日服务。
        day = first + timedelta(days=i)
        if day.weekday() >= 5:
            continue
        for hour, minute, length in ((9, 30, 120), (13, 0, 120)):
            opening = day.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
            if max(start, opening) < min(end, opening + length * 60):
                return True
    return False


def _approval_fills(account, rows):
    """只按决策回执和成交主键归因。模拟盘仅核算完整、单一来源的持仓周期。"""
    if not rows:
        return
    symbols = sorted({r["symbol"] for r in rows.values()})
    marks = ",".join("?" for _ in symbols)
    fills = db.all("SELECT id,ts,symbol,side,shares,amount,fee,decision_id,order_id FROM trades "
                   "WHERE account=? AND symbol IN (%s) ORDER BY id" % marks, (account, *symbols))
    since = min(r["finished_at"] for r in rows.values())
    decisions = db.all("SELECT id,results FROM decisions WHERE ts>=? AND results LIKE ? ORDER BY id",
                       (since, "%committee_run%"))
    links = {}
    for d in decisions:
        result = db.jloads(d["results"], {})
        actions = result.get("actions") if isinstance(result, dict) else None
        for a in actions if isinstance(actions, list) else []:
            if not isinstance(a, dict) or a.get("action") != "buy" or a.get("account") != account:
                continue
            rid = a.get("committee_run")
            if type(rid) is not int or rid not in rows or a.get("symbol") != rows[rid]["symbol"]:
                continue
            if a.get("status") == "rejected":
                rows[rid]["rejections"] += 1
                continue
            trade = a.get("trade")
            if account == "paper" and a.get("status") == "filled" and isinstance(trade, dict):
                oid = trade.get("trade_id")
            elif account == "live" and a.get("status") == "pending_confirm":
                oid = a.get("order_id")
                rows[rid]["outcome"] = "order_only"
            else:
                continue
            if type(oid) is int and oid > 0:
                links.setdefault((d["id"], oid, a["symbol"]), set()).add(rid)

    # 不把未平仓、其他策略混仓、手工调整或归属不明的收益归给单次批准。
    cycles, unknown = {}, set()
    for t in fills:
        sym = t["symbol"]
        key = t["id"] if account == "paper" else t["order_id"]
        ids = links.get((t["decision_id"], key, sym), set())
        rid = next(iter(ids)) if len(ids) == 1 and t["side"] == "buy" else None
        if rid and t["ts"] < rows[rid]["finished_at"]:
            rid = None
        if rid:
            rows[rid]["buys"] += 1
        if account != "paper":
            continue  # 实盘可手工对账，不能从回填成交推导完整成本。
        cycle = cycles.setdefault(sym, {"balance": 0, "owners": set(), "cash": 0, "fees": 0})
        buy = t["side"] == "buy"
        if buy:
            cycle["owners"].add(rid)
        if (t["side"] not in ("buy", "sell") or not t["shares"] or t["shares"] < 0
                or not t["amount"] or t["amount"] < 0 or t["fee"] is None or t["fee"] < 0):
            unknown.add(sym)
        if sym in unknown:
            continue
        cycle["balance"] += t["shares"] if buy else -t["shares"]
        cycle["cash"] += round(float(t["amount"]) * 100) * (-1 if buy else 1)
        cycle["fees"] += round(float(t["fee"]) * 100)
        if cycle["balance"] < 0:
            unknown.add(sym)
        elif not cycle["balance"]:
            for owner in cycle["owners"] - {None}:
                row = rows[owner]
                if len(cycle["owners"]) != 1:
                    row["outcome"] = "mixed"
                else:
                    row["_pnl"] += cycle["cash"] - cycle["fees"]
                    row["_fees"] += cycle["fees"]
            del cycles[sym]
    for row in rows.values():
        if not row["buys"]:
            if row["rejections"] and row["outcome"] == "unlinked":
                row["outcome"] = "rejected"
            continue
        owners = cycles.get(row["symbol"], {}).get("owners", set())
        if account == "live":
            row["outcome"] = "recorded"
        elif row["symbol"] in unknown or row["outcome"] == "mixed":
            row["outcome"] = "mixed"
        elif row["id"] in owners:
            row["outcome"] = "open" if len(owners) == 1 else "mixed"
        else:
            row.update(outcome="closed", net_pnl=row["_pnl"] / 100, fees=row["_fees"] / 100)


_DENIAL_SOURCES = ("authorization", "confidence", "review", "entry", "risk", "execution")


def _denial_source(replies):
    """同一决策只计一次；不从回执文字、会议关联或其他账户推断。"""
    codes = set()
    for reply in replies:
        if reply.get("status") != "rejected":
            continue
        code = reply.get("denial_source")
        codes.add(code if code in _DENIAL_SOURCES else "unknown")
    if not codes:
        return None
    if "unknown" in codes:
        return "unknown"
    return next(iter(codes)) if len(codes) == 1 else "multiple"


def _approval_trace(account, rows, now):
    """只看时间窗内的结构化动作。全局决策数不是该账户或该股票的评估次数。"""
    windows = list(rows.values())
    for row in windows:
        row["trace"] = dict(decisions=0, holds=0, unscoped_holds=0, last_hold=None,
                            requests=0, denied=0, reviewing=0, incomplete=0)
    # 仅取至多 20 个有效区间，不扫描两次批准之间的整段历史。超过上限不伪报零。
    ranges = " OR ".join("(ts>=? AND ts<=?)" for _ in windows)
    params = tuple(t for r in windows for t in (r["finished_at"], min(now, r["end_at"])))
    batch = db.all("SELECT id,ts,payload,results FROM decisions WHERE " + ranges +
                   " ORDER BY ts,id LIMIT 2001", params)
    if len(batch) > 2000:
        for row in windows:
            row["trace"] = None
        return

    def unpack(raw, key):
        data = db.jloads(raw, None)
        if not isinstance(data, dict):
            return None
        actions = data.get("actions", [] if key == "payload" else None)
        if actions is None and key == "payload":
            return []
        if isinstance(actions, list) and all(isinstance(a, dict) for a in actions):
            return actions
        return None

    def symbol(a):
        try:
            return market.normalize(a.get("symbol"))
        except ValueError:
            return None

    for d in batch:
        actions = unpack(d["payload"], "payload")
        receipts = unpack(d["results"], "results")
        for row in windows:
            if not row["finished_at"] <= d["ts"] <= row["end_at"]:
                continue
            if row["window"] == "superseded" and d["ts"] == row["end_at"]:
                continue
            trace, sym = row["trace"], row["symbol"]
            trace["decisions"] += 1
            incomplete = actions is None or receipts is None
            if any(a.get("action") not in ("buy", "sell") or a.get("account") not in ("paper", "live")
                   or not symbol(a) for a in receipts or []):
                incomplete = True
            matched = [a for a in receipts or [] if a.get("action") == "buy" and
                       a.get("account") == account and symbol(a) == sym]
            # 已执行请求用回执的实际盘别，不按今天的授权猜历史默认账户。
            if matched:
                trace["requests"] += 1
                source = _denial_source(matched)
                if source:
                    trace["denied"] += 1
                    counts = trace.setdefault("denial_sources", {})
                    counts[source] = counts.get(source, 0) + 1
                trace["reviewing"] += int(any(a.get("status") == "committee_running" for a in matched))
            scoped = unscoped = False
            for a in actions or []:
                side = str(a.get("action")).lower()
                if side not in ("hold", "buy", "sell"):
                    incomplete = True
                    continue
                target = symbol(a)
                if side == "buy" and not target:
                    incomplete = True
                if target != sym:
                    continue
                accounts = a.get("accounts")
                if accounts is not None:
                    if not isinstance(accounts, list) or not accounts or not all(
                            ac in ("paper", "live") for ac in accounts):
                        incomplete = True
                        continue
                    if account not in accounts:
                        continue
                if side == "hold":
                    if accounts is None:
                        unscoped = True
                    else:
                        scoped = True
                elif side == "buy" and not matched:
                    if accounts is not None or not any(
                            b.get("action") == "buy" and symbol(b) == sym for b in receipts or []):
                        incomplete = True
            if scoped or unscoped:
                trace["holds" if scoped else "unscoped_holds"] += 1
                trace["last_hold"] = d["id"]
            trace["incomplete"] += int(incomplete)


def final_failed(final):
    """历史模型失败曾保存为 rejected/pass。只认明确的布尔错误标记。"""
    return isinstance(final, dict) and final.get("error") is True


def _referral_state(row):
    status, choice = row["status"], row["decision"]
    if status == "error":
        return "error"
    if status in ("running", "external"):
        return "active"
    final = db.jloads(row["final"], None)
    if final_failed(final):
        return "legacy_error"
    if (not isinstance(final, dict) or final.get("error") not in (None, False)
            or choice != final.get("decision") or not row["finished_at"]):
        return "unknown"
    if status == "approved" and choice in ("buy", "add"):
        return "approved"
    if status == "rejected" and choice == "wait":
        return "wait"
    if status == "rejected" and choice == "pass":
        notes = final.get("gate_notes")
        if isinstance(notes, list) and any(isinstance(n, str) and n.strip() for n in notes):
            return "noted"
        return "pass"
    return "unknown"


def _referral_history(account):
    """从决策转审回执只读关联原会议，不能按当前同股最新会议替换。"""
    batch = db.all("SELECT results FROM decisions ORDER BY id DESC LIMIT 600")
    counts = {}
    total = 0
    partial = False
    for row in batch:
        data = db.jloads(row["results"], None)
        receipts = data.get("actions") if isinstance(data, dict) else None
        if not isinstance(receipts, list):
            partial = True
            continue
        for a in receipts:
            if not isinstance(a, dict):
                partial = True
                continue
            if a.get("account") != account or a.get("action") != "buy" or a.get("status") != "committee_running":
                continue
            total += 1
            rid, sym = a.get("committee_run"), a.get("symbol")
            if type(rid) is not int or not 0 < rid <= 9007199254740991 or not isinstance(sym, str):
                continue
            try:
                key = rid, market.normalize(sym)
            except ValueError:
                continue
            counts[key] = counts.get(key, 0) + 1
    items = []
    ids = sorted({rid for rid, _ in counts}, reverse=True)
    if len(ids) > 600:
        return None  # 异常规模时不以截断数据冒充全量
    if ids:
        rows = db.all("SELECT id,symbol,status,decision,final,finished_at FROM committee_runs "
                      "WHERE COALESCE(NULLIF(account,''),'paper')=? AND id IN (%s) ORDER BY id DESC"
                      % ",".join("?" for _ in ids), (account, *ids))
        for row in rows:
            n = counts.get((row["id"], row["symbol"]))
            if n:
                items.append(dict(id=row["id"], count=n, state=_referral_state(row)))
    return dict(account=account, scanned=len(batch), partial=partial, receipts=total,
                unmatched=total-sum(x["count"] for x in items), items=items)


def approval_outcomes(account):
    """最近 20 次批准的只读复盘，不开会、不查实时行情、不授予或续期交易权限。"""
    if account not in ("paper", "live"):
        raise ValueError("账户必须为 paper 或 live")
    hours = load_config()["committee"]["valid_hours"]
    now = market.now().timestamp()
    runs = db.all("SELECT id,symbol,name,finished_at FROM committee_runs "
                  "WHERE COALESCE(NULLIF(account,''),'paper')=? AND status='approved' "
                  "AND finished_at>0 ORDER BY id DESC LIMIT 20", (account,))
    rows = {}
    if runs:
        # 与 current_review 的最新会议规则一致：同票更新的会议即使失败也不回退授权。
        newer = db.all("SELECT id,symbol,ts FROM committee_runs WHERE id>? AND "
                       "COALESCE(NULLIF(account,''),'paper')=? ORDER BY id DESC", (runs[-1]["id"], account))
        next_by_symbol = {}
        for r in newer:
            next_by_symbol.setdefault(r["symbol"], []).append((r["id"], r["ts"]))
        for r in runs:
            start = r["finished_at"]
            expiry = start + hours * 3600
            next_ts = next((ts for rid, ts in reversed(next_by_symbol.get(r["symbol"], []))
                            if rid > r["id"]), None)
            replaced = next_ts is not None and next_ts <= min(expiry, now)
            end = max(start, next_ts) if replaced else expiry
            rows[r["id"]] = dict(r, end_at=end, has_session=_has_regular_session(start, end),
                                 window="superseded" if replaced else "expired" if now > expiry else "current",
                                 buys=0, rejections=0, outcome="unlinked", net_pnl=None, fees=None,
                                 _pnl=0, _fees=0)
        _approval_fills(account, rows)
        _approval_trace(account, rows, now)
        for row in rows.values():
            del row["_pnl"], row["_fees"]
    try:
        referrals = _referral_history(account)
    except Exception as exc:
        log.warning("转审回执暂不可用: %s", type(exc).__name__)
        referrals = None
    return {"account": account, "hours": hours, "items": list(rows.values()), "as_of": now,
            "referrals": referrals}


def stats(horizon_days=10):
    """独立行情观察：会议完成日收盘到第 N 根后续已收盘日线，均取同组前复权价。"""
    if type(horizon_days) is not int or not 1 <= horizon_days < 250:
        raise ValueError("评估周期须为 1 至 249 个交易日")
    now = market.now()
    runs = db.all("SELECT id,symbol,finished_at,final FROM committee_runs WHERE status IN ('approved','rejected')")
    perf, kcache = {}, {}
    skipped = {"unfinished": 0, "immature": 0, "missing_price": 0}
    evaluated = 0
    for r in runs:
        if final_failed(db.jloads(r["final"], None)):
            skipped["final_error"] = skipped.get("final_error", 0) + 1
            continue
        if not r["finished_at"]:
            skipped["unfinished"] += 1
            continue
        day = market.datetime.fromtimestamp(r["finished_at"], market.CN_TZ).date()
        if (now.date() - day).days < horizon_days:
            skipped["immature"] += 1
            continue
        sym = r["symbol"]
        if sym not in kcache:
            try:
                bars = market.get_kline(sym, "day", 250)
                history = {}
                for bar in bars:
                    stamp = date.fromisoformat(bar["t"])
                    if stamp.weekday() < 5 and (stamp < now.date() or (stamp == now.date() and now.hour >= 15)):
                        history[stamp] = bar.get("c")
                kcache[sym] = history
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
                kcache[sym] = {}
        history = kcache[sym]
        if day not in history:
            skipped["missing_price"] += 1
            continue
        after = sorted(d for d in history if d > day)
        if len(after) < horizon_days:
            skipped["immature"] += 1
            continue
        start, end = history[day], history[after[horizon_days - 1]]
        prices = [start] + [history[d] for d in after[:horizon_days]]
        if not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in prices):
            skipped["missing_price"] += 1
            continue
        ret = (end / start - 1) * 100
        evaluated += 1
        for o in db.all("SELECT role,stance FROM committee_opinions WHERE run_id=?", (r["id"],)):
            p = perf.setdefault(o["role"], {"n": 0, "right": 0, "neutral": 0, "ret_when_bull": []})
            if o["stance"] == "多":
                p["n"] += 1; p["right"] += ret > 0; p["ret_when_bull"].append(ret)
            elif o["stance"] == "空":
                p["n"] += 1; p["right"] += ret < 0
            else:
                p["neutral"] += 1
    out = []
    for role in ORDER:
        p = perf.get(role)
        if not p:
            continue
        out.append({"role": role, "name": ROLE_NAMES[role], "calls": p["n"], "neutral": p["neutral"],
                    "accuracy_pct": round(p["right"] / p["n"] * 100, 1) if p["n"] else None,
                    "avg_ret_when_bull": round(sum(p["ret_when_bull"]) / len(p["ret_when_bull"]), 2)
                    if p["ret_when_bull"] else None})
    return {"horizon_days": horizon_days, "runs_evaluated": evaluated, "roles": out,
            "runs_considered": len(runs), "skipped": skipped,
            "basis": "完成日收盘至第 N 根后续已收盘日线的前复权涨跌，不是成交收益"}
