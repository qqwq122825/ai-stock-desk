"""策略日线回测：用历史日K逐日调用策略的 on_bar，信号从下一日开盘尝试撮合。

规则：
- 每只股票独立回测，初始资金 cash，买入信号满仓（position_pct）买入，卖出信号全部卖出
- 信号在第 i 天收盘产生 → 第 i+1 天开盘尝试成交（避免未来函数）
- 一手取整、A股费用（佣金/印花税/过户费）、T+1 天然满足
- 买入只尝试下一根；卖出受阻保留至首次可卖开盘或样本结束，不模拟盘中开板
- 秒级盘口策略（只有 on_tick）无法用日K回测

用法：python3 agent_cli.py backtest resonance 600036 000001 --days 500
"""
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite

import strategies as strat_pkg
from . import broker, indicators, market
from .config import load_config


def _limits(sym, bar, prev):
    """优先同口径的当日历史上下限，否则沿用项目板块模型；不拿当前名称回填历史 ST。"""
    if "limit_up" in bar or "limit_down" in bar:
        up, down = float(bar.get("limit_up") or 0), float(bar.get("limit_down") or 0)
        if not (0 < down < up and isfinite(up)):
            raise ValueError("日K涨跌停价不完整或无效")
        return up, down
    rate = Decimal(str(market.limit_pct(sym, bar.get("name", "")))) / 100
    tick = Decimal("0.001" if market.board(sym) == "etf" else "0.01")
    return tuple(float((Decimal(str(prev)) * factor).quantize(tick, rounding=ROUND_HALF_UP))
                 for factor in (1 + rate, 1 - rate))


def _pseudo_quote(sym, kl, i):
    b = kl[i]
    prev = kl[i - 1]["c"] if i > 0 else b["o"]
    vols = [x.get("v") or 0 for x in kl[max(0, i - 5):i]]
    vr = b["v"] / (sum(vols) / len(vols)) if vols and sum(vols) else 1.0
    lu, ld = _limits(sym, b, prev)
    return {"symbol": sym, "name": b.get("name") or sym, "price": b["c"], "prev_close": prev, "open": b["o"], "high": b["h"],
            "low": b["l"], "volume": b["v"] * 100, "amount": b["v"] * 100 * b["c"], "pct": (b["c"] / prev - 1) * 100,
            "change": b["c"] - prev, "vol_ratio": vr, "turnover": 0, "limit_up": lu, "limit_down": ld,
            "bids": [[b["c"], 0]] * 5, "asks": [[b["c"], 0]] * 5, "bid1": b["c"], "ask1": b["c"],
            "suspended": False, "time": b["t"].replace("-", "") + "150000", "fetched_at": 0}


def run_one(inst, sym, kl, cash=10000.0, position_pct=0.95, warmup=60, fees=None, *, strict=False):
    fees = fees or load_config()["fees"]
    sym = market.normalize(sym)
    cash0 = cash
    shares, cost = 0, 0.0
    trades, curve = [], []
    entry_i = None
    pending = None
    blocked_sells = 0
    if any(a["t"][:10] >= b["t"][:10] for a, b in zip(kl, kl[1:])):
        raise ValueError("日K日期必须严格递增，不能重复")
    for i in range(warmup, len(kl)):
        bar = kl[i]
        px = bar.get("o") or 0
        volume = bar.get("v") or 0
        if not isfinite(bar["c"]) or bar["c"] <= 0:
            raise ValueError("日K收盘价无效")
        # 日线无开盘盘口，仅用停牌标记、零量、开盘价缺失排除不可交易日。
        tradable = (not bar.get("suspended") and isfinite(volume) and volume > 0
                    and isfinite(px) and px > 0)
        q = _pseudo_quote(sym, kl, i) if tradable else None
        if pending:
            if pending["side"] == "buy":
                msg = pending["why"]
                pending = None  # 买入只尝试下一根，不追买
                if tradable and px < q["limit_up"]:
                    n = broker.round_buy_shares(sym, int(cash * position_pct / px))
                    if n > 0:
                        amt = px * n
                        fee = broker.calc_fees(sym, "buy", amt, fees)
                        if amt + fee <= cash:
                            cash -= amt + fee
                            shares, cost, entry_i = n, (amt + fee) / n, i
                            trades.append({"date": bar["t"], "side": "buy", "price": px, "shares": n, "fee": fee, "why": msg})
            elif not tradable or px <= q["limit_down"]:
                pending["blocked_opens"] += 1
                pending["last_blocked"] = "开盘跌停" if tradable else "停牌、无量或无有效开盘价"
                blocked_sells += 1
            else:
                amt = px * shares
                fee = broker.calc_fees(sym, "sell", amt, fees)
                cash += amt - fee
                pnl = (px - cost) * shares - fee
                trades.append({**pending, "date": bar["t"], "price": px, "shares": shares, "fee": fee,
                               "pnl": round(pnl, 2), "pnl_pct": round(pnl / (cost * shares) * 100, 2),
                               "hold_days": i - entry_i})
                shares, pending = 0, None
        # 收盘照常更新策略内部状态，但重复或反向信号不覆盖已在等待的卖出意向。
        if tradable:
            window = kl[:i + 1]
            try:
                sig = inst.on_bar(sym, q, window, indicators.summarize(window))
            except Exception:
                if strict:
                    raise
                sig = None
            for s in (sig if isinstance(sig, list) else [sig]):
                if not pending and s and s["side"] == ("sell" if shares else "buy"):
                    pending = {"side": s["side"], "why": s["message"], "signal_date": bar["t"],
                               "blocked_opens": 0}
        curve.append({"t": bar["t"], "equity": round(cash + shares * bar["c"], 2)})

    if not curve:
        return {"symbol": sym, "error": "K线数据不足"}
    final = curve[-1]["equity"]
    peak, mdd = 0, 0
    for p in curve:
        peak = max(peak, p["equity"])
        mdd = min(mdd, p["equity"] / peak - 1)
    sells = [t for t in trades if t["side"] == "sell"]
    wins = [t for t in sells if t["pnl"] > 0]
    bh = kl[-1]["c"] / kl[warmup]["c"] - 1
    return {
        "symbol": sym, "start": kl[warmup]["t"], "end": kl[-1]["t"], "days": len(curve),
        "return_pct": round((final / cash0 - 1) * 100, 2),
        "buy_hold_pct": round(bh * 100, 2),
        "excess_pct": round((final / cash0 - 1 - bh) * 100, 2),
        "max_drawdown_pct": round(mdd * 100, 2),
        "trades": len(sells), "win_rate_pct": round(len(wins) / len(sells) * 100, 1) if sells else None,
        "avg_pnl_pct": round(sum(t["pnl_pct"] for t in sells) / len(sells), 2) if sells else None,
        "avg_hold_days": round(sum(t["hold_days"] for t in sells) / len(sells), 1) if sells else None,
        "fees": round(sum(t["fee"] for t in trades), 2),
        "holding_at_end": shares > 0,
        "blocked_sells": blocked_sells,
        "pending_exit": pending if shares else None,
        "trade_log": trades[-20:],
        "curve": curve[:-1:max(1, len(curve) // 120)] + curve[-1:],
    }


def run(strategy, symbols, days=500, params=None, cash=10000.0, position_pct=0.95, kline_fn=None):
    classes = strat_pkg.discover()
    if strategy not in classes:
        raise ValueError("没有策略 %s，可选：%s" % (strategy, ", ".join(classes)))
    cls = classes[strategy]
    if cls.on_bar is strat_pkg.Strategy.on_bar or not cls.backtestable:
        raise ValueError("%s 依赖实时盘口/资金流/新闻或只发关注提醒，无法用历史日K回测" % strategy)
    kline_fn = kline_fn or (lambda s: market.get_kline(s, "day", days + 60))
    results = []
    for s in symbols:
        try:
            inst = cls(**(params or {}))
            results.append(run_one(inst, s, kline_fn(s), cash, position_pct))
        except Exception as e:
            results.append({"symbol": s, "error": str(e)})
    ok = [r for r in results if "error" not in r]
    summary = None
    if ok:
        n = len(ok)
        summary = {
            "strategy": strategy, "label": cls.label, "params": inst.p, "symbols": n,
            "avg_return_pct": round(sum(r["return_pct"] for r in ok) / n, 2),
            "avg_buy_hold_pct": round(sum(r["buy_hold_pct"] for r in ok) / n, 2),
            "avg_excess_pct": round(sum(r["excess_pct"] for r in ok) / n, 2),
            "avg_max_drawdown_pct": round(sum(r["max_drawdown_pct"] for r in ok) / n, 2),
            "blocked_sells": sum(r["blocked_sells"] for r in ok),
            "pending_exits": sum(r["pending_exit"] is not None for r in ok),
            "total_trades": sum(r["trades"] for r in ok),
            "beat_buy_hold": sum(1 for r in ok if r["excess_pct"] > 0),
        }
    return {"summary": summary, "results": results}


def compare_daily(symbol, days):
    """同一股票、同一批已收盘日线、同一费用表；不读取账户，也不采用自定义策略。"""
    from strategies.builtin import MACross, MACDCross, KDJSignal, Resonance

    sym = market.normalize(symbol)
    if days not in (60, 120, 250):
        raise ValueError("不支持的回测区间")
    warmup = 60
    now = market.now()
    today = now.date().isoformat()
    # 留一根余量排除盘中日线；与行情图的光标、盘中报价无关。
    bars = market.get_kline(sym, "day", days + warmup + 1)
    closed = [b for b in bars if b["t"] < today or (b["t"] == today and now.hour >= 15)]
    sample = closed[-(days + warmup):]
    available = max(0, len(sample) - warmup)
    base = {"symbol": sym, "requested": days, "days": available, "warmup": warmup}
    if available < 2:
        return dict(base, rows=[], state="insufficient")
    fees = load_config()["fees"]
    results = []
    for cls in (MACross, MACDCross, KDJSignal, Resonance):
        r = run_one(cls(), sym, sample, warmup=warmup, fees=fees, strict=True)
        results.append(dict(strategy=cls.name, **{k: r[k] for k in (
            "return_pct", "excess_pct", "max_drawdown_pct", "trades", "win_rate_pct",
            "fees", "holding_at_end", "blocked_sells", "pending_exit", "trade_log")}))
    return dict(base, state="ready", start=sample[warmup]["t"], end=sample[-1]["t"],
                buy_hold_pct=round((sample[-1]["c"] / sample[warmup]["c"] - 1) * 100, 2), rows=results)
