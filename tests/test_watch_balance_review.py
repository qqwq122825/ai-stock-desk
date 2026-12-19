"""等回踩到价复审：沿用隔离账本与脚本模型，不接行情服务、真实模型或实盘。"""
import json
import unittest
from unittest.mock import patch

import test_paper_balance_review as cases
from test_core import PRICES, SENT, config, db, fake_quote, market
from core import committee, llm, operations, watch


class WatchBalanceReview(unittest.TestCase):
    def setUp(self):
        # 复用开仓 402 脚本的临时库、禁网、模拟时钟和同步线程，不继承其测试方法。
        h = self.h = cases.PaperBalanceReview()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.sym = h.sym
        self.old = committee._new_run(h.sym, "样本", "paper", "open", "builtin", "每日收盘自动", 10.5)
        committee.finalize(self.old, dict(decision="wait", confidence=.7, entry_max=10, stop_loss=9.5))

    def hit(self):
        hit, = watch.check(PRICES)
        self.assertEqual(hit["status"], "hit")
        return hit["rerun"]

    def candidate(self):
        return committee.paper_balance_candidate(config.load_config(), PRICES)

    def test_first_402_stops_every_role_and_new_intent_only_reviews(self):
        h = self.h
        rid = self.hit()
        run = committee.get_run(rid)
        self.assertEqual((run["status"], run["final"]["http_status"]), ("error", 402))
        self.assertEqual(h.calls, ["technical"])
        self.assertEqual(operations.status()["committee"]["code"], 402)
        self.assertEqual(len(SENT), 1)
        self.assertNotIn("PRIVATE", str(SENT) + run["error"])
        self.assertEqual((h.receipt()["state"], h.receipt()["source"]), ("interrupted", "entry_watch"))
        h.fail = None
        h.advance(599)
        self.assertIsNone(self.candidate())
        h.advance(1)
        h.action["action"] = "hold"
        llm.decide(h.timer)
        self.assertEqual(h.receipt()["state"], "hold")
        self.assertEqual(h.calls, ["technical"])
        h.advance(600)
        h.action["action"] = "buy"
        with patch.object(committee, "run_async", wraps=committee.run_async) as start:
            action = llm.decide(h.timer)["actions"][0]
        self.assertNotIn("then_execute", start.call_args.kwargs)
        self.assertEqual(action["recovery_of"], rid)
        self.assertEqual(h.receipt()["state"], "approved")
        self.assertEqual(committee.get_run(rid)["status"], "error")
        self.assertFalse(db.all("SELECT id FROM trades"))
        h.live.assert_not_called()

    def test_explicit_web_retry_stops_on_402_and_never_enqueues_auto_review(self):
        old = self.hit()
        retry = committee.retry_run(old, "paper")
        self.assertTrue(retry["started"])
        self.assertEqual(retry["status"], "error")
        self.assertEqual(self.h.calls, ["technical", "technical"])
        self.assertEqual(committee.get_run(retry["run_id"])["final"]["http_status"], 402)
        self.assertFalse(committee.retry_run(old, "paper")["started"])
        self.h.advance(600)
        self.assertIsNone(self.candidate())
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_second_402_no_reactivation_or_loop(self):
        h = self.h
        self.hit()
        h.advance(600)
        llm.decide(h.timer)
        h.advance(600)
        self.assertIsNone(self.candidate())
        llm.decide(h.timer)
        self.assertEqual(h.calls, ["technical", "technical"])
        self.assertEqual(h.receipt()["state"], "balance_again")
        self.assertFalse(watch.active())
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_wait_does_not_register_another_watch(self):
        h = self.h
        self.hit()
        h.advance(600)
        h.fail = None

        def chat(messages, cfg):
            if cfg["_usage_source"] == "committee:pm":
                return json.dumps(dict(decision="wait", confidence=.7, entry_max=10, stop_loss=9.5))
            return h.chat(messages, cfg)

        with patch.object(llm, "chat", side_effect=chat):
            llm.decide(h.timer)
        self.assertEqual(h.receipt()["state"], "wait")
        self.assertFalse(watch.active())

    def test_new_quote_and_watch_link_required_at_submission(self):
        h = self.h
        self.hit()
        h.advance(600)
        hint = self.candidate()
        self.assertTrue(hint)
        q = PRICES[self.sym]
        for bad in (None, fake_quote(self.sym, 10.2), dict(q, low=9.4), dict(q, ask1=10.2),
                    dict(q, suspended=True), dict(q, time="20261214095900")):
            self.assertIsNone(committee.retry_paper_balance(hint, bad))
        saved = db.one("SELECT * FROM entry_watch")
        for field, bad in (("account", "live"), ("symbol", "sz000002"), ("status", "active"),
                           ("expires_at", h.now.timestamp()-1), ("run_id", 0), ("rerun_id", None)):
            db.run("UPDATE entry_watch SET " + field + "=?", (bad,))
            self.assertIsNone(committee.retry_paper_balance(hint, q))
            db.run("UPDATE entry_watch SET " + field + "=?", (saved[field],))
        h.advance(86400)
        self.assertIsNone(self.candidate())
        self.assertIsNone(h.receipt())
        self.assertEqual(h.calls, ["technical"])

    def test_market_failure_not_a_402(self):
        with patch.object(market, "get_kline", side_effect=OSError("PRIVATE")):
            rid = self.hit()
        self.assertFalse(operations.status()["market"]["ok"])
        self.assertNotIn("PRIVATE", str(SENT))
        self.assertEqual(committee.get_run(rid)["status"], "error")
        self.h.advance(600)
        self.assertIsNone(self.candidate())
        self.assertIsNone(self.h.receipt())
        self.assertFalse(self.h.calls)

    def test_busy_not_misattributed_to_existing_review(self):
        with patch.object(committee, "run_async", return_value={"started": False, "run_id": self.old}):
            hit, = watch.check(PRICES)
        self.assertIn("未另开复审", hit["msg"])
        self.assertIsNone(db.one("SELECT rerun_id FROM entry_watch")["rerun_id"])
