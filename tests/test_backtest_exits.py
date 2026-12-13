"""固定日线，验证回测开盘撮合；不请求行情、不触发交易。"""
from unittest.mock import patch

from test_core import Base
from core import backtest
from strategies import Strategy, Signal


def bars(*prices):
    return [dict(t="D%04d" % i, o=p, h=p, l=p, c=p, v=10000) for i, p in enumerate(prices)]


class Once(Strategy):
    def __init__(self, actions=("buy", "sell")):
        super().__init__()
        self.actions = actions
        self.quotes = []

    def on_bar(self, sym, quote, window, ind):
        i = len(self.quotes)
        self.quotes.append(quote)
        if i < len(self.actions):
            return Signal(self.actions[i], "signal-%d" % i)


class TestBacktestExits(Base):
    def replay(self, rows, symbol="600865", instance=None):
        return backtest.run_one(instance or Once(), symbol, rows, warmup=0)

    def test_first_sell_survives_repeats_and_opposite_signal(self):
        inst = Once(("buy", "sell", "sell", "buy"))
        r = self.replay(bars(10, 10, 9, 8.1, 8.45, 9), instance=inst)
        buy, sale = r["trade_log"]
        self.assertEqual((buy["date"], sale["date"], sale["price"]), ("D0001", "D0004", 8.45))
        self.assertEqual((sale["signal_date"], sale["why"]), ("D0001", "signal-1"))
        self.assertEqual((sale["blocked_opens"], r["blocked_sells"], sale["hold_days"]), (2, 2, 3))
        self.assertIsNone(r["pending_exit"])
        self.assertFalse(r["holding_at_end"])
        self.assertEqual(r["fees"], round(buy["fee"] + sale["fee"], 2))
        self.assertEqual(sale["pnl"], round(r["curve"][-1]["equity"] - 10000, 2))
        self.assertEqual(sale["pnl_pct"], round(100 * sale["pnl"] / (buy["shares"] * 10 + buy["fee"]), 2))

    def test_no_intraday_fill_or_forced_close(self):
        rows = bars(10, 10, 9)
        rows[-1].update(h=10.5, c=10.25)
        r = self.replay(rows)
        self.assertTrue(r["holding_at_end"])
        self.assertEqual(r["pending_exit"]["last_blocked"], "开盘跌停")
        self.assertEqual(r["trades"], 0)
        buy, = r["trade_log"]
        self.assertEqual(r["fees"], buy["fee"])
        self.assertEqual(r["curve"][-1]["equity"], 10000 + buy["shares"] * .25 - buy["fee"])

    def test_last_close_has_not_been_attempted(self):
        r = self.replay(bars(10, 10))
        self.assertEqual(r["pending_exit"]["blocked_opens"], 0)
        self.assertEqual(r["blocked_sells"], 0)

    def test_untradable_session(self):
        for change in (dict(v=0), dict(suspended=True), dict(o=0), dict(o=None)):
            rows = bars(10, 10, 10, 10.5)
            rows[2].update(change)
            inst = Once()
            r = self.replay(rows, instance=inst)
            self.assertEqual(len(inst.quotes), 3)
            self.assertEqual(r["blocked_sells"], 1)
            self.assertEqual(r["trade_log"][-1]["date"], "D0003")

    def test_buy_expires(self):
        for change in (dict(o=11, h=11), dict(v=0), dict(suspended=True)):
            rows = bars(10, 10, 10, 10)
            rows[1].update(change)
            r = self.replay(rows)
            self.assertEqual(r["trade_log"], [])
            self.assertIsNone(r["pending_exit"])

    def test_limits_match_quote_and_fill(self):
        for sym in ("300001", "688001", "bj830001"):
            inst = Once()
            sale = self.replay(bars(10, 10, 9), sym, inst)["trade_log"][-1]
            self.assertLess(inst.quotes[-1]["limit_down"], 9)
            self.assertEqual((sale["date"], sale["hold_days"]), ("D0002", 1))

    def test_bar_name_and_explicit_limits(self):
        rows = bars(10, 10, 9.5)
        rows[-1]["name"] = "ST样本"
        self.assertEqual(self.replay(rows)["blocked_sells"], 1)
        rows[-1].update(limit_down=9.1, limit_up=11)
        inst = Once()
        self.assertEqual(self.replay(rows, instance=inst)["trades"], 1)
        self.assertEqual(inst.quotes[-1]["limit_down"], 9.1)
        rows[-1].pop("limit_up")
        with self.assertRaisesRegex(ValueError, "涨跌停"):
            self.replay(rows)

    def test_price_tick(self):
        self.assertEqual(backtest._limits("600865", {}, 10.05), (11.06, 9.05))
        self.assertEqual(backtest._limits("510300", {}, 1.015), (1.117, .914))

    def test_daily_order(self):
        for end in ("2026-12-08 15:00", "2026-12-07"):
            rows = bars(10, 10, 10)
            rows[0]["t"], rows[1]["t"], rows[2]["t"] = "2026-12-07", "2026-12-08", end
            with self.assertRaisesRegex(ValueError, "日期"):
                self.replay(rows)

    def test_summary_and_symbol_isolation(self):
        with patch.object(backtest.strat_pkg, "discover", return_value={"once": Once}):
            r = backtest.run("once", ["600865", "300001"], kline_fn=lambda s: bars(*([10]*62 + [9])))
        self.assertEqual(r["summary"]["blocked_sells"], 1)
        self.assertEqual(r["summary"]["pending_exits"], 1)
        self.assertEqual(r["summary"]["total_trades"], 1)

    def test_last_equity_in_sampled_curve(self):
        r = self.replay(bars(*([10] * 240)))
        self.assertEqual(r["curve"][-1]["t"], r["end"])
