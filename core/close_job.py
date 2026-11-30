"""收盘任务的有界恢复：完成才记 done；检查点只包含选股及审核结果，不保存密钥。"""
import fcntl
import json
import logging
import math
import os
import threading

from . import daily, llm, market, notify
from .config import DATA_DIR, load_config

log = logging.getLogger("close_job")
RETRY_SECONDS = 600
MAX_ATTEMPTS = 3                    # 初次 + 最多两次实际恢复
MAX_PROBES = 6                      # 每次最多两个32-token短连接测试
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


def _errors(result):
    rows = [result] + list((result.get("accounts") or {}).values())
    return [str(x["error"]) for x in rows if x.get("error")] + [
        str(e) for x in rows for e in x.get("errors", [])]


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
        if not cfg["ai"].get("accounts") or (st and st["attempts"] and not llm.enabled()):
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
    if not cfg["screener"].get("auto_daily", True) or not cfg["ai"].get("accounts"):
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

    if st["attempts"]:
        if not llm.enabled():
            monitor.status["daily"] = "收盘恢复暂停：内置模型已关闭或未配置"
            return
        st.update(status="retry_wait", probes=st["probes"] + 1,
                  next_retry=now.timestamp() + RETRY_SECONDS,
                  message="等待恢复：先短测试模型连接，未重跑委员会")
        save()                         # 请求之前计数，重启不能绕过限额
        probe = llm.test_connection()
        if not probe.get("ok"):
            monitor.status["daily"] = st["message"] = "恢复探测未通过：10分钟后再试，17:00后不再自动发起"
            save()
            return
        # 短探测期间也可能关开关/跨过截止时间。
        cfg = load_config()
        current = market.now()
        if (current.strftime("%Y%m%d") != day or not _window(current)
                or not cfg["screener"].get("auto_daily", True) or not llm.enabled()):
            return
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
        st.update(status="retry_wait", next_retry=market.now().timestamp() + RETRY_SECONDS,
                  message="失败：收盘流程未完成；10分钟后短探测再恢复，17:00截止")
        if st["attempts"] >= MAX_ATTEMPTS:
            st.update(status="exhausted", message="失败：收盘恢复已达次数上限，需人工检查；未标记完成")
        save()
        monitor.status["daily"] = st["message"]
        notify.send("收盘流程未完成", st["message"] + "。已完成的审核保留，不重复付费审核。", kind="system")
    else:
        st.update(status="done", message="完成：收盘流程成功（审核结果已保存）")
        save()                         # done JSON 是权威状态；旧标记仅兼容旧页面
        _write(marker, day)
        monitor.status["daily"] = st["message"]
        if st["attempts"] > 1:
            notify.send("收盘流程已恢复", "模型连接恢复后，未完成的收盘审核已补齐；未触发交易。", kind="system")
