"""每日收盘自动流程（不需要外部 AI）：

交易日 15:05 之后自动执行一次（engine 调度），也可手动：python3 agent_cli.py daily-close
  1. 全市场选股 → Top 候选
  2. 对前 N 只（跳过已持有、已有有效委员会结论的）用内置大模型开投研委员会
  3. 通过的加入自选（注明入场上限/止损），未通过的记录原因
  4. 推送一条收盘总结到微信，并写交易日志
  → 批准不等于成交；是否执行仍取决于盘中决策、批准有效期和风控。

需要：config.ai 内置大模型已启用（否则只做选股，不开委员会）。
"""
import logging
import time

from . import broker, committee, db, llm, market, notify, observation, screener
from .config import load_config

log = logging.getLogger("daily")


class CheckpointError(RuntimeError):
    """持久化失败必须停止，不能当普通候选故障继续花费模型额度。"""


def _saver(callback):
    def save():
        try:
            if callback:
                callback()
        except Exception as exc:
            raise CheckpointError("收盘检查点写入失败，已停止") from exc
    return save


def run_daily_close(progress=None, force=False, accounts=None, checkpoint=None, save_checkpoint=None):
    """每个交给 AI 的账户各跑一遍（模拟盘、实盘的选股和委员会互不共用）。默认只有模拟盘。"""
    cfg = load_config()
    if not force and not market.is_trading_day(market.now()):
        return {"skipped": "非交易日"}
    accts = accounts or [a for a in ("paper", "live") if a in cfg["ai"]["accounts"]] or ["paper"]
    save = _saver(save_checkpoint)
    if checkpoint is not None:
        checkpoint.setdefault("account_order", list(accts))
        checkpoint.setdefault("accounts", {})
        save()
        # 恢复沿用原账户名单，但必须仍在当前授权内；绝不新增账户。
        accts = [a for a in checkpoint["account_order"] if a in cfg["ai"]["accounts"] and a in accts]
    out = {"accounts": {}, "approved": [], "reviewed": []}
    batch = committee.ReviewBatch() if checkpoint is not None else None
    for a in accts:
        if a == "live":
            acc = db.one("SELECT cash FROM accounts WHERE id='live'") or {}
            if not acc.get("cash") and not db.one("SELECT 1 FROM positions WHERE account='live' AND shares>0"):
                out["accounts"][a] = {"skipped": "实盘还没录入资金，跳过", "approved": [], "reviewed": []}
                continue
        try:
            cp = checkpoint["accounts"].setdefault(a, {}) if checkpoint is not None else None
            r = _close_one(a, progress, checkpoint=cp, save_checkpoint=save_checkpoint, batch=batch)
        except CheckpointError:
            raise
        except Exception as e:
            log.exception("收盘流程失败 %s", a)
            r = {"error": str(e), "approved": [], "reviewed": []}
            notify.send("收盘流程失败（%s）" % ("实盘" if a == "live" else "模拟盘"), str(e), kind="system")
        out["accounts"][a] = r
        out["approved"] += r.get("approved", [])
        out["reviewed"] += r.get("reviewed", [])
        weekly_sent = checkpoint is not None and checkpoint["accounts"].get(a, {}).get("weekly_sent")
        if market.now().weekday() == 4 and not r.get("error") and not r.get("errors") and not weekly_sent:
            try:
                from . import review
                review.send_weekly(a)
                if checkpoint is not None:
                    checkpoint["accounts"].setdefault(a, {})["weekly_sent"] = True
                    save()
            except CheckpointError:
                raise
            except Exception as e:
                log.warning("周报失败 %s: %s", a, e)
    try:                                         # 每日维护：备份 data、清理旧的秒级行情和会议资料
        from . import housekeeping
        if checkpoint is None or not checkpoint.get("housekeeping_done"):
            out["housekeeping"] = housekeeping.daily()
            if checkpoint is not None:
                checkpoint["housekeeping_done"] = True
                save()
    except CheckpointError:
        raise
    except Exception as e:
        log.warning("每日维护失败: %s", e)
    if len(accts) == 1:
        return dict(out["accounts"][accts[0]], account=accts[0])
    return out


SCREEN_RETRY_WAITS = (60, 180)      # 行情接口偶尔 502/超时（11-12 收盘那次 1 秒就失败了）：等 1 分钟、3 分钟各重试一次


def _screen_with_retry(account, say):
    for i, wait in enumerate(SCREEN_RETRY_WAITS + (None,)):
        try:
            return screener.run(account=account)
        except Exception as e:
            if wait is None:
                raise
            log.warning("选股失败（第 %d 次）：%s，%d 秒后重试", i + 1, e, wait)
            say("选股失败：%s，%d 秒后重试…" % (e, wait))
            time.sleep(wait)


def finished_reviews(account, symbols, started, now):
    """审核前和恢复短测前共用：只认本账户、本次选股后的最新会议，不恢复交易授权。"""
    if not symbols:
        return {}
    marks = ",".join("?" for _ in symbols)
    # 先选最新会议，再判定状态。先过滤错误会错误地找回已经被替代的旧批准。
    rows = db.all("SELECT id,symbol,ts,finished_at,status,decision,intent,final FROM committee_runs "
                  "WHERE id IN (SELECT MAX(id) FROM committee_runs "
                  "WHERE COALESCE(NULLIF(account,''),'paper')=? AND symbol IN (" + marks + ") "
                  "GROUP BY symbol)", (account, *symbols))
    results = {}
    for r in rows:
        if (r["intent"] != "open" or r["status"] not in ("approved", "rejected")
                or (r["ts"] or 0) < started):
            continue
        final = db.jloads(r["final"], None)
        allowed = ("buy",) if r["status"] == "approved" else ("wait", "pass")
        if (not r["ts"] <= (r["finished_at"] or 0) <= now.timestamp()
                or not isinstance(final, dict) or r["decision"] not in allowed
                or final.get("decision") != r["decision"]):
            raise ValueError("会议结论或完成时间不一致，暂停重复审核")
        # 仅带回总结所需字段；会议号和状态以数据库为准。
        item = {k: final[k] for k in ("decision", "summary", "gate_notes", "entry_max",
                                      "stop_loss", "target") if k in final}
        results[r["symbol"]] = dict(item, status=r["status"], run_id=r["id"])
    return results


def _zero_cap_reason(regime):
    """只说明原批次的择时快照，不按当前配置倒推历史阈值。"""
    emo = regime.get("emotion") or {}
    if regime.get("risk_error") or regime.get("error") or regime.get("emotion_error") or emo.get("error"):
        return "行情数据异常，新开仓上限 0%"
    state, stage = regime.get("state"), emo.get("stage")
    labels = ["大盘" + state] if state in ("强势", "震荡", "弱势", "冰点") else []
    if stage and emo.get("position_cap") == 0:
        labels.append("情绪" + stage)
    return "，".join(labels + ["新开仓上限 0%"])


def _close_one(account, progress=None, checkpoint=None, save_checkpoint=None, batch=None):
    say = progress or (lambda m: log.info(m))
    save = _saver(save_checkpoint)
    cp = checkpoint
    if cp is not None and cp.get("complete"):
        return cp["summary"]
    cfg = load_config()
    now = market.now()
    an = "实盘" if account == "live" else "模拟盘"
    t0 = time.time()
    say("每日收盘流程（%s）：选股中…" % an)
    res = cp.get("screen") if cp is not None else None
    if res is None:
        res = _screen_with_retry(account, say)
        if cp is not None:
            cp["screen"] = res
            cp["started_at"] = time.time()
            save()
    cands = res["candidates"]
    regime = res["regime"]
    summary = {"screen_id": res["screen_id"], "regime": regime.get("state"), "candidates": len(cands),
               "reviewed": [], "approved": [], "rejected": [], "errors": []}
    n = cfg["screener"].get("committee_top", 10)
    emo = regime.get("emotion") or {}
    cold = None
    if regime.get("position_cap", 1) <= 0:
        cold = _zero_cap_reason(regime)
        say("%s，不开新仓，跳过正式开仓审核" % cold)
        n = 0
    elif emo.get("stage") == "冰点" or 0 < (emo.get("position_cap") or 1) <= 0.15:
        # 冰点日（或跌停多、上限被压到 15% 的日子）只送分最高的几只（选出来的本来就是大跌里逆势走强的）
        n = min(n, int(cfg["screener"].get("freeze_committee_top", 3)))
        say("%s：只送前 %d 名逆势走强的去委员会，小仓位" % ("情绪冰点" if emo.get("stage") == "冰点" else "跌停多", n))
    if not llm.enabled():
        say("内置大模型未启用，只选股不开委员会")
        n = 0
    # 只有自动收盘才可新增研究；旧批次或手动 daily-close 不追溯收费。
    observe = (cold and account == "paper" and cp is not None and save_checkpoint is not None
               and batch is not None and observation.eligible(res) and llm.enabled()
               and "paper" in cfg["ai"]["accounts"] and cfg["screener"].get("auto_daily", True))
    research = []
    if cp is not None and "picked" in cp:
        picked, skipped = cp["picked"], cp.get("skipped", [])
    else:
        held = {p["symbol"] for p in broker.get_positions(account)}
        picked, skipped = [], []
        min_score = cfg["screener"].get("committee_min_score", 0.5)
        quota = observation.limit(cfg) if observe else n
        for c in cands:
            if len(picked) >= quota:
                break
            if observe and not observation.valid_candidate(c, picked):
                continue
            if c["score"] < min_score:
                skipped.append("%s(分太低)" % c["name"]); continue
            if c["symbol"] in held or committee.approved_run(c["symbol"], account):
                continue
            if db.one("SELECT 1 FROM committee_runs WHERE symbol=? AND COALESCE(account,'paper')=? AND ts>? "
                      "AND status IN ('approved','rejected')", (c["symbol"], account, time.time() - 20 * 3600)):
                skipped.append("%s(今天审过)" % c["name"]); continue
            picked.append(c)
        if observe:
            research, picked = picked, []  # 正式审核/重试始终看到空队列
        if cp is not None:
            cp.update(picked=picked, skipped=skipped, results={})
            # 有研究时由 review 同时保存空正式队列和研究占位，避免中断后漏掉研究。
            if not research:
                save()
    observation_text = ""
    if observe and not picked and not cp.get("results") and (research or cp.get("observation")):
        say("模拟盘观察初审：仅研究，不授予开仓权限")
        obs = observation.review(cp, research, save, load_config)
        observation_text = observation.label(obs)
        summary["observation_summary"] = observation_text
    summary["skipped"] = skipped
    summary["failure_kinds"] = {}
    summary["deferred_symbols"] = []

    def review(c):
        if cp is not None:
            current = load_config()
            if (account not in current["ai"]["accounts"] or not current["screener"].get("auto_daily", True)
                    or not llm.enabled()):
                raise RuntimeError("账户授权/自动流程/模型开关已关闭")
            now = market.now()
            start = market.datetime.fromtimestamp(cp["started_at"], market.CN_TZ)
            if now.date() != start.date() or not (1505 <= now.hour * 100 + now.minute < 1700):
                raise RuntimeError("已超出当天收盘恢复窗口")
            cached = cp.get("results", {}).get(c["symbol"])
            if cached:
                return cached, False
            # 已落库但检查点尚未来得及保存的最终结论也不重复调用模型。
            finished = finished_reviews(account, [c["symbol"]], cp["started_at"], now)
            if c["symbol"] in finished:
                return finished[c["symbol"]], False
        say("委员会审核 %s %s（选股第%d名 %.1f分）…" % (c["name"], c["symbol"], c["rank"], c["score"]))
        options = {"batch": batch} if batch is not None else {}
        return committee.run_builtin(c["symbol"], account, "open", trigger="每日收盘自动", **options), True
    from concurrent.futures import ThreadPoolExecutor, as_completed
    par = max(1, int(cfg["screener"].get("committee_parallel", 3)))
    with ThreadPoolExecutor(max_workers=par) as ex:
        # 只把本次真实完成的其他股票作为行情可用的旁证，缓存和已落库结论不能证明当前可用。
        fresh = set()
        offset, isolated = 0, False
        while offset < len(picked):
            width = 1 if isolated else par
            group = picked[offset:offset + width]
            offset += len(group)
            futs = {ex.submit(review, c): c for c in group}
            for fu in as_completed(futs):
                c = futs[fu]
                try:
                    r, ran = fu.result()
                    if r.get("status") not in ("approved", "rejected"):
                        summary["failure_kinds"][c["symbol"]] = "other"
                        summary["errors"].append("%s: %s" % (c["symbol"], r.get("summary", "委员会调用失败")))
                        continue
                    if cp is not None:
                        cp["results"][c["symbol"]] = r
                    item = {"symbol": c["symbol"], "name": c["name"], "rank": c["rank"], "run_id": r["run_id"],
                            "decision": r.get("decision"), "summary": r.get("summary", "")[:120]}
                    summary["reviewed"].append(item)
                    if ran:
                        fresh.add(c["symbol"])
                    if r["status"] == "approved":
                        summary["approved"].append(item)
                        note = an + "委员会#%d通过：入场≤%s 止损%s 目标%s" % (r["run_id"], r.get("entry_max"),
                                                              r.get("stop_loss"), r.get("target"))
                        db.run("INSERT OR REPLACE INTO watchlist VALUES(?,?,?,?,?)",
                               (c["symbol"], c["name"], note, "daily-close", time.time()))
                    else:
                        summary["rejected"].append(dict(item, why="；".join(r.get("gate_notes", []))
                                                        or r.get("summary", "")[:80]))
                except Exception as e:
                    if isinstance(e, (committee.BalanceUnavailable, committee.MarketDataUnavailable)):
                        kind = "balance" if isinstance(e, committee.BalanceUnavailable) else "market"
                        log.warning("收盘审核暂停 %s: %s", c["symbol"], e)
                    else:
                        kind = "other"
                        log.exception("委员会失败 %s", c["symbol"])
                    summary["failure_kinds"][c["symbol"]] = kind
                    summary["errors"].append("%s: %s" % (c["symbol"], e))
                if cp is not None:
                    save()
            if cp is not None and summary["errors"]:
                failures = summary["failure_kinds"]
                # 仅模拟盘自动任务：孤立的一只缺行情不挡住整批。先写检查点，再按原排名单只推进；
                # 任何新增故障（含第二只行情失败）、无独立成功证据、402 或未知错误仍停止。
                if (account == "paper" and batch is not None and len(summary["errors"]) == 1
                        and set(failures.values()) == {"market"} and fresh.difference(failures)):
                    if offset < len(picked) and not isolated:
                        cp["summary"] = summary
                        save()
                        isolated = True
                    continue
                # 重试时后面的小组可能含已保存的结果；不能把这些结论记作未启动。
                deferred = [x["symbol"] for x in picked[offset:] if x["symbol"] not in cp["results"]]
                summary["deferred_symbols"] = deferred
                summary["errors"] += ["%s: 前批故障，尚未审核" % sym for sym in deferred]
                break
    for k in ("reviewed", "approved", "rejected"):
        summary[k].sort(key=lambda x: x.get("rank", 99))
    summary["seconds"] = round(time.time() - t0)

    # 推送 + 交易日志
    snap = broker.snapshot(account)
    lines = ["**大盘：%s**%s（新开仓总仓位上限 %d%%）  " % (
        regime.get("state"), "，情绪：%s（%s）" % (emo["stage"], "，".join(emo.get("reasons", [])[:2])) if emo else "",
        int(regime.get("position_cap", 0) * 100)),
             an + "：总资产 %.2f，今日 %s%%，持仓 %d 只" % (snap["equity"], snap["day_pnl_pct"], len(snap["positions"])), ""]
    if summary["approved"]:
        lines.append("✅ **委员会通过（%s）：**" % ("模拟盘，仍需盘中决策及风控" if account == "paper" else "实盘，仍需人工确认"))
        lines.append("批准不等于成交。批准可能在下个交易时段前到期，届时不能沿用。")
        lines += ["- #%d %s：%s" % (a["run_id"], a["name"], a["summary"]) for a in summary["approved"]]
    if summary["rejected"]:
        lines.append("❌ 未通过：" + "；".join("%s（%s）" % (a["name"], a["why"][:40]) for a in summary["rejected"]))
    if summary["errors"]:
        lines.append("⚠️ 审核未完成：%d只失败或尚未启动，不能当作投研否决或没有候选；保留成功结果等待恢复。" % len(summary["errors"]))
    elif not summary["reviewed"]:
        reason = cold or ("内置大模型未启用" if not llm.enabled() else "本批没有候选" if not cands
                          else "送审名额为 0" if not n else "无符合送审条件的候选")
        summary["no_review_reason"] = reason
        if observation_text:
            lines.append("未送正式开仓审核（%s）。%s；仅研究，不是买入许可。" % (reason, observation_text))
        else:
            lines.append("今天没有送审（%s）" % reason)
    if emo.get("themes"):
        lines.append("\n🔥 热门题材：" + "、".join("%s(%d家涨停)" % (t["name"], t["zt"]) for t in emo["themes"][:5]))
    lines.append("\n选股前5：" + "、".join("%s(%.1f)" % (c["name"], c["score"]) for c in cands[:5]))
    if cp is not None and summary["errors"]:
        cp["summary"] = summary
        save()
        return summary
    outcome = "审核未完成" if summary["errors"] else "未送审" if summary.get("no_review_reason") else "通过%d只" % len(summary["approved"])
    if observation_text:
        outcome = observation_text + "，禁止新开仓"
    notify.send(an + "收盘总结：%s，%s" % (regime.get("state"), outcome), "\n".join(lines),
                kind="daily", account=account)
    try:
        from . import agent
        agent.journal_append("【每日收盘自动·" + an + " %s】大盘%s；送审%d只，通过：%s；未通过：%s" % (
            now.strftime("%m-%d"), regime.get("state"), len(summary["reviewed"]),
            "、".join(a["name"] for a in summary["approved"]) or "无",
            "、".join(a["name"] for a in summary["rejected"]) or "无")
            + ("；未送审：" + summary["no_review_reason"] if summary.get("no_review_reason") else "")
            + ("；" + observation_text + "，仅研究，无开仓授权" if observation_text else ""),
            author="daily-close")
    except Exception:
        pass
    say("每日收盘流程完成：通过 %d / 送审 %d，用时 %ds" % (len(summary["approved"]), len(summary["reviewed"]),
                                                summary["seconds"]))
    if cp is not None:
        cp.update(summary=summary, complete=True)
        save()
    return summary
