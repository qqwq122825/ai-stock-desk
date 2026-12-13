"""只用临时库、虚拟时钟和模拟盘口，不联网或启动实盘服务。"""
from contextlib import ExitStack
from datetime import datetime, timedelta
from unittest.mock import patch
import socket
import time

from test_core import Base, broker, config, db, fake_quote, market
from core import engine, llm, plans, wakeup


class PaperPlanRecheck(Base):
    symbol = "sz000001"

    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.clock = datetime(2026, 12, 14, 10, 0, tzinfo=market.CN_TZ)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.fix(socket.socket, "connect", side_effect=AssertionError("offline"))
        self.fix(time, "time", side_effect=lambda: self.clock.timestamp())
        self.fix(market, "now", side_effect=lambda: self.clock)
        self.fix(llm, "enabled", return_value=False)
        self.wake = self.fix(wakeup, "trigger", return_value=False)
        self.live = self.fix(broker, "create_live_order", side_effect=AssertionError("no live orders"))
        self.monitor()
        broker.paper_execute(self.symbol, "buy", 200, quote=fake_quote(self.symbol, 10))
        self.clock += timedelta(days=1)

    def fix(self, obj, name, **kwargs):
        return self.stack.enter_context(patch.object(obj, name, **kwargs))

    def monitor(self):
        self.mon = engine.Monitor()
        self.fix(self.mon.rule_engine, "evaluate", return_value=[])
        self.fix(self.mon.strats, "run", return_value=[])
        self.fix(self.mon, "kline", return_value=[])

    def step(self, price=9.2, bid=9.19, **override):
        self.clock += timedelta(seconds=3)
        q = fake_quote(self.symbol, price, prev=10, bid1=bid)
        q.update(override)
        self.mon.evaluate(self.cfg, {self.symbol: q}, [], broker.get_positions(), [self.symbol])
        self.live.assert_not_called()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM orders")["n"], 0)
        return db.all("SELECT source, shares, price FROM trades WHERE side='sell'")

    def alerts(self):
        return db.all("SELECT type,action_result FROM alerts WHERE source='plan' ORDER BY id")

    def test_recheck_after_restart_new_signal_only(self):
        self.assertFalse(self.step(9, 0))
        self.assertFalse(self.step(9, 0))
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("无买盘", self.alerts()[0]["action_result"])
        active = plans.get_active("paper")[0]
        self.assertEqual(plans.brief(active)["triggered_today"], ["stop_loss"])
        self.monitor()
        self.assertFalse(self.step(9.8, 9.79))  # 已恢复至止损线上，不补单
        self.assertFalse(self.step(suspended=True))
        self.assertFalse(self.step(9, 0))
        self.assertEqual(self.step(), [{"source": "plan", "shares": 200, "price": 9.19}])
        self.assertEqual(len(self.step()), 1)
        self.assertEqual(len(self.alerts()), 2)
        self.assertIn("已自动卖出", self.alerts()[1]["action_result"])
        self.wake.assert_called_once()
        self.assertEqual(plans.get_active("paper"), [])

    def test_t1_then_next_day(self):
        self.clock -= timedelta(days=1)
        self.assertFalse(self.step(9, 0))
        self.assertFalse(self.step())
        self.assertIn("T+1", self.alerts()[0]["action_result"])
        self.clock += timedelta(days=1)
        self.assertEqual(len(self.step()), 1)

    def test_recheck_uses_updated_sellable_not_previous_quantity(self):
        self.step(9, 0)
        broker.paper_execute(self.symbol, "sell", 100, quote=fake_quote(self.symbol, 9.4))
        self.assertEqual([(r["source"], r["shares"]) for r in self.step()],
                         [("manual", 100), ("plan", 100)])

    def test_recheck_uses_updated_plan_and_current_position(self):
        self.step(9, 0)
        plans.update("paper", self.symbol, {"stop_loss": 9.6})
        self.assertEqual(len(self.step(9.5, 9.49)), 1)

    def test_stale_mismatched_or_invalid_quote_no_execution(self):
        self.step(9, 0)
        for bad in ({"date": "2026-12-14"}, {"time": "20261215095900"}, {"time": "20261215113000"},
                    {"time": ""}, {"bid1": float("nan")}, {"symbol": "sh600001"}, {"price": 0}):
            self.assertFalse(self.step(**bad))
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(len(self.step()), 1)

    def test_expired_during_evaluation_is_rechecked(self):
        evaluate = plans.check_all

        def slow(*args, **kwargs):
            hits = evaluate(*args, **kwargs)
            self.clock += timedelta(seconds=25)
            return hits

        with patch.object(plans, "check_all", side_effect=slow):
            self.assertFalse(self.step())
        self.assertFalse(self.step(9.8, 9.79))
        self.assertEqual(len(self.step()), 1)

    def test_market_closed_before_execution(self):
        with patch.object(market, "is_market_open", return_value=False):
            self.assertFalse(self.step())
        self.assertEqual(len(self.step()), 1)

    def test_tick_does_not_fetch_second_quote_or_sell_outside_session(self):
        self.cfg["ai"]["llm_interval_min"] = 0
        self.cfg["monitor"]["record_ticks"] = False
        self.fix(self.mon, "check_news", return_value=None)
        self.fix(self.mon, "check_entry_watch", return_value=None)
        self.fix(market, "get_quote", side_effect=AssertionError("do not use another snapshot"))
        self.mon._last_equity = self.clock.timestamp()
        for opened, bid, count in [(True, 0, 0), (False, 9.19, 0), (True, 9.19, 1), (True, 9.18, 1)]:
            self.clock += timedelta(seconds=3)
            q = fake_quote(self.symbol, 9.2, bid1=bid)
            with patch.object(market, "get_quotes", return_value={self.symbol: q}):
                self.mon.tick(self.cfg, opened)
            self.assertEqual(db.one("SELECT COUNT(*) n FROM trades WHERE side='sell'")["n"], count)
        self.live.assert_not_called()

    def test_disabled_does_not_sell(self):
        self.step(9, 0)
        self.cfg["plans"]["auto_stop_loss_paper"] = False
        self.assertFalse(self.step())
        self.assertEqual(len(self.alerts()), 1)

    def test_no_retry_after_unknown_execution_result(self):
        self.step(9, 0)
        with patch.object(broker, "paper_execute", side_effect=RuntimeError("unknown")) as execute:
            self.assertFalse(self.step())
            self.assertFalse(self.step())
            execute.assert_called_once()
        self.assertFalse(self.step())
        self.assertIn("失败", self.alerts()[-1]["action_result"])

    def test_multiple_momentum_exits_coalesce(self):
        db.run("UPDATE plans SET style='momentum',trailing_pct=3 WHERE account='paper'")
        db.run("UPDATE positions SET peak_price=11 WHERE account='paper'")
        self.assertFalse(self.step(9, 0))
        self.assertFalse(self.step(9, 0))
        self.assertEqual(len(self.step()), 1)
        self.assertEqual(len([a for a in self.alerts() if "已自动卖出" in a["action_result"]]), 1)

    def test_live_plan_not_eligible_for_paper_recheck(self):
        p = dict(plans.get_active("paper")[0], account="live")
        pos = dict(broker.get_positions("paper")[0], account="live")
        with patch.object(plans, "get_active", return_value=[p]), patch.object(db, "run"):
            for bid, expected in [(0, 1), (9.19, 0)]:
                hits = plans.check_all({self.symbol: fake_quote(self.symbol, 9.2, bid1=bid)},
                                       positions=[pos], paper_auto=True)
                self.assertEqual(len(hits), expected)
        self.assertNotIn("_paper_wait", p["checks"])
        self.live.assert_not_called()
