"""同一批日线对比内置策略，不访问账户或外部行情。"""
import math
from datetime import datetime, timedelta
from unittest.mock import patch

from test_core import Base, market
from core import backtest, db
from strategies import builtin
import app


class TestDailyCompare(Base):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 14, 14, 59, tzinfo=market.CN_TZ)
        self.kl = []
        for i in range(182):
            p = round(10 + math.sin(i / 3.0), 2)
            day = self.now.date() + timedelta(days=i - 180)
            self.kl.append(dict(t=day.isoformat(), o=p, c=p, h=p+.1, l=p-.1, v=1234))
        self.q = dict(symbol="sh600865", days="120")

    def compare(self, kl, dt=None):
        with patch.object(market, "now", return_value=dt or self.now), \
                patch.object(market, "get_kline", return_value=kl) as quotes, \
                patch.object(db, "run", side_effect=AssertionError("不应写账本")):
            result = app.api_compare_daily(self.q, {})
        quotes.assert_called_once_with("sh600865", "day", 181)
        return result

    def test_matching_real_engine_with_same_window(self):
        result = self.compare(self.kl)
        self.assertEqual((result["start"], result["end"]), (self.kl[60]["t"], self.kl[179]["t"]))
        self.assertEqual(len(result["rows"]), 4)
        for row, cls in zip(result["rows"], (builtin.MACross, builtin.MACDCross, builtin.KDJSignal, builtin.Resonance)):
            expected = backtest.run_one(cls(), "sh600865", self.kl[:180])
            self.assertEqual(row["strategy"], cls.name)
            self.assertEqual(result["buy_hold_pct"], expected["buy_hold_pct"])
            for key in row.keys() - {"strategy"}:
                self.assertEqual(row[key], expected[key])
        self.assertTrue(any(r["trades"] for r in result["rows"]))

    def test_at_close_excludes_future_and_trims_warmup(self):
        result = self.compare(self.kl, self.now.replace(hour=15, minute=0))
        self.assertEqual(result["days"], 120)
        self.assertEqual(result["end"], "2026-12-14")
        self.assertEqual(result["start"], self.kl[61]["t"])

    def test_short_history_not_zero_performance(self):
        for n in (0, 45, 60, 61):
            x = self.compare(self.kl[:n])
            self.assertEqual((x["state"], x["rows"]), ("insufficient", []))
            self.assertNotIn("buy_hold_pct", x)
        x = self.compare(self.kl[:95])
        self.assertEqual((x["requested"], x["days"]), (120, 35))

    def test_no_implicit_watchlist_or_custom_params(self):
        with patch.object(market, "get_kline") as quotes:
            for q in ({}, dict(symbol="600865"), dict(self.q, days="-1"), dict(self.q, days="9999")):
                with self.assertRaises(app.ApiError):
                    app.api_compare_daily(q, {})
            quotes.assert_not_called()
        before = self.compare(self.kl)
        self.q.update(account="live", strategy="my_strategy", params={"slow": 1})
        self.assertEqual(self.compare(self.kl), before)

    def test_failed_strategy_does_not_appear_as_zero_trades(self):
        with patch.object(builtin.MACross, "on_bar", side_effect=ValueError("测试故障")):
            with self.assertRaisesRegex(ValueError, "测试故障"):
                self.compare(self.kl)
