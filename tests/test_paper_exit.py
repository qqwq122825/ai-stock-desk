"""自动卖出：临时库、固定时钟、模拟盘口，不访问网络，不发实盘单。"""
from contextlib import ExitStack
from datetime import datetime, timedelta
import socket
import time
from unittest.mock import patch

from test_core import Base, PRICES, agent, broker, config, db, fake_quote, market, rules
from core import engine, llm, plans, wakeup


class PaperExit(Base):
    sym = "sz000001"

    def setUp(self):
        super().setUp()
        self.clock = datetime(2026, 12, 14, 10, tzinfo=market.CN_TZ)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.fix(time, "time", side_effect=lambda: self.clock.timestamp())
        self.fix(market, "now", side_effect=lambda: self.clock)
        self.fix(socket.socket, "connect", side_effect=AssertionError("offline only"))
        self.fix(llm, "enabled", return_value=False)
        self.wake = self.fix(wakeup, "trigger", return_value=False)
        self.live = self.fix(broker, "create_live_order", side_effect=AssertionError("no live"))
        self.cfg = config.load_config()
        self.mon = engine.Monitor()
        self.fix(self.mon.strats, "run", return_value=[])
        self.fix(self.mon, "kline", return_value=[])
        db.run("UPDATE rules SET enabled=0")
        self.rid = rules.add_rule("*POS", "stop_loss", {"pct": -5}, "auto_sell", cooldown_min=30)
        broker.paper_execute(self.sym, "buy", 400, quote=fake_quote(self.sym))
        self.clock += timedelta(days=1)

    def fix(self, obj, name, **kw):
        return self.stack.enter_context(patch.object(obj, name, **kw))

    def quote(self, price=9.3, bid=9.29, age=0, **overrides):
        q = fake_quote(self.sym, price, prev=10, bid1=bid)
        q["time"] = (self.clock - timedelta(seconds=age)).strftime("%Y%m%d%H%M%S")
        q.update(overrides)
        PRICES[self.sym] = q
        return q

    def sale(self, **terms):
        act = dict(symbol=self.sym, action="sell", accounts=["paper"], confidence=.95, **terms)
        return agent.apply_decision({"actions": [act]})["actions"][0]

    def fills(self):
        return [(r["source"], r["shares"], r["price"]) for r in db.all(
            "SELECT * FROM trades WHERE side='sell' ORDER BY id")]

    def step(self, **kw):
        self.clock += timedelta(seconds=3)
        self.mon.evaluate(self.cfg, {self.sym: self.quote(**kw)}, [], broker.get_positions(), [self.sym])

    def signal(self):
        return self.mon.rule_engine.evaluate({self.sym: self.quote()}, [], broker.get_positions(),
                                             lambda s: [], lambda s: [])[0]

    def test_restored_bid_once_after_monitor_recreation(self):
        self.fix(plans, "check_all", return_value=[])
        self.step(price=9, bid=0)
        self.step(price=9, bid=0)
        self.assertFalse(self.fills())
        self.mon.rule_engine = rules.RuleEngine()
        self.step()
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])
        self.assertEqual(self.wake.call_count, 1)
        self.assertEqual(len(db.all("SELECT id FROM alerts WHERE rule_id=?", (self.rid,))), 2)
        self.live.assert_not_called()

    def test_t1_rechecks_next_day(self):
        self.fix(plans, "check_all", return_value=[])
        self.clock -= timedelta(days=1)
        self.step()
        self.assertFalse(self.fills())
        self.clock += timedelta(days=1)
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])

    def test_partial_manual_sale_during_wait(self):
        self.step(price=9, bid=0)
        broker.paper_execute(self.sym, "sell", 100, quote=self.quote(9.8, 9.79))
        self.step()
        self.assertEqual(self.fills(), [("manual", 100, 9.79), ("rule", 300, 9.29)])

    def test_only_locked_remainder_rechecked_after_confirmed_partial_fill(self):
        self.fix(plans, "check_all", return_value=[])
        broker.paper_execute(self.sym, "buy", 100, quote=fake_quote(self.sym))
        self.step()
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])
        self.clock += timedelta(days=1)
        self.step(price=9.4, bid=9.39)
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29), ("rule", 100, 9.39)])
        self.assertEqual(self.wake.call_count, 1)

    def test_rebound_cancels_wait(self):
        self.step(price=9, bid=0)
        self.step(price=10, bid=9.99)
        self.assertFalse(self.fills())
        state = db.jloads(db.one("SELECT state FROM rules WHERE id=?", (self.rid,))["state"], {})
        self.assertFalse(state["paper:" + self.sym].get("paper_wait"))

    def test_disabled_rule_never_sells(self):
        alert = self.signal()
        db.run("UPDATE rules SET enabled=0 WHERE id=?", (self.rid,))
        self.assertIn("停用", rules.run_action(alert))
        self.assertFalse(self.fills())

    def test_new_position_does_not_inherit_wait(self):
        self.fix(plans, "check_all", return_value=[])
        self.step(price=9, bid=0)
        broker.paper_execute(self.sym, "sell", 400, quote=self.quote())
        broker.paper_execute(self.sym, "buy", 100, quote=self.quote(9.2, 9.19))
        self.clock += timedelta(days=1)
        self.step()
        self.assertEqual(self.fills(), [("manual", 400, 9.29)])

    def test_stale_and_wrong_symbol_cannot_trigger(self):
        self.step(age=21)
        self.step(symbol="sh600000")
        self.assertFalse(self.fills())
        self.assertFalse(db.all("SELECT id FROM alerts WHERE rule_id=?", (self.rid,)))
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])

    def test_delayed_quote_rechecked_before_rule_submission(self):
        alert = self.signal()
        self.clock += timedelta(seconds=21)
        self.assertIn("过期", rules.run_action(alert))
        self.assertFalse(self.fills())
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])

    def test_one_snapshot_and_one_attempt(self):
        alert = self.signal()
        with patch.object(market, "get_quote", side_effect=AssertionError("must not refetch")):
            rules.run_action(alert)
            self.assertIn("失效", rules.run_action(alert))
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])

    def test_no_duplicate_after_uncertain_submission(self):
        rules.add_rule("*POS", "stop_loss", {"pct": -4}, "auto_sell", cooldown_min=0)
        with patch.object(broker, "paper_execute", side_effect=TimeoutError("unknown")) as submit:
            self.step(price=9.2, bid=9.19)
            submit.assert_called_once()
            self.assertEqual(submit.call_args.kwargs["source"], "rule")
            self.mon.rule_engine = rules.RuleEngine()
            with patch.object(plans, "check_all", return_value=[]):
                self.step(price=9.2, bid=9.19)
            submit.assert_called_once()

    def test_ai_invalid_size_not_all(self):
        self.quote()
        for terms in [{}, {"shares": 0}, {"position_pct": 0}, {"position_pct": 1.5},
                      {"amount": 500}, {"shares": 200, "position_pct": .01}]:
            with self.subTest(terms=terms):
                self.assertEqual(self.sale(**terms)["status"], "rejected")
        self.assertFalse(self.fills())

    def test_ai_size_min_and_explicit_exit(self):
        self.quote()
        self.sale(shares=400, position_pct=.5)
        self.sale(position_pct=1)
        self.assertEqual(self.fills(), [("ai", 200, 9.29), ("ai", 200, 9.29)])

    def test_ai_bad_quote(self):
        for bad in [{"age": 21}, {"age": -1}, {"bid": 0}, {"suspended": True},
                    {"symbol": "sh600000"}, {"date": "2026-12-14"}]:
            with self.subTest(bad=bad):
                self.quote(**bad)
                self.assertEqual(self.sale(shares=100)["status"], "rejected")
        self.assertFalse(self.fills())

    def test_ai_limit_includes_slippage(self):
        self.quote()
        old = config.load_config()["paper"]["slippage_pct"]
        self.addCleanup(config.save_config, {"paper": {"slippage_pct": old}})
        config.save_config({"paper": {"slippage_pct": .001}})
        for terms in [{"limit_price": 9.29}, {"price_type": "limit"}, {"limit_price": 0},
                      {"price_type": "unknown"}]:
            self.assertEqual(self.sale(shares=100, **terms)["status"], "rejected")
        self.sale(shares=100, limit_price="9.28")
        self.assertEqual(self.fills(), [("ai", 100, 9.281)])

    def test_no_automatic_fill_outside_session(self):
        self.quote()
        with patch.object(market, "is_market_open", return_value=False):
            self.assertEqual(self.sale(shares=100)["status"], "rejected")
            self.step()
            self.assertFalse(self.fills())
        self.step()
        self.assertEqual(self.fills(), [("rule", 400, 9.29)])

    def test_ai_rechecks_after_sizing(self):
        self.quote()
        orig = agent.size_and_check
        def delay(*args, **kw):
            self.clock += timedelta(seconds=21)
            return orig(*args, **kw)
        with patch.object(agent, "size_and_check", side_effect=delay):
            self.assertEqual(self.sale(shares=100)["status"], "rejected")
        self.assertFalse(self.fills())

    def test_live_rule_still_pending_only(self):
        pos = dict(broker.get_positions("paper")[0], account="live")
        alert = self.mon.rule_engine.evaluate({self.sym: self.quote()}, [], [pos], lambda s: [], lambda s: [])[0]
        self.live.side_effect = None
        self.live.return_value = {"id": 99}
        self.assertIn("待确认", rules.run_action(alert))
        self.live.assert_called_once()
        self.assertFalse(self.fills())
