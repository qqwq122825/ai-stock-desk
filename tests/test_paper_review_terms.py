"""模拟买入转审的端到端回归：真门禁和撮合、假行情和委员回复。"""
import json
import socket
import time
from contextlib import ExitStack
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from test_core import Base, PRICES, agent, broker, config, db, fake_quote, market
from core import committee, llm, screener
from core.model_errors import ModelOutputError


class Inline:
    def __init__(self, target, **kwargs):
        self.target = target

    def start(self):
        self.target()

    def is_alive(self):
        return False


class PaperReviewTerms(Base):
    sym = "sz000001"

    def setUp(self):
        super().setUp()
        self.clock = datetime(2026, 12, 14, 10, tzinfo=market.CN_TZ)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.fix(socket.socket, "connect", side_effect=AssertionError("offline"))
        self.fix(market, "now", side_effect=lambda: self.clock)
        self.fix(time, "time", side_effect=lambda: self.clock.timestamp())
        self.fix(committee, "_running", new={})
        self.fix(committee, "threading", new=SimpleNamespace(Thread=Inline))
        self.fix(llm, "enabled", return_value=True)
        self.live = self.fix(broker, "create_live_order", side_effect=AssertionError("no live"))
        self.submit = self.fix(committee, "run_builtin", side_effect=self.approve)
        self.start_config = config.load_config()
        self.addCleanup(config.save_config, {"committee": self.start_config["committee"],
                                             "paper": self.start_config["paper"]})
        config.save_config({"committee": {"required_for_buy": True, "auto_run_builtin": True}})
        PRICES[self.sym] = fake_quote(self.sym)
        self.after = {}
        self.final = {"position_pct": .3, "entry_max": 10.2, "stop_loss": 9.4, "confidence": .95}

    def fix(self, obj, key, **kw):
        return self.stack.enter_context(patch.object(obj, key, **kw))

    def approve(self, sym, account, intent, trigger, rid):
        self.assertEqual((sym, account), (self.sym, "paper"))
        PRICES[self.sym].update(self.after)
        db.run("UPDATE committee_runs SET status='approved',decision='buy',final=?,finished_at=? WHERE id=?",
               (json.dumps(self.final), time.time(), rid))
        return dict(self.final, run_id=rid, status="approved")

    def buy(self, **terms):
        act = dict(symbol=self.sym, accounts=["paper"], action="buy", confidence=.95, **terms)
        first = agent.apply_decision({"actions": [act]})["actions"][0]
        self.live.assert_not_called()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM orders")["n"], 0)
        if first["status"] != "committee_running":
            return first
        self.submit.assert_called_once()
        last = db.one("SELECT results FROM decisions ORDER BY id DESC LIMIT 1")
        result = json.loads(last["results"])["actions"][0]
        self.assertEqual(result["committee_run"], first["committee_run"])
        return result

    def test_higher_price_after_approval_never_converts_limit_to_market(self):
        self.after["ask1"] = 10.08
        r = self.buy(shares=100, price_type="limit", limit_price="10.03")
        self.assertEqual((r["status"], r["denial_source"]), ("rejected", "execution"))
        self.assertIn("原限价", r["error"])
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_limit_exact_and_share_cap(self):
        self.after["ask1"] = 10.03
        r = self.buy(shares="100", price_type="limit", limit_price="10.03")
        self.assertEqual((r["trade"]["shares"], r["trade"]["price"]), (100, 10.03))

    def test_amount_only(self):
        r = self.buy(amount="1100")
        self.assertEqual(r["trade"]["shares"], 100)
        self.assertLessEqual(r["trade"]["amount"], 1100)

    def test_requested_position_still_caps_shares(self):
        r = self.buy(shares=500, position_pct=.12, amount=3000)
        self.assertEqual(r["trade"]["shares"], 100)

    def test_committee_cap_cannot_be_overridden_by_requested_quantity(self):
        self.final["position_pct"] = .12
        self.assertEqual(self.buy(shares=500)["trade"]["shares"], 100)

    def test_amount_below_lot_cannot_expand_into_default_order(self):
        self.assertEqual(self.buy(shares=500, amount=900)["status"], "rejected")
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_limit_includes_slippage(self):
        config.save_config({"paper": {"slippage_pct": .001}})
        self.after["ask1"] = 10.03
        self.assertEqual(self.buy(limit_price=10.03)["status"], "rejected")
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_entry_cap_includes_slippage(self):
        config.save_config({"paper": {"slippage_pct": .001}})
        self.final["entry_max"] = 10
        self.after["ask1"] = 10.1
        self.assertEqual(self.buy(position_pct=.2)["denial_source"], "entry")
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_stale_quote_after_approval(self):
        self.after["time"] = "20261214095800"
        self.assertEqual(self.buy(position_pct=.2)["status"], "rejected")
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_clock_moves_during_position_check(self):
        def slow(*args):
            self.clock += timedelta(seconds=30)
            return {"cap": .8}
        self.fix(screener, "position_cap", side_effect=slow)
        self.assertIn("过期", self.buy(shares=100)["error"])
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_newer_rejection_during_position_check(self):
        def supersede(*args):
            db.run("INSERT INTO committee_runs(ts,symbol,account,status,finished_at) VALUES(?,?,'paper','rejected',?)",
                   (time.time(), self.sym, time.time()))
            return {"cap": .8}
        self.fix(screener, "position_cap", side_effect=supersede)
        self.assertEqual(self.buy(shares=100)["denial_source"], "review")
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_malformed_numbers_stop_at_batch_validation(self):
        for terms in [{"limit_price": "NaN"}, {"amount": "inf"}, {"shares": True}]:
            with self.subTest(terms=terms), self.assertRaises(ModelOutputError):
                self.buy(**terms)
        self.submit.assert_not_called()
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_invalid_terms_no_review_no_fill(self):
        for terms in [{"shares": 0}, {"amount": -1}, {"position_pct": 0},
                      {"price_type": "limit"}, {"limit_price": 0}, {"price_type": "bad"}]:
            with self.subTest(terms=terms):
                self.assertEqual(self.buy(**terms)["status"], "rejected")
        self.submit.assert_not_called()
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_no_approval_needed_still_respects_position_cap(self):
        config.save_config({"committee": {"required_for_buy": False}})
        self.assertEqual(self.buy(shares=500, position_pct=.12)["trade"]["shares"], 100)
        self.submit.assert_not_called()
