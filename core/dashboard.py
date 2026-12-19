"""大盘展示异步刷新；旧数据只供展示，绝不用于替代交易风控。"""
import threading
import time

from . import market, screener, operations

_lock = threading.Lock()
_state = {"running": False, "attempt": 0, "updated": 0, "value": None, "error": ""}
REFRESH_BUDGET = 90


def _weekend_close(last, now):
    """仅认可本周五收盘后形成的完整快照，不写入行情或风控缓存。"""
    if not isinstance(last, dict) or now.weekday() < 5:
        return None
    friday = (now - market.timedelta(days=now.weekday() - 4)).replace(hour=15, minute=0, second=0, microsecond=0)
    ts, value = last.get("ts_epoch"), last.get("regime")
    if (type(ts) not in (float, int) or not friday.timestamp() <= ts < friday.timestamp() + 9 * 3600
            or not isinstance(value, dict) or value.get("state") not in ("强势", "震荡", "弱势", "冰点")
            or value.get("risk_error") or value.get("error") or value.get("emotion_error")):
        return None
    idx, cap = value.get("index"), value.get("position_cap")
    if (not isinstance(idx, dict) or type(cap) not in (int, float) or not 0 <= cap <= 1
            or not all(type(idx.get(k)) in (int, float) and 0 < idx[k] < float("inf") for k in ("hs300", "ma20", "ma60"))
            or not all(type(value.get(k)) is int and value[k] >= 0 for k in ("up", "down", "limit_up", "limit_down", "amount_yi"))):
        return None
    if value.get("style") == "momentum":
        emo = value.get("emotion")
        if (not isinstance(emo, dict) or emo.get("risk_error") or emo.get("error") or not emo.get("stage")
                or type(emo.get("position_cap")) not in (int, float) or not cap <= emo["position_cap"] <= 1):
            return None
    screened = market.datetime.fromtimestamp(ts, market.CN_TZ).strftime("%m-%d %H:%M")
    as_of = value.get("as_of")
    try:
        computed = market.datetime.strptime(f"{friday.year}-{as_of}", "%Y-%m-%d %H:%M").replace(tzinfo=market.CN_TZ)
    except ValueError:
        return None
    if not friday.timestamp() <= computed.timestamp() <= ts:
        return None
    return dict(value, source="closing_screen", screen_at=screened, stale=True, refreshing=False, display_error="")


def regime():
    local = market.now()
    weekend = local.weekday() >= 5
    last = screener.latest_candidates(1) if weekend else None
    closing = _weekend_close(last, local)
    if closing:
        return closing

    now = time.monotonic()
    with _lock:
        previous = max(_state["attempt"], _state["updated"])
        due = not previous or now - previous >= (30 if _state["error"] else 120)
        start = not _state["running"] and due
        if start:
            _state.update(running=True, attempt=now)
        state = dict(_state)

    def refresh():
        try:
            value = screener.market_regime(deadline=now + REFRESH_BUDGET)
            warning = "" if value.get("index") else "指数K线缺失，大盘计算信息不完整；请检查行情源/代理"
            with _lock:
                _state.update(value=value, updated=time.monotonic(), error=warning)
            if warning:
                operations.failure("market", OSError("指数K线缺失"))
            else:
                operations.success("market")
        except Exception as exc:
            reason = "超时" if isinstance(exc, TimeoutError) else "失败"
            with _lock:
                _state["error"] = f"行情接口获取{reason}，请检查行情源/代理（与模型额度无关）"
            # 行情的 401/402/403 不是模型认证或额度错误。
            operations.failure("market", OSError() if getattr(exc, "code", None) in (401, 402, 403) else exc)
        finally:
            with _lock:
                # 冷却从结束计算，避免慢请求刚失败，下一次轮询就重启整批取数。
                _state.update(running=False, attempt=time.monotonic())
    if start:
        threading.Thread(target=refresh, daemon=True, name="dashboard-regime").start()
    value = state["value"]
    if value is None:
        if not weekend:
            last = screener.latest_candidates(1)
        if isinstance(last, dict) and isinstance(last.get("regime"), dict) and last["regime"]:
            value = dict(last["regime"], as_of=last["regime"].get("as_of") or last.get("ts"),
                         source="screen", screen_at=last.get("ts"))
    error = state["error"]
    elapsed = int(now - state["attempt"])
    if state["running"] and elapsed >= 15:
        error = ("行情刷新已超时，等待在途请求结束，不会重复发起" if elapsed >= REFRESH_BUDGET else
                 f"行情源响应较慢，已等待 {elapsed} 秒，正在等待完整快照")
    stale = bool(state["error"]) or not state["updated"] or now - state["updated"] >= 120
    meta = {"refreshing": state["running"], "stale": stale, "display_error": error}
    if value is None:
        return dict(meta, error=error or "正在后台获取大盘行情，稍后自动更新")
    return dict(value, **meta)
