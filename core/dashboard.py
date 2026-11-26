"""大盘展示异步刷新；旧数据只供展示，绝不用于替代交易风控。"""
import threading
import time

from . import screener, operations

_lock = threading.Lock()
_state = {"running": False, "attempt": 0, "updated": 0, "value": None, "error": ""}


def regime():
    now = time.time()
    with _lock:
        due = now - max(_state["attempt"], _state["updated"]) >= (30 if _state["error"] else 120)
        start = not _state["running"] and due
        if start:
            _state.update(running=True, attempt=now)
        state = dict(_state)

    def refresh():
        try:
            value = screener.market_regime()
            warning = "" if value.get("index") else "指数K线缺失，大盘计算信息不完整；请检查行情源/代理"
            with _lock:
                _state.update(value=value, updated=time.time(), error=warning)
            if warning:
                operations.failure("market", OSError("指数K线缺失"))
            else:
                operations.success("market")
        except Exception as exc:
            operations.failure("market", exc)
            with _lock:
                _state["error"] = "行情接口获取失败，请检查行情源/代理（与模型额度无关）"
        finally:
            with _lock:
                _state["running"] = False
    if start:
        threading.Thread(target=refresh, daemon=True, name="dashboard-regime").start()
    value = state["value"]
    if value is None:
        last = screener.latest_candidates(1)
        value = dict(last["regime"], as_of=last["ts"]) if last and last.get("regime") else None
    meta = {"refreshing": state["running"], "stale": not state["updated"] or now-state["updated"] > 120,
            "display_error": state["error"]}
    if value is None:
        return dict(meta, error=state["error"] or "正在后台获取大盘行情，稍后自动更新")
    return dict(value, **meta)
