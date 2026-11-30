"""先检查决策输入的结构，再让原有的决策、授权及风控流程处理它。无 I/O。"""
import math
import re

from .model_errors import ModelOutputError


def _invalid(field):
    # field 只由本模块的常量构成，不带回复原文。
    raise ModelOutputError("决策字段格式不正确：" + field) from None


def _rows(obj, field):
    value = obj.get(field, [])
    if value is None:
        return []
    if not isinstance(value, list):
        _invalid(field)
    return value


def _number(v, field, integer=False):
    if type(v) not in (int, float, str):
        _invalid(field)
    try:
        if integer:
            if type(v) is float and not v.is_integer():
                raise ValueError
            if isinstance(v, str) and not re.fullmatch(r"[+-]?[0-9]+", v.strip()):
                raise ValueError
            if not -(2 ** 63) <= int(v) < 2 ** 63:
                raise ValueError
        elif not math.isfinite(float(v)):
            raise ValueError
    except (OverflowError, ValueError):
        _invalid(field)


def _fields(row, names, integer=False):
    for k in names:
        if row.get(k) is not None:
            _number(row[k], k, integer)


def _objects(obj, key):
    for item in _rows(obj, key):
        if not isinstance(item, dict):
            _invalid(key)
        yield item


def validate_decision(dec):
    """不修改输入；有效数字以原值送入原有计算。不能为对象或数组猜交易参数。"""
    if not isinstance(dec, dict):
        _invalid("decision")
    for k in ("agent", "trigger", "market_view"):
        if k in dec and not isinstance(dec[k], str):
            _invalid(k)
    for rid in _rows(dec, "rules_remove"):
        _number(rid, "rules_remove", integer=True)
        if int(rid) <= 0:
            _invalid("rules_remove")
    for a in _objects(dec, "actions"):
        side = a.get("action")
        if not isinstance(side, str) or side.lower() not in ("buy", "sell", "hold"):
            _invalid("actions.action")
        if side.lower() != "hold" and not isinstance(a.get("symbol"), str):
            _invalid("actions.symbol")
        if "accounts" in a and (not isinstance(a["accounts"], list) or not a["accounts"]
                                or not all(x in ("paper", "live") for x in a["accounts"])):
            _invalid("actions.accounts")
        if "confidence" in a and a["confidence"] is None:
            _invalid("confidence")
        _fields(a, ("confidence", "position_pct", "amount", "stop_loss", "limit_price"))
        _fields(a, ("shares",), integer=True)
        if "reason" in a and not isinstance(a["reason"], str):
            _invalid("actions.reason")
    for w in _rows(dec, "watchlist_add"):
        if not isinstance(w, str) and not (isinstance(w, dict) and isinstance(w.get("symbol"), str)):
            _invalid("watchlist_add")
    if any(not isinstance(s, str) for s in _rows(dec, "watchlist_remove")):
        _invalid("watchlist_remove")
    for rule in _objects(dec, "rules_add"):
        if not all(isinstance(rule.get(k), str) for k in ("symbol", "type")):
            _invalid("rules_add")
        if "cooldown_min" in rule:
            _number(rule["cooldown_min"], "cooldown_min", integer=True)
        params = rule.get("params", {})
        if not isinstance(params, dict):
            _invalid("rules_add.params")
        # params 直接存入规则供监控线程用，不让对象/字符串流入算术与比较。
        for k in ("price", "pct", "value", "lots", "minutes", "period", "days"):
            if k in params:
                if type(params[k]) not in (int, float):
                    _invalid("rules_add.params." + k)
                _number(params[k], k, k in ("period", "days"))
                if k in ("period", "days") and type(params[k]) is not int:
                    _invalid("rules_add.params." + k)
    for plan in _objects(dec, "plans"):
        if not isinstance(plan.get("symbol"), str):
            _invalid("plans.symbol")
        _fields(plan, ("stop_loss", "target", "trailing_pct"))
        _fields(plan, ("max_hold_days",), integer=True)
        for inv in _objects(plan, "invalidation"):
            _fields(inv, ("price",))
            _fields(inv, ("days", "ma"), integer=True)
