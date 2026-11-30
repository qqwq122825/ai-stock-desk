"""买入仓位必须可证实；离线行情、临时测试账户，不触发模型或外部服务。"""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from test_core import Base, config, db
from core import agent, broker, emotion, screener


def fresh_module(mod):
    # test_core 在模块级换掉部分行情函数；测试真正实现，不覆盖共享的模块或全局替身。
    spec = importlib.util.spec_from_file_location("core._fixture_" + Path(mod.__file__).stem, mod.__file__)
    isolated = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(isolated)
    return isolated


class TestBuyCapGuard(Base):
    def buy(self):
        return agent.apply_decision({"actions": [{"action": "buy", "symbol": "sz000001",
                                      "shares": 100, "confidence": 1, "accounts": ["paper"]}]})["actions"][0]

    def test_outage_blocks_buys_not_sells(self):
        with patch.object(screener, "position_cap", side_effect=TimeoutError("fixture")) as cap:
            result = self.buy()
            self.assertEqual(result["status"], "rejected")
            self.assertIn("仓位上限不可用", result["error"])
            self.assertFalse(db.all("SELECT id FROM trades"))
            self.assertFalse(db.all("SELECT id FROM orders"))
            self.assertEqual(cap.call_count, 1)
            broker.paper_execute("sz000001", "buy", 100)
            db.run("UPDATE positions SET today_bought=0,last_buy_date='20000101' WHERE account='paper'")
            result = agent.apply_decision({"actions": [{"action": "sell", "symbol": "sz000001",
                                            "shares": 100, "confidence": 1, "accounts": ["paper"]}]})["actions"][0]
            self.assertEqual(result["status"], "filled")
            self.assertEqual(cap.call_count, 1)

    def test_invalid_caps_not_accepted_as_unlimited(self):
        for bad in (None, True, -0.1, 2, float("nan"), float("inf")):
            with self.subTest(cap=bad), patch.object(screener, "position_cap", return_value={"cap": bad}):
                self.assertEqual(self.buy()["status"], "rejected")

    def test_zero_committee_cap(self):
        import time
        config.save_config({"committee": {"required_for_buy": True}})
        db.run("INSERT INTO committee_runs(ts,finished_at,symbol,account,status,decision,final) "
               "VALUES(?,?,?,?,?,?,?)", (time.time(), time.time(), "sz000001", "paper", "approved",
                                         "buy", '{"position_pct":0}'))
        result = self.buy()
        self.assertEqual(result["status"], "rejected")
        self.assertIn("0%", result["error"])
        self.assertFalse(db.all("SELECT id FROM trades"))


class TestCapData(unittest.TestCase):
    def test_invalid_emotion_does_not_revert_to_market(self):
        reg = {"state": "强势", "position_cap": 0.8}
        for bad in ({"error": "未取到"}, {"stage": "修复", "risk_error": "过期", "position_cap": .5},
                    {"stage": "升温"}, {"stage": "修复", "position_cap": True},
                    {"stage": "修复", "position_cap": float("nan")}):
            with self.subTest(record=bad), patch.object(screener, "market_regime", return_value=reg), \
                 patch.object(screener, "account_style", return_value="momentum"), \
                 patch.object(emotion, "sentiment", return_value=bad):
                with self.assertRaises(ValueError):
                    screener.position_cap("paper")

    def test_empty_snapshot_and_incomplete_index_are_not_tradable_regime(self):
        mod = fresh_module(screener)
        with patch.object(mod, "snapshot_all", return_value={"stocks": []}):
            with self.assertRaisesRegex(ValueError, "有效行情"):
                mod.market_regime()
        stock = dict(symbol="sz000001", name="样本", price=10, pct=2, amount=1e9)
        from core import global_market
        with patch.object(mod, "snapshot_all", return_value={"stocks": [stock]}), \
             patch.object(mod.market, "get_kline", return_value=[]), \
             patch.object(global_market, "regime_adjust", return_value=(0, None)), \
             patch.object(global_market, "overnight", return_value=None), \
             patch.object(mod, "load_config", return_value=config.DEFAULTS):
            value = mod.market_regime()
            self.assertEqual(value["position_cap"], 0)
            self.assertIn("沪深300", value["risk_error"])
            with self.assertRaises(ValueError):
                mod.position_cap("paper")

    def test_intraday_pool_error_not_same_as_zero_movers(self):
        base = {"stage": "修复", "position_cap": .5}
        with patch.object(emotion, "_prev_trade_date", return_value="20261127"), \
             patch.object(emotion, "_closing", return_value=base):
            with patch.object(emotion, "pool", side_effect=TimeoutError("fixture")):
                failed = emotion._intraday("20261130", 1002)
                self.assertEqual(failed["position_cap"], .5)  # 昨收展示值保留，风险标记阻止实际开仓。
                self.assertIn("risk_error", failed)
            with patch.object(emotion, "pool", return_value=[]):
                zero = emotion._intraday("20261130", 1002)
                self.assertNotIn("risk_error", zero)
                self.assertEqual(zero["position_cap"], .5)

    def test_empty_list_vs_missing_market_open_payload(self):
        mod = fresh_module(emotion)
        today = mod.market.now().strftime("%Y%m%d")
        with patch.object(mod.market, "is_market_open", return_value=True), \
             patch.object(mod.market, "_http_get", side_effect=['{"data":null}', '{"data":{"pool":[]}}']):
            with self.assertRaisesRegex(ValueError, "当日情绪池"):
                mod.pool("zt", today)
            self.assertEqual(mod.pool("zt", today), [])
