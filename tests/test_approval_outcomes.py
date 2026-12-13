"""隔离数据库和固定时钟：批准窗口、成交归属、完整日线。"""
import datetime as dt
import json
from unittest.mock import patch

from test_core import Base, db, market, agent, PRICES, fake_quote, config
import app
from core import committee, llm


def when(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=market.CN_TZ)


class ApprovalOutcomes(Base):
    def setUp(self):
        super().setUp()
        self.sym = "sz000001"
        self.clock = when(13, 21)
        clock = patch.object(market, "now", side_effect=lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)

    def add(self, rid=1, day=1, hour=10, status="approved", acct="paper", sym=None):
        end = when(day, hour).timestamp()
        db.run("INSERT INTO committee_runs(id,ts,finished_at,symbol,account,status,price) VALUES(?,?,?,?,?,?,?)",
               (rid, end - 1800, end, sym or self.sym, acct, status, 10))
        db.run("INSERT INTO committee_opinions(run_id,role,stance) VALUES(?,'technical','多')", (rid,))

    def decision(self, did=10, rid=1, tid=1, status="filled", acct="paper", sym=None, oid=None):
        a = dict(account=acct, symbol=sym or self.sym, action="buy", status=status, committee_run=rid,
                 trade=dict(trade_id=tid), order_id=oid, error="PRIVATE_TEST")
        db.run("INSERT INTO decisions(id,ts,results) VALUES(?,?,?)",
               (did, when(1, 11).timestamp(), json.dumps(dict(actions=[a]))))

    def trade(self, tid=1, side="buy", shares=100, amount=1000, fee=5, did=10, acct="paper", oid=None):
        db.run("INSERT INTO trades(id,ts,account,symbol,side,shares,amount,fee,decision_id,order_id) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)",
               (tid, when(tid, 11).timestamp(), acct, self.sym, side, shares, amount, fee, did, oid))

    def items(self, account="paper"):
        return app.api_approval_outcomes({"account": account}, {})["items"]

    def log_actions(self, did, actions, replies=(), at=None):
        db.run("INSERT INTO decisions(id,ts,payload,results) VALUES(?,?,?,?)",
               (did, (at or when(1, 11)).timestamp(), json.dumps(dict(actions=actions)),
                json.dumps(dict(actions=list(replies)))))

    def test_trace_scope_dedupe_and_no_explanation_leak(self):
        self.add()
        a = dict(symbol="000001.SZ", action="hold", reason="PRIVATE_TEST")
        self.log_actions(10, [a, a])
        self.log_actions(11, [dict(a, accounts=["live"])])
        self.log_actions(12, [dict(a, symbol="sh600000")])
        self.log_actions(13, [dict(a, accounts=["paper"])])
        self.log_actions(14, [dict(a, action="buy")], [
            dict(symbol=self.sym, account="live", action="buy", status="rejected")])
        row = self.items()[0]
        self.assertEqual(row["trace"], dict(decisions=5, holds=1, unscoped_holds=1, last_hold=13,
                                            requests=0, denied=0, reviewing=0, incomplete=0))
        self.assertNotIn("PRIVATE_TEST", str(row))
        self.assertEqual(row["outcome"], "unlinked")

    def test_unlinked_receipts_do_not_claim_approval_rejection_or_fill(self):
        self.add()
        req = dict(symbol="000001", action="buy")
        denial = dict(req, account="paper", status="rejected", error="PRIVATE_TEST")
        self.log_actions(1, [req], [denial, denial])
        self.log_actions(2, [req], [dict(denial, status="committee_running")])
        r = self.items()[0]
        self.assertEqual((r["trace"]["requests"], r["trace"]["denied"], r["trace"]["reviewing"]), (2, 1, 1))
        self.assertEqual((r["rejections"], r["buys"], r["outcome"]), (0, 0, "unlinked"))
        self.assertNotIn("PRIVATE_TEST", str(r))

    def test_rejection_origin_recorded_by_gate_not_model(self):
        self.add()
        config.save_config({"committee": {"required_for_buy": True, "auto_run_builtin": False}})
        request = dict(symbol=self.sym, action="buy", accounts=["paper"], reason="PRIVATE_TEST", confidence=.95)
        with patch("time.time", return_value=when(1, 11).timestamp()), \
                patch.object(agent.broker, "paper_execute", side_effect=AssertionError) as submit:
            for limit, conf, pct, code in [(9, .95, 1, "entry"), (20, .95, 8, "risk"), (20, .01, 1, "confidence")]:
                db.run("UPDATE committee_runs SET final=? WHERE id=1", (json.dumps({"entry_max": limit}),))
                PRICES[self.sym] = fake_quote(self.sym, price=10, pct=pct)
                result = agent.apply_decision({"actions": [dict(request, confidence=conf)]})["actions"][0]
                self.assertEqual((result["status"], result["denial_source"]), ("rejected", code))
            stale = agent.apply_decision({"actions": [request]}, expected_review_id=99)["actions"][0]
            self.assertEqual(stale["denial_source"], "review")
            submit.assert_not_called()
        row = self.items()[0]
        self.assertEqual(row["trace"]["denial_sources"], dict(entry=1, risk=1, confidence=1, review=1))
        self.assertEqual((row["trace"]["denied"], row["buys"], row["rejections"]), (4, 0, 1))
        self.assertNotIn("PRIVATE_TEST", str(row))

    def test_account_source_is_reset_and_not_taken_from_input(self):
        request = dict(symbol=self.sym, action="buy", accounts=["live", "paper"], confidence=.01,
                       denial_source="execution", reason="风控")
        with patch.object(agent.broker, "create_live_order") as create, patch.object(agent.broker, "paper_execute") as fill:
            replies = agent.apply_decision({"actions": [request]})["actions"]
            self.assertEqual([(r["account"], r["denial_source"]) for r in replies],
                             [("live", "authorization"), ("paper", "confidence")])
            create.assert_not_called()
            fill.assert_not_called()

    def test_business_rejection_vs_unexpected_exception_or_sale(self):
        req = dict(symbol=self.sym, action="buy", accounts=["paper"], confidence=.95)
        for err, expected in [(agent.OrderError("PRIVATE_TEST"), "execution"), (RuntimeError("风控"), "unknown")]:
            with patch.object(agent.broker, "paper_execute", side_effect=err) as execute:
                reply = agent.apply_decision({"actions": [req]})["actions"][0]
                execute.assert_called_once()
                self.assertEqual(reply["denial_source"], expected)
        with patch.object(agent, "size_and_check", side_effect=ValueError("风控")):
            self.assertEqual(agent.apply_decision({"actions": [req]})["actions"][0]["denial_source"], "unknown")
        sale = agent.apply_decision({"actions": [dict(req, action="sell")]})["actions"][0]
        self.assertNotIn("denial_source", sale)
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM trades")["n"], 0)

    def test_denial_grouping_safe_across_multiple_receipts_and_old_data(self):
        self.add()
        req = dict(symbol=self.sym, action="buy", accounts=["paper"], denial_source="risk")
        a = dict(symbol=self.sym, account="paper", action="buy", status="rejected", error="风控 PRIVATE_TEST")
        gate = dict(a, denial_source="review")
        risk = dict(a, denial_source="risk")
        self.log_actions(1, [req], [a, dict(gate, account="live")])
        self.log_actions(2, [req], [risk, risk, dict(gate, action="sell"), dict(gate, symbol="sh600000")])
        self.log_actions(3, [req], [risk, gate])
        self.log_actions(4, [req], [gate, dict(a, denial_source=["risk"])])
        self.log_actions(5, [req], [dict(a, denial_source="PRIVATE_TEST")])
        self.log_actions(6, [req], [dict(gate, status="committee_running")])
        row = self.items()[0]
        self.assertEqual(row["trace"]["denial_sources"], dict(risk=1, multiple=1, unknown=3))
        self.assertEqual((row["trace"]["denied"], row["trace"]["reviewing"], row["rejections"]), (5, 1, 0))
        self.assertNotIn("PRIVATE_TEST", str(row))

    def test_trace_replaced_end_exclusive_and_no_future(self):
        self.add()
        self.add(2, 1, 13, "error")
        for i, at in enumerate([when(1, 9), when(1, 10), when(1, 12, 29), when(1, 12, 30), when(2, 14)]):
            self.log_actions(i+1, [], at=at)
        self.clock = when(1, 11)
        self.assertEqual(self.items()[0]["trace"]["decisions"], 1)
        self.clock = when(3, 11)
        self.assertEqual(self.items()[0]["trace"]["decisions"], 2)

    def test_trace_unavailable_or_partial_is_not_absence(self):
        self.add()
        self.log_actions(1, [dict(symbol=self.sym, action="buy", accounts=["paper"])])
        self.log_actions(2, [], [])
        db.run("UPDATE decisions SET results='{}', payload='bad' WHERE id=2")
        self.log_actions(3, [], [{}])
        self.log_actions(4, [{"action": "buy"}])
        self.assertEqual(self.items()[0]["trace"]["incomplete"], 4)
        with patch.object(db, "all", return_value=[{}]*2001):
            rows = {1: dict(finished_at=1, end_at=2)}
            committee._approval_trace("paper", rows, 2)
            self.assertIsNone(rows[1]["trace"])

    def test_weekend_expiry_is_not_rejection_and_get_is_read_only(self):
        self.add(day=11, hour=16)
        with patch.object(market, "is_trading_day", side_effect=AssertionError), \
                patch.object(market, "get_kline", side_effect=AssertionError), \
                patch.object(llm, "chat", side_effect=AssertionError), patch.object(db, "run", side_effect=AssertionError):
            row = self.items()[0]
            self.assertEqual(row["window"], "expired")
            self.assertEqual(row["end_at"], when(12, 22).timestamp())
            self.assertFalse(row["has_session"])
            self.assertEqual(row["outcome"], "unlinked")
            self.assertIsNone(row["net_pnl"])
            self.assertEqual(self.items("live"), [])
            with self.assertRaises(ValueError):
                self.items("all")

    def test_newer_same_symbol_error_ends_old_window_only_in_this_account(self):
        self.add()
        self.add(2, 1, 11, "error", "live")
        self.add(3, 1, 12, "error", sym="sh600000")
        self.assertEqual(self.items()[0]["window"], "expired")
        self.add(4, 1, 13, "error")
        row = self.items()[0]
        self.assertEqual(row["window"], "superseded")
        self.assertTrue(row["has_session"])
        self.assertEqual(row["end_at"], when(1, 12, 30).timestamp())

    def test_open_partial_flat_and_later_unrelated_buy(self):
        self.add()
        self.decision()
        self.trade()
        self.trade(2, "sell", 40, 450, 5, None)
        self.assertEqual(self.items()[0]["outcome"], "open")
        self.assertIsNone(self.items()[0]["net_pnl"])
        self.trade(3, "sell", 60, 650, 6, None)
        self.trade(4, did=None)
        r = self.items()[0]
        self.assertEqual((r["outcome"], r["fees"], r["net_pnl"]), ("closed", 16, 84))
        self.assertNotIn("PRIVATE_TEST", json.dumps(r))

    def test_mixed_costs_cannot_be_attributed(self):
        self.add()
        self.decision()
        self.trade()
        self.trade(2, did=None)
        self.trade(3, "sell", 200, 2400, 7, None)
        row = self.items()[0]
        self.assertEqual((row["outcome"], row["net_pnl"]), ("mixed", None))

    def test_same_day_or_symbol_does_not_prove_trade_link(self):
        self.add()
        self.decision(tid=2)
        self.decision(11, acct="live")
        self.decision(12, sym="sh600036")
        self.trade()
        self.trade(2, did=11)
        self.trade(3, did=12)
        self.assertEqual(self.items()[0]["buys"], 0)
        self.decision(13, status="rejected")
        self.assertEqual(self.items()[0]["outcome"], "rejected")

    def test_live_order_is_not_a_fill_and_manual_ledger_is_not_an_exclusive_pnl(self):
        self.add(acct="live")
        self.decision(acct="live", status="pending_confirm", oid=73)
        self.assertEqual(self.items("live")[0]["outcome"], "order_only")
        self.trade(acct="live", oid=73)
        self.trade(2, "sell", acct="live", did=None)
        r = self.items("live")[0]
        self.assertEqual((r["outcome"], r["buys"], r["net_pnl"]), ("recorded", 1, None))
        self.assertEqual(self.items(), [])

    def test_transfers_preserve_original_meeting_and_exclude_legacy_errors(self):
        self.add(1, status="rejected")
        self.add(2, status="rejected")
        self.add(3, acct="live", status="rejected")
        for rid in (1, 2, 3):
            final = dict(decision="pass", error=rid != 2, gate_notes=["PRIVATE_TEST"])
            db.run("UPDATE committee_runs SET decision='pass',final=? WHERE id=?", (json.dumps(final), rid))
        a = dict(symbol=self.sym, account="paper", action="buy", status="committee_running", committee_run=1)
        self.log_actions(1, [], [a, dict(a, account="live", committee_run=3), dict(a, action="sell")])
        self.log_actions(2, [], [a, dict(a, committee_run=2), dict(a, committee_run=3), dict(a, committee_run=True),
                                 dict(a, symbol="sh600000"), dict(a, status="rejected")])
        with patch.object(db, "run", side_effect=AssertionError), patch.object(market, "get_kline", side_effect=AssertionError):
            r = committee.approval_outcomes("paper")["referrals"]
            self.assertEqual(r, dict(account="paper", scanned=2, partial=False, receipts=6, unmatched=3,
                                     items=[dict(id=2, count=1, state="noted"), dict(id=1, count=2, state="legacy_error")]))
            self.assertEqual(committee.approval_outcomes("live")["referrals"]["items"],
                             [dict(id=3, count=1, state="legacy_error")])
            listing = app.api_committee_list({}, {})
            self.assertTrue(listing[1]["final_error"])
            self.assertNotIn("final_error", listing[0])
            self.assertNotIn("PRIVATE_TEST", str(listing)+str(r))
            with patch("time.time", return_value=self.clock.timestamp()):
                self.assertIsNone(committee.current_review(self.sym))  # 到期，没有重新授权
        self.assertEqual(db.one("SELECT status FROM committee_runs WHERE id=1")["status"], "rejected")

    def test_referral_states_ignore_text_and_do_not_guess_missing_data(self):
        for status, choice, final, expected in [
                ("rejected", "pass", {"decision":"pass","summary":"error"}, "pass"),
                ("rejected", "wait", {"decision":"wait"}, "wait"),
                ("approved", "buy", {"decision":"buy"}, "approved"),
                ("rejected", "pass", {"decision":"pass","error":"true"}, "unknown"),
                ("rejected", "pass", {"decision":"wait"}, "unknown"),
                ("rejected", "pass", [], "unknown"), ("running", None, {}, "active"),
                ("error", None, {}, "error")]:
            row = dict(status=status, decision=choice, final=json.dumps(final), finished_at=100)
            self.assertEqual(committee._referral_state(row), expected)
        self.log_actions(1, [], [])
        db.run("UPDATE decisions SET results='bad' WHERE id=1")
        self.assertTrue(committee.approval_outcomes("paper")["referrals"]["partial"])
        self.add()
        with patch.object(committee, "_referral_history", side_effect=RuntimeError):
            r = committee.approval_outcomes("paper")
            self.assertIsNone(r["referrals"])
            self.assertEqual([x["id"] for x in r["items"]], [1])

    def test_referrals_bounded_by_global_decision_window(self):
        self.add()
        self.log_actions(1, [], [dict(symbol=self.sym, account="paper", action="buy",
                                      status="committee_running", committee_run=1)])
        db.run("WITH RECURSIVE seq(n) AS (SELECT 2 UNION ALL SELECT n+1 FROM seq WHERE n<601) "
               "INSERT INTO decisions(id,ts,results) SELECT n,?,? FROM seq",
               (self.clock.timestamp(), json.dumps({"actions":[]})))
        r = committee._referral_history("paper")
        self.assertEqual((r["scanned"], r["receipts"], r["items"]), (600, 0, []))

    def test_stats_skip_explicit_model_failure_before_loading_prices(self):
        self.add(1, status="rejected")
        db.run("UPDATE committee_runs SET decision='pass',final=? WHERE id=1", (json.dumps({"error":True}),))
        with patch.object(market, "get_kline", side_effect=AssertionError):
            r = committee.stats(1)
        self.assertEqual((r["runs_considered"],r["runs_evaluated"],r["skipped"]["final_error"]), (1,0,1))

    def test_maturity_requires_all_distinct_closed_bars(self):
        self.add()
        self.add(2, 11, 16, sym="sh600036")
        self.add(3, 1, 10, sym="sh600000")
        self.add(4, 1, 14, status="error")
        db.run("UPDATE committee_runs SET finished_at=NULL WHERE id=2")
        self.clock = when(8, 14)
        bars = [{"t": "2026-12-%02d" % d, "c": 20+d} for d in (1, 2, 3, 3, 4, 7, 8)]
        with patch.object(market, "get_kline", side_effect=[bars, ValueError("fixture")]):
            result = committee.stats(5)
        self.assertEqual(result["runs_considered"], 3)
        self.assertEqual(result["skipped"], dict(unfinished=1, immature=1, missing_price=1))
        self.assertEqual(result["runs_evaluated"], 0)
        self.assertEqual(result["roles"], [])
        self.clock = when(8, 15)
        with patch.object(market, "get_kline", side_effect=[bars, ValueError("fixture")]):
            result = committee.stats(5)
        self.assertEqual(result["runs_evaluated"], 1)
        self.assertEqual(result["roles"][0]["avg_ret_when_bull"], 33.33)
        for h in (0, -1, True, 250):
            with self.assertRaises(ValueError):
                committee.stats(h)

    def test_no_shortening_to_available_history_or_zero_prices(self):
        self.add()
        bars = [{"t":"2026-12-%02d" % d,"c":10} for d in (1, 2, 3, 4, 7, 8, 9, 10, 11)]
        with patch.object(market, "get_kline", return_value=bars):
            self.assertEqual(committee.stats(10)["runs_evaluated"], 0)
            bars[2]["c"] = None
            self.assertEqual(committee.stats(5)["skipped"]["missing_price"], 1)
            bars[2]["c"] = 10
            bars[5]["c"] = 0
            self.assertEqual(committee.stats(5)["skipped"]["missing_price"], 1)
