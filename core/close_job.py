"""收盘任务的有界恢复：完成才记 done；检查点只包含选股及审核结果，不保存密钥。"""
import fcntl
import json
import logging
import math
import os
import re
import threading

from . import committee, config, daily, llm, market, notify
from .config import DATA_DIR, load_config

log = logging.getLogger("close_job")
RETRY_SECONDS = 600
MAX_ATTEMPTS = 3                    # 初次 + 最多两次实际恢复
MAX_PROBES = 6                      # 每轮至多短测一个委员会模型，行情不可用时不测模型
_lock = threading.Lock()


def busy():
    return _lock.locked()


def state_path(day):
    return os.path.join(DATA_DIR, "daily_close.%s.json" % day)


def read_state(day):
    try:
        with open(state_path(day), encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        return None
    if (not isinstance(st, dict) or st.get("day") != day or st.get("version") != 1
            or st.get("status") not in ("running", "retry_wait", "done", "exhausted")
            or not isinstance(st.get("checkpoint"), dict)):
        raise ValueError("收盘检查点格式无效")
    for key in ("attempts", "probes", "next_retry"):
        if (type(st.get(key)) not in (int, float) or not math.isfinite(st[key]) or st[key] < 0
                or (key != "next_retry" and type(st[key]) is not int)):
            raise ValueError("收盘检查点计数无效")
    return st


def _write(path, value):
    # 同一跨进程锁内替换；写失败即中止，不丢掉检查点重跑。
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _save(st):
    _write(state_path(st["day"]), json.dumps(st, ensure_ascii=False, allow_nan=False))


def _window(now):
    return 1505 <= now.hour * 100 + now.minute < 1700 and market.is_trading_day(now)


def _balance_delay(now, probes):
    """402 才摊开剩余探测；尽量覆盖到 16:50，保留至少十分钟给恢复。"""
    remaining = MAX_PROBES - probes
    last = now.replace(hour=16, minute=50, second=0, microsecond=0)
    return max(RETRY_SECONDS, int((last - now).total_seconds() / remaining))


def _schedule_check(st, now):
    """只在还有复查次数时调用。已确认的 402 在短测成功前保留后段机会。"""
    delay = RETRY_SECONDS
    if st.get("balance_pending") is True:
        delay = st["probe_interval"] = _balance_delay(now, st["probes"])
    st["next_retry"] = now.timestamp() + delay
    return market.datetime.fromtimestamp(st["next_retry"], market.CN_TZ).strftime("%H:%M:%S")


def _errors(result):
    rows = [result] + list((result.get("accounts") or {}).values())
    return [str(x["error"]) for x in rows if x.get("error")] + [
        str(e) for x in rows for e in x.get("errors", [])]


def _completed_message(result):
    # 多账户收盘可能只有模拟盘参与，未录入资金的实盘不计作已审核。
    accounts = result.get("accounts") or {result.get("account"): result}
    parts = []
    for account, row in accounts.items():
        name = {"paper": "模拟盘", "live": "实盘"}.get(account, "")
        if row.get("reviewed"):
            parts.append("%s已审核 %d 只" % (name, len(row["reviewed"])))
        elif account == "paper" and row.get("observation_summary"):
            parts.append("模拟盘%s，未送正式审核" % row["observation_summary"])
        elif row.get("no_review_reason"):
            parts.append("%s未送审（%s）" % (name, row["no_review_reason"]))
        elif row.get("screen_id"):
            parts.append(name + "未送审")
    return "完成：" + ("；".join(parts) or "收盘流程结束")


def _plan_authorized(st, cfg):
    permitted = cfg["ai"].get("accounts") or []
    plan = (st or {}).get("checkpoint", {}).get("account_order")
    return any(a in permitted and (plan is None or a in plan) for a in ("paper", "live"))


def _symbols(part):
    return list(dict.fromkeys(x["symbol"] for x in part.get("picked", [])
                if isinstance(x, dict) and isinstance(x.get("symbol"), str)
                and re.fullmatch(r"(?:sh|sz|bj)[0-9]{6}", x["symbol"])))


def _restore_finished(st, cfg, now):
    """短测前按原批次补齐已落库的结论；只用于进度和收盘汇总，不授予交易权限。"""
    cp = st["checkpoint"]
    order = cp.get("account_order") or []
    ready = bool(order)
    for account in order:
        if account not in ("paper", "live") or account not in cfg["ai"]["accounts"]:
            ready = False
            continue
        part = cp.get("accounts", {}).get(account, {})
        if part.get("complete"):
            continue
        started = part.get("started_at")
        symbols = _symbols(part)
        if (not part.get("screen") or type(started) not in (int, float) or not 0 < started <= now.timestamp()
                or market.datetime.fromtimestamp(started, market.CN_TZ).date() != now.date()):
            ready = False
            continue
        if account == "paper" and part.get("observation"):
            from . import observation
            if observation.public(part):
                # 初审开始前已持久化占位；只补汇总，不为恢复它额外付费短测。
                continue
        if not symbols or len(symbols) != len(part["picked"]):
            ready = False
            continue
        results = part["results"]
        pending = [s for s in symbols if s not in results]
        if pending:
            results.update(daily.finished_reviews(account, pending, started, now))
        if _batch_counts(part)[1]:
            ready = False
    return ready


def _market_targets(st, cfg):
    """只复查本日、本批、仍获授权且上次确实缺行情的未完成股票。"""
    cp = st["checkpoint"]
    for account in cp.get("account_order", []):
        if account not in ("paper", "live") or account not in cfg["ai"]["accounts"]:
            continue
        part = cp.get("accounts", {}).get(account, {})
        if part.get("complete"):
            continue
        failures = part.get("summary", {}).get("failure_kinds", {})
        for sym in _symbols(part):
            if sym not in part.get("results", {}) and failures.get(sym) == "market":
                yield sym


def _batch_counts(part):
    symbols, pending = _symbols(part), []
    results = part.get("results", {})
    counts = dict(planned=len(symbols), completed=0, approved=0, wait=0, rejected=0)
    for sym in symbols:
        row = results.get(sym)
        if not isinstance(row, dict) or row.get("status") not in ("approved", "rejected"):
            pending.append(sym)
            continue
        counts["completed"] += 1
        if row["status"] == "approved":
            counts["approved"] += 1
        elif row.get("decision") == "wait":
            counts["wait"] += 1
        else:
            counts["rejected"] += 1
    failures = part.get("summary", {}).get("failure_kinds", {})
    counts["causes"] = sorted({failures.get(s) for s in pending
                               if failures.get(s) in ("balance", "market", "other")})
    if not symbols and (part.get("screen") or {}).get("regime", {}).get("position_cap") == 0:
        counts["no_position"] = True
    return counts, pending


def _pending_kinds(part, pending, st):
    """仅返回已确认的检查点分类；旧数据只认程序写入的完整固定标记。"""
    summary = part.get("summary") or {}
    if (st["status"] not in ("retry_wait", "exhausted") or not st["attempts"]
            or summary.get("screen_id") != part["screen"]["screen_id"]):
        return {}
    failures = summary.get("failure_kinds", {})
    out = {s: failures[s] for s in pending if failures.get(s) in ("market", "balance", "other")}
    # 后续尝试的跳过标记不是「从未启动」的证明。
    if st["attempts"] != 1:
        return out
    if "deferred_symbols" in summary:
        deferred = summary["deferred_symbols"]
        if not isinstance(deferred, list) or not all(isinstance(s, str) for s in deferred):
            return out
        marks = set(deferred)
    else:
        errors = summary.get("errors")
        if not isinstance(errors, list):
            return out
        marks = {s for s in pending if s + ": 前批故障，尚未审核" in errors}
    # 只有在前面一组失败后，剩余整段才可能未提交。
    if marks and len(marks) < len(pending) and marks == set(pending[-len(marks):]):
        for sym in marks:
            if sym not in failures:
                out[sym] = "deferred"
            else:
                out.pop(sym, None)
    return out


def batch_history(account):
    """最近五个有原始选股清单的收盘批次。只读本地检查点，不调用行情、交易或模型。"""
    from datetime import timedelta
    from . import llm_usage
    if account not in ("paper", "live"):
        raise ValueError("账户必须为 paper 或 live")
    now = market.now()
    seen, items, skipped = set(), [], 0
    totals = dict(planned=0, completed=0, approved=0, wait=0, rejected=0, pending=0)
    for offset in range(30):
        day = (now.date() - timedelta(days=offset)).strftime("%Y%m%d")
        try:
            st = read_state(day)
            if not st:
                continue
            cp = st["checkpoint"]
            part = cp.get("accounts", {}).get(account)
            if part is None:
                continue
            screen = part["screen"]
            sid = screen["screen_id"]
            if (type(sid) is not int or sid <= 0 or sid in seen
                    or screen.get("account", account) != account or account not in cp.get("account_order", [account])
                    or not isinstance(part["picked"], list) or not isinstance(part["results"], dict)):
                raise ValueError
            picks = part["picked"]
            if any(not isinstance(c, dict) or not isinstance(c.get("symbol"), str)
                   or not re.fullmatch(r"(?:sh|sz|bj)[0-9]{6}", c["symbol"]) for c in picks):
                raise ValueError
            approval_refs = []
            for sym in _symbols(part):
                record = part["results"].get(sym)
                if record is None:
                    continue
                if (not isinstance(record, dict) or (record.get("status"), record.get("decision")) not in
                        (("approved", "buy"), ("approved", "add"), ("rejected", "wait"), ("rejected", "pass"))):
                    raise ValueError
                # 老检查点缺少会议号时保留原有统计，不用同股最近一次批准冒充本批结果。
                rid = record.get("run_id")
                if record["status"] == "approved" and type(rid) is int and 0 < rid <= 2**53 - 1:
                    approval_refs.append(dict(symbol=sym, run_id=rid))
            counts, pending = _batch_counts(part)
            counts["pending"] = len(pending)
            row = dict(counts, day=day, screen_id=sid, pending_symbols=pending,
                       stopped=st["status"] == "exhausted", probe_402=st.get("probe_code") == 402)
            row["pending_kinds"] = _pending_kinds(part, pending, st)
            if account == "paper" and counts.get("no_position") and part.get("observation"):
                from . import observation
                observed = observation.public(part)
                if observed:
                    row["observation"] = observed
            started = part.get("started_at")
            # 仅原批次当天有效的起始时间可用于关联；缺失时仍保留批次统计。
            if (type(started) in (int, float) and now.timestamp() - 30 * 86400 <= started <= now.timestamp()
                    and market.datetime.fromtimestamp(started, market.CN_TZ).strftime("%Y%m%d") == day):
                row.update(started_at=started, approval_refs=approval_refs)
            items.append(row)
            seen.add(sid)
            for key in totals:
                totals[key] += counts[key]
            if len(items) == 5:
                break
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
            skipped += 1
    signals, coverage = llm_usage.close_402([x["day"] for x in items], now.timestamp())
    for item in items:
        item["system_402"] = sorted(signals[item["day"]])
    return dict(account=account, as_of=now.timestamp(), totals=totals, items=items,
                skipped=skipped, usage=coverage)


def recovery_status(monitor, account):
    """Snapshot only: no timer, quotes, model/SQL call, retries or notification on GET."""
    if account not in ("paper", "live"):
        raise ValueError("账户必须为 paper 或 live")
    now = market.now()
    day = now.strftime("%Y%m%d")
    alive = bool(monitor and monitor.is_alive() and not monitor.stop_flag.is_set())
    out = dict(account=account, day=day, interval_sec=RETRY_SECONDS, window="15:05–17:00",
               next_check_at=None, attempts=0, max_attempts=MAX_ATTEMPTS, probes=0,
               max_probes=MAX_PROBES, screen_id=None, pending_symbols=[], monitor_running=alive)
    def show(state, label):
        return dict(out, state=state, label=label)

    try:
        st = read_state(day)
        if st:
            cp = st["checkpoint"]
            order = cp.get("account_order", [])
            accounts = cp.get("accounts", {})
            if not isinstance(order, list) or not isinstance(accounts, dict):
                raise ValueError("invalid checkpoint")
            if order and account not in order:
                return show("not_in_batch", "本账户不在本次收盘批次内；历史错误不会自动入队。")
            part = accounts.get(account, {})
            picked, results = part.get("picked", []), part.get("results", {})
            sid = (part.get("screen") or {}).get("screen_id")
            out["screen_id"] = sid if type(sid) is int and sid > 0 else None
            if not isinstance(picked, list) or not isinstance(results, dict):
                raise ValueError("invalid account checkpoint")
            out.update(attempts=st["attempts"], probes=st["probes"])
            if "picked" in part:
                out["batch"], out["pending_symbols"] = _batch_counts(part)
                if st.get("probe_code") == 402 and out["pending_symbols"]:
                    out["probe_code"] = 402
            if st["status"] == "done" or part.get("complete") is True:
                return show("done", "本轮收盘任务已结束，不会重新提交历史错误。")
        else:
            try:
                with open(os.path.join(DATA_DIR, "daily_close.done"), encoding="utf-8") as f:
                    if f.read().strip() == day:
                        return show("legacy", "仅有旧版执行标记，无法确认每票结果；不会自动重复审核。")
            except FileNotFoundError:
                pass
        if st and st["status"] == "exhausted":
            if st.get("probe_code") == 402:
                return show("exhausted", "上次短测余额或额度不足（402），本轮已停止；充值后不会自动重跑历史审核。")
            return show("exhausted", "本轮自动恢复已停止，没有下一次探测。")
        if not os.path.isfile(config.CONFIG_PATH):
            return show("unknown", "没有可核验的服务器配置，未显示下次探测。")
        cfg = load_config()
        ai = cfg["ai"]
        if account not in ai.get("accounts", []):
            return show("paused", "本账户未授权自动审核。")
        if not cfg["screener"].get("auto_daily", True) or not ai.get("llm_enabled") or not ai.get("llm_api_key"):
            return show("paused", "自动选股或模型未启用，未安排自动探测。")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return show("unknown", "无法核验本日配置或收盘检查点，未显示下次探测。")
    if not alive:
        return show("paused", "监控线程未运行，未安排自动探测。")
    # An in-flight batch may finish after 17:00. A persisted 'running' on its own
    # is not proof of a worker (e.g. after restart). Never fetch prices on this read.
    if busy():
        return show("running", "收盘批次正在执行，只处理本轮任务，不代表正在重试每只历史出错股票。")
    if st and (st["attempts"] >= MAX_ATTEMPTS or st["probes"] >= MAX_PROBES):
        return show("exhausted", "本轮自动恢复次数已用完，没有下一次探测。")
    if (now.weekday() >= 5 or market._day_cache.get(day) is False
            or not 1505 <= now.hour * 100 + now.minute < 1700):
        return show("outside_window", "当前不在交易日收盘恢复窗口；没有针对历史错误的探测排程。")
    if not st or not st["attempts"]:
        return show("idle", "本日尚无需要恢复的收盘检查点，历史手动审核不会自动入队。")
    if st["next_retry"] >= now.replace(hour=17, minute=0, second=0, microsecond=0).timestamp():
        return show("outside_window", "下次间隔已超过本日截止时间，不再安排新探测。")
    if st.get("probe_code") == 402 or st.get("balance_pending") is True:
        interval = st.get("probe_interval")
        if type(interval) is int and RETRY_SECONDS <= interval <= 7200:
            out["interval_sec"] = interval
        if st.get("probe_code") != 402:
            if st["next_retry"] <= now.timestamp():
                return show("due", "本批此前曾报 402，已到复查时间，等待监控线程。")
            out["next_check_at"] = st["next_retry"]
            return show("waiting", "本批此前曾报 402，尚未确认模型恢复。按计划复查，短测成功后仅续审未完成项。")
        if st["next_retry"] <= now.timestamp():
            return show("due", "上次短测余额或额度不足（402），已到下次检查时间，等待监控线程。")
        out["next_check_at"] = st["next_retry"]
        return show("waiting", "上次短测余额或额度不足（402），充值后下次短测成功才续审未完成项。")
    if st["next_retry"] <= now.timestamp():
        return show("due", "已到本轮最早探测时间，等待监控线程检查；尚不代表模型恢复。")
    out["next_check_at"] = st["next_retry"]
    causes = out.get("batch", {}).get("causes", [])
    if "market" in causes:
        return show("waiting", "行情或日 K 获取失败；先复查行情，再短测模型，仅续审未完成项。")
    if "balance" in causes:
        return show("waiting", "委员会模型返回 402，余额或额度不足；短测成功后仅续审未完成项。")
    return show("waiting", "等待本轮恢复：先短测委员会模型，成功才继续未完成项。")


def poll(monitor, now, cfg):
    """只由 monitor 调度；不会调用交易决策或绕过既有委员会门禁。"""
    if not cfg["screener"].get("auto_daily", True) or not _window(now):
        return
    # 无工作时不能制造 busy，否则紧随其后的维护重启会一直被阻挡。
    try:
        st = read_state(now.strftime("%Y%m%d"))
        if st and (st["status"] in ("done", "exhausted") or now.timestamp() < st["next_retry"]):
            monitor.status["daily"] = st.get("message", "等待收盘恢复重试")
            return
        if not _plan_authorized(st, cfg) or (st and st["attempts"] and not llm.enabled()):
            monitor.status["daily"] = "收盘恢复暂停：未授权账户或内置模型已关闭"
            return
        if st is None:
            try:
                with open(os.path.join(DATA_DIR, "daily_close.done"), encoding="utf-8") as f:
                    legacy = f.read().strip() == now.strftime("%Y%m%d")
            except FileNotFoundError:
                legacy = False
            if legacy:
                monitor.status["daily"] = "旧版已执行标记：成功状态待核实，不自动重复审核；如有失败需人工确认补跑"
                return
    except (OSError, ValueError, TypeError):
        monitor.status["daily"] = "失败：收盘检查点异常，请检查日志；未丢弃记录或自动重跑"
        return
    if not _lock.acquire(blocking=False):
        return

    def go():
        try:
            # 锁文件可永久保留；进程退出自动释放，另一实例不得同时执行。
            with open(os.path.join(DATA_DIR, "daily_close.lock"), "a") as lockfile:
                try:
                    fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return
                _run(monitor, now)
        except Exception:
            log.exception("收盘检查点读写/调度失败；停止自动补跑")
            monitor.status["daily"] = "失败：收盘检查点异常，请检查日志；未丢弃记录或自动重跑"
        finally:
            _lock.release()
    try:
        threading.Thread(target=go, daemon=True, name="daily-close").start()
    except Exception:
        _lock.release()
        raise


def _run(monitor, now):
    # 获得跨进程锁后重读，不能使用调度前的旧快照。
    now = market.now()
    if not _window(now):
        return
    day = now.strftime("%Y%m%d")
    st = read_state(day)
    marker = os.path.join(DATA_DIR, "daily_close.done")
    if st is None:
        try:
            with open(marker, encoding="utf-8") as f:
                legacy_done = f.read().strip() == day
        except FileNotFoundError:
            legacy_done = False
        if legacy_done:
            monitor.status["daily"] = "旧版已执行标记：成功状态待核实，不自动重复审核；如有失败需人工确认补跑"
            return
        st = dict(version=1, day=day, status="retry_wait", attempts=0, probes=0,
                  next_retry=0, checkpoint={})
    if st["status"] in ("done", "exhausted"):
        monitor.status["daily"] = st.get("message", st["status"])
        return
    if now.timestamp() < st["next_retry"]:
        monitor.status["daily"] = st.get("message", "等待收盘恢复重试")
        return
    cfg = load_config()
    if not cfg["screener"].get("auto_daily", True) or not _plan_authorized(st, cfg):
        monitor.status["daily"] = "收盘流程暂停：未开启自动选股或未授权 AI 账户"
        return
    if st["attempts"] >= MAX_ATTEMPTS or st["probes"] >= MAX_PROBES:
        st.update(status="exhausted", message="失败：自动恢复已达次数上限，需人工检查；未标记完成")
        _save(st)
        monitor.status["daily"] = st["message"]
        notify.send("收盘自动恢复已停止", st["message"], kind="system")
        return

    def save():
        _save(st)

    def stop_recovery(message):
        # Persist terminal state before the single notification; later polls/restarts do not resend.
        st.update(status="exhausted", next_retry=0, message=message)
        save()
        monitor.status["daily"] = message
        notify.send("收盘自动恢复已停止", message, kind="system")

    def next_within_window(current, next_ts):
        cutoff = current.replace(hour=17, minute=0, second=0, microsecond=0)
        return current.strftime("%Y%m%d") == day and next_ts < cutoff.timestamp()

    def defer_check(reason):
        current = market.now()
        if st["probes"] < MAX_PROBES and _window(current):
            when = _schedule_check(st, current)
            if next_within_window(current, st["next_retry"]):
                monitor.status["daily"] = st["message"] = f"{reason}，{when} 起复查，未调用模型。"
                save()
                return
        stop_recovery(reason + "，已到恢复上限或截止时间，未调用模型。")

    summary_only = False
    if st["attempts"]:
        if not llm.enabled():
            monitor.status["daily"] = "收盘恢复暂停：内置模型已关闭或未配置"
            return
        # 兼容旧检查点。后续限流、网络或行情故障既不证明余额恢复，也不能当作新的 402。
        if st.pop("probe_code", None) == 402:
            st["balance_pending"] = True
        st.pop("probe_interval", None)
        try:
            summary_only = _restore_finished(st, cfg, now)
        except Exception as exc:
            # 无法区分已完成和待审时不能盲跑；复查故障也受原有次数和截止时间限制。
            log.warning("收盘结果核对失败: %s", type(exc).__name__)
            st.update(status="retry_wait", probes=st["probes"] + 1)
            defer_check("收盘结果核对失败")
            return
        now, cfg = market.now(), load_config()
        if now.strftime("%Y%m%d") != day or not _window(now):
            stop_recovery("结果核对结束时已超过当日窗口，未调用模型。")
            return
        if (not cfg["screener"].get("auto_daily", True) or not _plan_authorized(st, cfg)
                or not llm.enabled()):
            return

    if st["attempts"] and not summary_only:
        st.update(status="retry_wait", probes=st["probes"] + 1,
                  next_retry=now.timestamp() + RETRY_SECONDS,
                  message="等待恢复：检查行情和模型连接，未重跑委员会")
        save()                         # 请求之前计数，重启不能绕过限额
        # 复查和模型短测共享本轮预算；行情仍不可用时不发起任何模型请求。
        for sym in dict.fromkeys(_market_targets(st, cfg)):
            try:
                committee.required_market_data(sym)
            except committee.MarketDataUnavailable:
                defer_check("行情或日 K 仍不可用")
                return
            current, cfg = market.now(), load_config()
            if current.strftime("%Y%m%d") != day or not _window(current):
                stop_recovery("行情复查结束时已超过当日窗口，未调用模型。")
                return
            if (not cfg["screener"].get("auto_daily", True) or not _plan_authorized(st, cfg)
                    or not llm.enabled()):
                return
        probe = llm.test_connection(committee_only=True)
        if not probe.get("ok"):
            results = probe.get("results") or []
            # 不从错误文本猜测欠费，也不记录模型回复、URL 或密钥。
            balance = (len(results) == 1 and isinstance(results[0], dict)
                       and results[0].get("code") == 402)
            reason = ""
            if balance:
                st.update(probe_code=402, balance_pending=True)
                reason = "余额或额度不足（402）；"
            elif any("balance" in _batch_counts(part)[0]["causes"]
                     for account, part in st["checkpoint"].get("accounts", {}).items()
                     if account in cfg["ai"]["accounts"] and not part.get("complete")):
                # 首次短测也可能限流；只采信本批未完成标的的结构化故障，不读取错误文字。
                st["balance_pending"] = True
            if st["probes"] >= MAX_PROBES:
                stop_recovery("失败：" + reason + "委员会模型探测已达上限，未完成项保留，不再自动调用。")
                return
            current = market.now()
            when = _schedule_check(st, current)
            if not _window(current) or not next_within_window(current, st["next_retry"]):
                stop_recovery("失败：" + reason + "本日探测窗口已结束或下次探测将超时，未完成项保留。")
                return
            monitor.status["daily"] = st["message"] = (
                "恢复探测未通过：" + reason + when + " 起再短测，成功才续审，17:00 截止")
            save()
            return
        # 短探测期间也可能关开关/跨过截止时间。
        cfg = load_config()
        current = market.now()
        if current.strftime("%Y%m%d") != day or not _window(current):
            stop_recovery("探测结束时已超过当日窗口，不启动审核，未完成项保留。")
            return
        if (not cfg["screener"].get("auto_daily", True) or not _plan_authorized(st, cfg) or not llm.enabled()):
            return
    # 已短测成功或所有结论都已入库；新一轮故障不沿用本次探测状态。
    st.pop("balance_pending", None)
    st.update(status="running", attempts=st["attempts"] + 1,
              next_retry=now.timestamp() + RETRY_SECONDS, message="运行中：收盘流程（断点恢复）")
    save()
    monitor.status["daily"] = st["message"]
    try:
        result = daily.run_daily_close(checkpoint=st["checkpoint"], save_checkpoint=save)
        errors = _errors(result)
    except Exception as exc:
        log.exception("收盘流程未完成，保留检查点")
        errors = [type(exc).__name__]    # 不将异常中的URL/凭据写入通知
    if errors:
        causes = {kind for part in st["checkpoint"].get("accounts", {}).values()
                  for kind in part.get("summary", {}).get("failure_kinds", {}).values()}
        reason = ("模型余额或额度不足（402）" if "balance" in causes else
                  "行情或日 K 暂不可用" if "market" in causes else "收盘流程未完成")
        st.update(status="retry_wait", next_retry=market.now().timestamp() + RETRY_SECONDS,
                  message="失败：%s；10 分钟后复查，17:00 截止" % reason)
        if st["attempts"] >= MAX_ATTEMPTS:
            st.update(status="exhausted", message="失败：收盘恢复已达次数上限，需人工检查；未标记完成")
        elif st["probes"] >= MAX_PROBES:
            st.update(status="exhausted", next_retry=0, message="失败：最后一次短测后仍有未完成项，探测次数已用完。")
        elif not next_within_window(market.now(), st["next_retry"]):
            st.update(status="exhausted", next_retry=0, message="失败：下次恢复超过当日窗口，未完成项保留，不再自动调用")
        save()
        monitor.status["daily"] = st["message"]
        notify.send("收盘流程未完成", st["message"] + "。已完成的审核保留，不重复付费审核。", kind="system")
    else:
        st.update(status="done", message=_completed_message(result))
        save()                         # done JSON 是权威状态；旧标记仅兼容旧页面
        _write(marker, day)
        monitor.status["daily"] = st["message"]
        if st["attempts"] > 1:
            message = ("已从保存的审核结果补齐收盘汇总，本次未测试模型连接、未重新审核或交易。"
                       if summary_only else "模型连接恢复后，未完成的收盘审核已补齐；未触发交易。")
            if not result.get("reviewed"):
                message = st["message"] + "；未触发交易。"
            notify.send("收盘流程已恢复", message, kind="system")
