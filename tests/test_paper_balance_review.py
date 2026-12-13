"""模拟盘开仓审核额度中断：临时库、脚本模型，不触发真实请求。"""
import json
import socket
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from test_core import Base, PRICES, agent, broker, config, db, fake_quote, market
import test_core
from core import committee, llm, operations


class Inline:
    def __init__(self, target, **kw):
        self.target = target

    def start(self):
        self.target()

    def is_alive(self):
        return False


class BalanceError(Exception):
    code = 402


class PaperBalanceReview(Base):
    sym = "sz000001"
    timer = "内置定时(10分钟)"

    def mock(self, obj, attr, **options):
        ctx = patch.object(obj, attr, **options)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 14, 10, tzinfo=market.CN_TZ)
        self.mock(time, "time", side_effect=lambda: self.now.timestamp())
        self.mock(market, "now", side_effect=lambda: self.now)
        self.mock(socket.socket, "connect", side_effect=AssertionError("no network"))
        self.mock(llm, "enabled", return_value=True)
        self.mock(llm, "_last_call", new={})
        self.mock(llm, "chat", side_effect=self.chat)
        self.mock(operations, "_state", new={})
        self.mock(operations, "_sent", new={})
        for mod in (committee, operations, llm):
            self.mock(mod, "threading", new=SimpleNamespace(Thread=Inline))
        self.mock(committee, "_running", new={})
        self.mock(committee, "PROGRESS", new={})
        self.live = self.mock(broker, "create_live_order", side_effect=AssertionError("no live orders"))
        self.calls, self.hints = [], []
        self.fail, self.veto = "technical", False
        self.action = dict(action="buy", accounts=["paper"], symbol=self.sym, confidence=.95, shares=100)
        config.save_config({"ai": {"llm_interval_min": 10},
                            "committee": {"required_for_buy": True, "auto_run_builtin": True}})
        db.run("INSERT OR REPLACE INTO watchlist VALUES(?,?,?,?,?)",
               (self.sym, "样本", "", "test", self.now.timestamp()))
        self.advance(0)

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)
        PRICES[self.sym] = fake_quote(self.sym)

    def chat(self, messages, cfg, **kw):
        role = cfg["_usage_source"]
        if role == "decision":
            self.hints.append("balance_recheck" in messages[1]["content"])
            return json.dumps({"actions": [self.action]})
        name = role.split(":")[-1]
        self.calls.append(name)
        if self.fail == name:
            raise BalanceError("PRIVATE")
        sample = test_core.TestCommitteeAndPlans
        if name == "pm":
            return json.dumps(sample.FINAL)
        if name == "risk":
            return json.dumps(dict(sample.OPS, veto=self.veto, max_position_pct=.3))
        return json.dumps(sample.OPS)

    def first(self):
        res = llm.decide(self.timer)
        rid = res["actions"][0]["committee_run"]
        old = committee.get_run(rid)
        self.assertEqual(old["status"], "error")
        self.assertEqual(old["final"]["http_status"], 402)
        self.assertNotIn("PRIVATE", old["error"])
        self.assertIsNone(committee.approved_run(self.sym))
        self.assertFalse(db.all("SELECT id FROM trades"))
        self.fail = None
        self.calls.clear()
        return rid

    def candidate(self):
        return committee.paper_balance_candidate(config.load_config())

    def test_first_402_stops_fanout(self):
        llm.decide(self.timer)
        self.assertEqual(self.calls, ["technical"])
        self.assertEqual(operations.status()["committee"]["code"], 402)
        self.assertFalse(db.all("SELECT id FROM trades"))
        self.assertFalse(db.all("SELECT id FROM committee_opinions"))

    def test_later_402_cancels_remaining_roles(self):
        self.fail = "bull"
        llm.decide(self.timer)
        self.assertEqual(self.calls[-1], "bull")
        self.assertNotIn("pm", self.calls)
        self.assertIsNone(committee.approved_run(self.sym))

    def test_new_buy_rechecks_only_later_decision_can_fill(self):
        old = self.first()
        self.advance(601)
        with patch.object(committee, "run_async", wraps=committee.run_async) as start:
            action = llm.decide(self.timer)["actions"][0]
            self.assertEqual(action["recovery_of"], old)
            self.assertEqual(action["status"], "committee_running")
            self.assertNotIn("then_execute", start.call_args.kwargs)
        self.assertEqual(self.hints, [False, True])
        self.assertEqual(committee.get_run(old)["status"], "error")
        self.assertEqual(committee.approved_run(self.sym)["id"], action["committee_run"])
        self.assertFalse(db.all("SELECT id FROM trades"))
        self.assertIn("pm", self.calls)
        self.calls.clear()
        self.advance(601)
        self.action["shares"] = 200
        fill = llm.decide(self.timer)["actions"][0]
        self.assertFalse(self.calls)
        self.assertEqual(fill["trade"]["shares"], 200)
        self.assertEqual(fill["committee_run"], action["committee_run"])
        self.live.assert_not_called()

    def test_double_402_no_loop_or_replay(self):
        self.first()
        self.advance(601)
        self.fail = "technical"
        llm.decide(self.timer)
        self.assertEqual(self.calls, ["technical"])
        self.advance(601)
        self.fail = None
        self.assertIsNone(self.candidate())
        self.assertEqual(llm.decide(self.timer)["actions"][0]["status"], "rejected")
        self.assertEqual(len(db.all("SELECT id FROM committee_runs")), 2)
        self.assertEqual(self.calls, ["technical"])
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_hold_manual_and_unscoped_buy_do_not_resubmit(self):
        self.first()
        self.advance(601)
        llm.decide("manual")
        llm.decide("异动")
        self.action["action"] = "hold"
        llm.decide(self.timer)
        self.assertEqual(self.hints[-3:], [False, False, True])
        self.action["action"] = "buy"
        for accounts in (None, ["paper", "live"], ["live"]):
            self.action.pop("accounts", None)
            if accounts:
                self.action["accounts"] = accounts
            llm.decide(self.timer)
        self.assertFalse(self.calls)
        self.assertEqual(len(db.all("SELECT id FROM committee_runs")), 1)
        self.live.assert_not_called()

    def test_interval_and_same_session(self):
        self.first()
        self.advance(599)
        self.assertIsNone(self.candidate())
        self.advance(1)
        self.assertTrue(self.candidate())
        with patch.object(market, "is_market_open", return_value=False):
            self.assertIsNone(self.candidate())
        self.now = self.now.replace(hour=12)
        self.assertIsNone(self.candidate())
        self.now = self.now.replace(hour=15)
        self.assertIsNone(self.candidate())
        self.now = self.now.replace(day=15, hour=10)
        self.assertIsNone(self.candidate())

    def test_risk_veto_before_pm_error_stays_blocked(self):
        self.fail, self.veto = "pm", True
        self.first()
        self.advance(601)
        self.assertIsNone(self.candidate())
        llm.decide(self.timer)
        self.assertFalse(self.calls)

    def test_changed_terms_and_zero_cap_do_not_spend(self):
        self.first()
        self.advance(601)
        self.action["limit_price"] = 9.7
        self.assertEqual(llm.decide(self.timer)["actions"][0]["denial_source"], "execution")
        self.action.pop("limit_price")
        with patch("core.screener.position_cap", return_value={"cap": 0}):
            self.assertEqual(llm.decide(self.timer)["actions"][0]["denial_source"], "risk")
        self.action["shares"] = 1
        llm.decide(self.timer)
        self.assertFalse(self.calls)

    def test_only_typed_current_gate_errors(self):
        old = self.first()
        self.advance(601)
        for field, bad in (("account", "live"), ("intent", "add"), ("mode", "external"),
                           ("trigger", "每日收盘自动"), ("trigger", "网页重试#1"), ("status", "rejected"),
                           ("final", '{"error":true,"summary":"402"}')):
            saved = db.one("SELECT * FROM committee_runs WHERE id=?", (old,))[field]
            db.run("UPDATE committee_runs SET " + field + "=? WHERE id=?", (bad, old))
            self.assertIsNone(self.candidate())
            db.run("UPDATE committee_runs SET " + field + "=? WHERE id=?", (saved, old))
        hint = self.candidate()
        self.assertTrue(hint)
        committee._new_run(self.sym, "样本", "paper", "open", "builtin", "网页重试#1")
        self.assertIsNone(committee.retry_paper_balance(hint))
        self.assertFalse(self.calls)

    def test_authorization_and_config_rechecked(self):
        self.first()
        self.advance(601)
        hint = self.candidate()
        for group, field, value in (("committee", "required_for_buy", False), ("committee", "auto_run_builtin", False),
                                    ("ai", "llm_interval_min", 0), ("ai", "accounts", [])):
            cfg = config.load_config()
            cfg[group][field] = value
            with patch.object(committee, "load_config", return_value=cfg):
                self.assertIsNone(committee.retry_paper_balance(hint))
        self.assertFalse(self.calls)

    def test_fresh_quote_and_new_trade_exclusion(self):
        self.first()
        self.advance(601)
        PRICES[self.sym] = fake_quote(self.sym, ask1=0)
        with patch.object(market, "quotes_cached", return_value={self.sym: PRICES[self.sym]}):
            llm.decide(self.timer)
        self.assertFalse(self.hints[-1])
        self.assertFalse(self.calls)
        self.advance(601)
        db.run("INSERT INTO trades(ts,symbol,side,account) VALUES(?,?,?,?)",
               (self.now.timestamp()-15, self.sym, "sell", "paper"))
        self.assertIsNone(self.candidate())

    def test_rejection_after_recovery_is_final(self):
        self.first()
        self.advance(601)
        self.veto = True
        recovered = llm.decide(self.timer)["actions"][0]
        self.assertEqual(committee.get_run(recovered["committee_run"])["status"], "rejected")
        self.advance(601)
        self.veto = False
        self.calls.clear()
        self.assertEqual(llm.decide(self.timer)["actions"][0]["status"], "rejected")
        self.assertFalse(self.calls)
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_concurrent_requests_open_once(self):
        self.first()
        self.advance(601)
        hint = self.candidate()
        self.assertTrue(hint)
        results = []
        lock = threading.Barrier(4)

        def run():
            lock.wait(timeout=5)
            results.append(committee.retry_paper_balance(hint))
        threads = [threading.Thread(target=run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(8)
        self.assertEqual(len(results), 4)
        self.assertEqual(sum(bool(r) for r in results), 1)
        self.assertEqual(len(db.all("SELECT id FROM committee_runs")), 2)
        self.assertFalse(db.all("SELECT id FROM trades"))
