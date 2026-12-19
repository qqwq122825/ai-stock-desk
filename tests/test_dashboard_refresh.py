"""离线回放周末、上游慢响应、快照缺页与恢复。"""
import json
import unittest
from unittest.mock import Mock, patch

from test_buy_cap_guard import fresh_module
from core import dashboard, market, screener


def close_record():
    return {"ts_epoch": market.datetime(2026, 12, 18, 15, 7, tzinfo=market.CN_TZ).timestamp(),
            "ts": "12-18 15:07", "regime": {
                "state": "弱势", "position_cap": 0, "as_of": "12-18 15:05",
                "index": dict(hs300=3900, ma20=3950, ma60=4000),
                "up": 2000, "down": 3000, "limit_up": 10, "limit_down": 12, "amount_yi": 10000}}


class TestDashboardRefresh(unittest.TestCase):
    def setUp(self):
        self.d = fresh_module(dashboard)
        self.s = fresh_module(screener)
        self.d.screener = self.s
        self.d.operations = Mock()
        self.s.latest_candidates = Mock(return_value=close_record())
        self.s.market_regime = Mock()
        self.d.threading = Mock()
        self.d.time = Mock()
        self.d.time.monotonic.return_value = 1000
        self.d.market = Mock(wraps=market, CN_TZ=market.CN_TZ, datetime=market.datetime)
        self.d.market.now.return_value = market.datetime(2026, 12, 19, 13, tzinfo=market.CN_TZ)

    def worker(self):
        return self.d.threading.Thread.call_args.kwargs["target"]()

    def test_weekend_uses_complete_friday_close_only_for_display(self):
        for day in (19, 20):
            self.d.market.now.return_value = self.d.market.now.return_value.replace(day=day)
            result = self.d.regime()
            self.assertEqual((result["source"], result["as_of"], result["screen_at"]),
                             ("closing_screen", "12-18 15:05", "12-18 15:07"))
            self.assertTrue(result["stale"])
            self.assertFalse(result["refreshing"] or result["display_error"])
        self.d.threading.Thread.assert_not_called()
        self.assertFalse(self.s._cache)
        self.assertIsNone(self.d._state["value"])
        self.assertEqual(self.s.latest_candidates.return_value, close_record())
        self.d.market.now.return_value = self.d.market.now.return_value.replace(day=21)
        self.assertTrue(self.d.regime()["refreshing"])

    def test_incomplete_or_older_data_does_not_skip_background_refresh(self):
        for override in (dict(index={}), dict(position_cap=True), dict(amount_yi=None),
                         dict(as_of="12-18 14:59"), dict(as_of="12-18 15:08"),
                         dict(risk_error="不完整"), dict(emotion_error="缺失"),
                         dict(style="momentum", emotion=dict(stage="退潮", position_cap=0, risk_error="过期"))):
            data = close_record()
            data["regime"].update(override)
            self.assertIsNone(self.d._weekend_close(data, self.d.market.now()))
        self.s.latest_candidates.return_value["ts_epoch"] -= 7 * 86400
        result = self.d.regime()
        self.assertTrue(result["stale"] and result["refreshing"])

    def test_slow_single_flight_cooldown_from_failure_and_recovery(self):
        self.s.latest_candidates.return_value = None
        self.s.market_regime.side_effect = [TimeoutError("PRIVATE"), close_record()["regime"]]
        self.d.regime()
        self.d.time.monotonic.return_value += 20
        self.assertIn("20 秒", self.d.regime()["error"])
        self.d.time.monotonic.return_value += 80
        self.assertIn("超时", self.d.regime()["display_error"])
        self.d.threading.Thread.assert_called_once()
        self.worker()
        self.d.operations.failure.assert_called_once()
        self.d.time.monotonic.return_value += 29
        result = self.d.regime()
        self.assertFalse(result["refreshing"])
        self.assertNotIn("PRIVATE", str(result))
        self.d.time.monotonic.return_value += 1
        self.assertTrue(self.d.regime()["refreshing"])
        self.worker()
        result = self.d.regime()
        self.assertFalse(result["stale"] or result["display_error"] or result["refreshing"])
        self.d.operations.success.assert_called_once_with("market")

    def test_deadline_stops_next_page_and_discards_late_result(self):
        mod = fresh_module(screener)
        mod.time = Mock()
        mod.time.monotonic.return_value = 1000

        def late(url, timeout):
            self.assertEqual(timeout, 2)
            mod.time.monotonic.return_value += 3
            return json.dumps({"data": {"total": 500, "diff": [{"f12": "600000"}]}})

        with patch.object(market, "_http_get", side_effect=late) as get:
            with self.assertRaises(TimeoutError):
                mod.market_regime(deadline=1002)
            get.assert_called_once()
            self.assertFalse(mod._cache)

    def test_empty_page_retried_within_existing_budget(self):
        mod = fresh_module(screener)
        payload = json.dumps({"data": {"total": 120, "diff": [{"f12": "600000"}]}})
        with patch.object(market, "_http_get", side_effect=[payload, '{"data":{"diff":[]}}', payload]) as get:
            self.assertEqual(len(mod._clist("x")), 2)
            self.assertEqual(get.call_count, 3)

    def test_missing_page_is_not_a_successful_snapshot(self):
        mod = fresh_module(screener)
        mod.time = Mock()
        responses = [json.dumps({"data": {"total": 120, "diff": [{"f12": "600000"}]}})]
        with patch.object(market, "_http_get", side_effect=responses + ['{"data":null}'] * mod.PAGE_TRIES) as get:
            with self.assertRaisesRegex(ValueError, "缺页"):
                mod.snapshot_all()
            self.assertEqual(get.call_count, 1 + mod.PAGE_TRIES)
            self.assertFalse(mod._cache)
