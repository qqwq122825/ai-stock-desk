"""固定交易日与休市日，禁止将旧快照拼接成新的日线。"""
from unittest.mock import patch

from test_core import Base, indicators, market, fake_quote, agent
import app


class DailyQuotes(Base):
    def setUp(self):
        super().setUp()
        self.friday = "2026-12-11"
        self.bars = [dict(t=self.friday, o=14.8, h=15.4, l=14.6, c=15.36, v=258830)]
        self.q = dict(fake_quote("600694", 15.36), time="20261211161445",
                      date=self.friday, volume=25883000)

    def test_no_phantom_day_in_stock_response_or_indicators(self):
        with patch.object(market, "get_kline", return_value=self.bars), \
                patch.object(market, "quotes_cached", return_value={"sh600694": self.q}), \
                patch.object(market, "today_str", return_value="2026-12-13"), \
                patch.object(agent, "read_ticks", return_value=[]):
            result = app.api_stock({"period": "day"}, {}, "sh600694")
        self.assertEqual(result["kline"], self.bars)
        self.assertEqual(len(result["ma5"]), 1)
        self.assertEqual(len(result["macd"]["hist"]), 1)
        self.assertEqual(result["quote"]["date"], self.friday)

    def test_no_quote_date_mismatch_zero_turnover_suspension_or_weekend(self):
        for change in [dict(date=""), dict(date="2026-12-10"), dict(time="20261210094000"),
                       dict(suspended=True), dict(volume=0)]:
            self.assertEqual(indicators.merge_live([], dict(self.q, **change), self.friday), [])
        self.assertEqual(indicators.merge_live([], dict(self.q, date="2026-12-13",
                                                       time="20261213103000"), "2026-12-13"), [])
        self.assertEqual(indicators.merge_live(self.bars, self.q, "2026-12-14"), self.bars)

    def test_current_real_quote_can_append_and_update_once_without_mutation(self):
        today = "2026-12-14"
        quote = dict(self.q, date=today, time="20261214102959", open=15.5, price=15.6, volume=22200)
        first = indicators.merge_live(self.bars, quote, today)
        updated = indicators.merge_live(first, dict(quote, price=15.8, volume=33300), today)
        self.assertEqual([x["t"] for x in updated], [self.friday, today])
        self.assertEqual((updated[-1]["c"], updated[-1]["v"]), (15.8, 333))
        self.assertEqual(first[-1]["c"], 15.6)
        self.assertEqual(len(self.bars), 1)
