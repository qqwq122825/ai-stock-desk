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

    def receipt(self):
        from core import autopilot
        with patch.object(llm, "chat", side_effect=AssertionError("no model")), \
                patch.object(db, "run", side_effect=AssertionError("read only")):
            result = autopilot._paper_brief(self.now.timestamp())
        self.assertNotIn("balance_review_unavailable", result)
        self.assertNotIn("PRIVATE", str(result["balance_review"]))
        return result["balance_review"]

    def test_home_balance_review_to_later_fill(self):
        old = self.first()
        self.assertEqual(self.receipt()["state"], "interrupted")
        self.advance(601)
        self.action.update(action="hold", reason="等待回踩")
        d = llm.decide(self.timer)
        self.assertEqual(d["balance_recheck"], {"account": "paper", "symbol": self.sym, "prior_run_id": old})
        self.assertEqual(self.receipt()["reason"], "等待回踩")
        self.advance(601)
        self.action.update(action="buy")
        retry = llm.decide(self.timer)
        r = self.receipt()
        self.assertEqual((r["state"], r["id"], r["run"]), ("approved", retry["decision_id"],
                                                        retry["actions"][0]["committee_run"]))
        self.assertNotIn("trade_id", r)
        self.advance(601)
        new = llm.decide(self.timer)
        filled = self.receipt()
        self.assertEqual((filled["state"], filled["follow"], filled["trade_id"]),
                         ("filled", new["decision_id"], new["actions"][0]["trade"]["trade_id"]))
        db.run("UPDATE trades SET decision_id=?", (retry["decision_id"],))
        self.assertEqual(self.receipt()["state"], "approved")
        self.advance(86400)
        self.assertIsNone(self.receipt())

    def test_home_balance_never_infer_from_reason_or_other_account(self):
        old = self.first()
        self.advance(601)
        self.action.update(action="hold", reason="https://example.invalid/PRIVATE")
        llm.decide(self.timer)
        self.assertEqual(self.receipt()["reason"], "")
        db.run("UPDATE decisions SET results=?", ('{"actions":[]}',))
        self.assertEqual(self.receipt()["state"], "interrupted")
        run = db.one("SELECT * FROM committee_runs WHERE id=?", (old,))
        for field, value in [("account", "live"), ("intent", "add"), ("trigger", "每日收盘自动"),
                             ("final", '{"error":true,"error_kind":"balance","http_status":"402"}'),
                             ("final", '{"error":true,"summary":"402"}')]:
            db.run("UPDATE committee_runs SET "+field+"=? WHERE id=?", (value, old))
            self.assertIsNone(self.receipt())
            db.run("UPDATE committee_runs SET "+field+"=? WHERE id=?", (run[field], old))

    def test_home_balance_requires_both_referral_and_meeting(self):
        old = self.first()
        self.advance(601)
        retry = llm.decide(self.timer)
        a = retry["actions"][0]
        rid = a["committee_run"]
        self.assertEqual(self.receipt()["state"], "approved")
        for change in (dict(recovery_of=True), dict(recovery_of=old+1), dict(committee_run=old),
                       dict(account="live"), dict(symbol="sh600865"), dict(status="filled")):
            wrong = dict(retry, actions=[dict(a, **change)])
            db.run("UPDATE decisions SET results=? WHERE id=?", (json.dumps(wrong), retry["decision_id"]))
            self.assertEqual(self.receipt()["state"], "prompted")
        db.run("UPDATE decisions SET results=? WHERE id=?", (json.dumps(retry), retry["decision_id"]))
        db.run("UPDATE committee_runs SET trigger='manual' WHERE id=?", (rid,))
        self.assertEqual(self.receipt()["state"], "prompted")

    def test_home_balance_review_denial_and_second_failure(self):
        self.first()
        self.advance(601)
        self.action["confidence"] = .01
        llm.decide(self.timer)
        self.assertEqual(self.receipt()["denial"], "confidence")
        self.advance(601)
        self.action["confidence"] = .95
        self.fail = "technical"
        llm.decide(self.timer)
        self.assertEqual(self.receipt()["state"], "balance_again")
        self.advance(601)
        self.fail = None
        llm.decide(self.timer)
        self.assertEqual(self.receipt()["state"], "balance_again")
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_home_balance_reject_wrong_trade_link_or_non_llm(self):
        self.first()
        self.advance(601)
        llm.decide(self.timer)
        self.advance(601)
        d = llm.decide(self.timer)
        self.assertEqual(self.receipt()["state"], "filled")
        act = d["actions"][0]
        for change in (dict(committee_run=999), dict(trade=dict(act["trade"], trade_id=True)),
                       dict(trade=dict(act["trade"], account="live")), dict(trade=dict(act["trade"], shares=999)),
                       dict(trade=dict(act["trade"], price=99)), dict(action="sell"), dict(recovery_of=1)):
            wrong = dict(d, actions=[dict(act, **change)])
            db.run("UPDATE decisions SET results=? WHERE id=?", (json.dumps(wrong), d["decision_id"]))
            self.assertEqual(self.receipt()["state"], "approved")
        db.run("UPDATE decisions SET results=?,agent='committee#2' WHERE id=?", (json.dumps(d), d["decision_id"]))
        self.assertEqual(self.receipt()["state"], "approved")

    def test_home_balance_distinguishes_unfinished_wait_fail_and_unknown(self):
        self.first()
        self.advance(601)
        a = llm.decide(self.timer)["actions"][0]
        for status, decision, final, expected in [
                ("running", None, {}, "reviewing"), ("rejected", "wait", {"decision": "wait"}, "wait"),
                ("rejected", "pass", {"decision": "pass"}, "declined"),
                ("rejected", "pass", {"error": True}, "error"), ("error", None, {}, "error"),
                ("approved", "buy", {"decision": "pass"}, "unverified")]:
            end = None if status == "running" else self.now.timestamp()
            db.run("UPDATE committee_runs SET status=?,decision=?,final=?,finished_at=? WHERE id=?",
                   (status, decision, json.dumps(final), end, a["committee_run"]))
            self.assertEqual(self.receipt()["state"], expected)

    def test_home_balance_failure_isolated_and_never_on_live(self):
        from core import autopilot
        with patch.object(autopilot, "_paper_balance_review", side_effect=ValueError("PRIVATE")) as read:
            self.assertNotIn("paper_brief", autopilot.status(None, "live"))
            read.assert_not_called()
            result = autopilot._paper_brief(self.now.timestamp())
            self.assertTrue(result["balance_review_unavailable"])
            self.assertNotIn("PRIVATE", str(result))
            self.assertEqual(result["items"], [])
