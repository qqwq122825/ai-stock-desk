"""模拟盘首页摘要：隔离账户、调用账本、与订单日志。"""
import json
import time
from unittest.mock import patch

from test_core import Base, agent, broker, db, market
from core import autopilot, llm_usage, llm


class TestPaperBrief(Base):
    def setUp(self):
        super().setUp()
        self.now = int(time.time())

    def log(self, actions, req=None, view=""):
        did = db.run("INSERT INTO decisions(ts,payload,results,market_view) VALUES(?,?,?,?)",
                     (self.now, json.dumps({"actions": req or []}), "{}", view))
        db.run("UPDATE decisions SET results=? WHERE id=?",
               (json.dumps({"decision_id": did, "actions": actions}), did))
        return did

    def channels(self, *items):
        raw = b"\n".join(json.dumps(dict(ts=self.now+offset, source=source, ok=ok, status=status)).encode()
                         for offset, source, ok, status in items)
        with patch.object(llm_usage, "_tail", return_value=(raw, False)):
            return autopilot._call_brief(self.now)

    def test_paper_only_and_no_api_or_writes(self):
        self.log([dict(account="live", status="rejected", action="buy", reason="PRIVATE")])
        self.log([], [dict(action="hold", accounts=["live"], reason="PRIVATE")])
        self.log([], [dict(action="hold", reason="general")])
        self.log([], [dict(action="hold", accounts=["paper"], reason="paper")])
        with patch.object(db, "run") as write, patch.object(llm, "chat") as chat:
            result = autopilot.status(None, "paper")["paper_brief"]
            self.assertNotIn("paper_brief", autopilot.status(None, "live"))
            write.assert_not_called()
            chat.assert_not_called()
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual([a["state"] for a in result["items"]], ["hold", "general"])

    def test_denial_and_referral_do_not_imply_fill(self):
        a = dict(account="paper", action="buy", symbol="sz000001", error="PRIVATE",
                 reason="https://example.invalid/?token=PRIVATE")
        self.log([dict(a, status="committee_running", committee_run=7),
                  dict(a, status="rejected", denial_source="entry"),
                  dict(a, status="rejected", denial_source="PRIVATE")])
        x, y, z = autopilot._recent_actions()
        self.assertEqual((x["state"], x["run"], y["denial"], z["denial"]), ("referred", 7, "entry", "unknown"))
        self.assertNotIn("PRIVATE", str([x, y, z]))

    def test_only_ledger_confirms_sale(self):
        broker.paper_execute("sz000001", "buy", 400)
        db.run("UPDATE positions SET last_buy_date='2020-01-01'")
        agent.apply_decision({"actions":[dict(symbol="sz000001", action="sell", shares=100,
                                               accounts=["paper"], reason="partial")]})
        item = autopilot._recent_actions()[0]
        trade = autopilot._last_auto_trade()
        self.assertEqual((item["state"], item["trade_id"], trade["shares"]), ("filled", trade["id"], 100))
        db.run("UPDATE trades SET decision_id=999 WHERE id=?", (trade["id"],))
        self.assertEqual(autopilot._recent_actions()[0]["state"], "unknown")

    def test_plan_not_ai_and_manual_not_automatic(self):
        self.assertIsNone(autopilot._last_auto_trade())
        broker.paper_execute("000001", "buy", 300)
        db.run("UPDATE positions SET last_buy_date='2020-01-01'")
        broker.paper_execute("000001", "sell", 100, source="plan", note="stop")
        broker.paper_execute("000001", "sell", 100, source="manual")
        self.assertEqual(autopilot._last_auto_trade()["source"], "plan")

    def test_bound_fresh_and_malformed(self):
        self.log([], [], "global")
        for _ in range(30):
            db.run("INSERT INTO decisions(ts,payload,results) VALUES(?,?,?)", (self.now, "{}", "{}"))
        self.assertEqual(autopilot._recent_actions(), [])
        for i in range(5):
            self.log([], [], "market " + str(i))
        self.assertEqual([x["reason"] for x in autopilot._recent_actions()], ["market 4", "market 3", "market 2"])

    def test_recovery_requires_same_channel_strictly_later(self):
        rows = [(-600, "decision", False, 402),(-300, "connection_test", True, 200),
                (-260, "committee:news", True, 200),(-600, "decision", True, 200)]
        out, _ = self.channels(*rows)
        self.assertEqual(out["decision"]["state"], "balance")
        self.assertEqual(out["committee"]["state"], "ok")
        out, _ = self.channels((-30, "decision", True, 200), *rows)
        self.assertEqual(out["decision"]["state"], "after_balance")
        self.assertEqual(out["decision"]["balance_at"], self.now-600)

    def test_latest_failure_not_misreported_as_balance_or_recovery(self):
        out, partial = self.channels((-610000, "decision", False, 402), (-500, "committee:risk", False, 402),
                (-300, "committee:pm", True, 200), (-10, "committee:risk", False, 429),
                (10, "decision", True, 200), (-1, "decision", True, 402))
        self.assertTrue(partial)
        self.assertEqual(set(out), {"committee"})
        self.assertEqual(out["committee"]["state"], "failed")

    def test_independent_degradation(self):
        self.log([], [], "观望")
        with patch.object(llm_usage, "_tail", side_effect=OSError("PRIVATE")), patch.object(
                autopilot, "_last_auto_trade", side_effect=ValueError("PRIVATE")):
            result = autopilot.status()["paper_brief"]
        self.assertIsNone(result["channels"])
        self.assertTrue(result["trade_unavailable"])
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result["items"][0]["reason"], "观望")


class TestPaperRecheckBrief(Base):
    def setUp(self):
        super().setUp()
        from core import config
        from datetime import datetime
        config.save_config({"committee": {"valid_hours": 30}})
        self.now = datetime(2026, 12, 14, 10, tzinfo=market.CN_TZ).timestamp()
        self.sym = "sz000001"
        self.old = self.review(self.now - 66*3600 - 900, "每日收盘自动")
        self.hint = dict(symbol=self.sym, prior_run_id=self.old, account="paper")
        self.buy = dict(action="buy", symbol=self.sym, accounts=["paper"])
        db.run("INSERT OR REPLACE INTO watchlist VALUES(?,?,?,?,?)", (self.sym, "样本", "", "daily-close", self.now))

    def review(self, t, trigger="门禁:llm:local"):
        return db.run("INSERT INTO committee_runs(ts,finished_at,symbol,account,mode,intent,trigger,status,decision) "
                      "VALUES(?,?,?,?,?,?,?,?,?)", (t-5, t, self.sym, "paper", "builtin", "open", trigger, "approved", "buy"))

    def trace(self, req=None, reply=None, callback=None):
        did = db.run("INSERT INTO decisions(ts,payload,agent) VALUES(?,?,?)",
                     (self.now - (5 if callback else 60), json.dumps({"actions": req or []}),
                      "committee#%d" % callback if callback else "llm:local"))
        res = dict(decision_id=did, actions=reply or [])
        if not callback:
            res["session_recheck"] = self.hint
        db.run("UPDATE decisions SET results=? WHERE id=?", (json.dumps(res), did))
        return did

    def peek(self):
        return autopilot._paper_recheck(self.now)

    def test_expired_without_session_is_not_a_decision(self):
        with patch.object(db, "run") as writes, patch.object(llm, "chat") as model:
            v = self.peek()
            self.assertEqual(v["state"], "expired")
            self.assertNotIn("id", v)
            self.assertEqual(v["prior"], self.old)
            writes.assert_not_called()
            model.assert_not_called()
        db.run("UPDATE committee_runs SET finished_at=?", (self.now - 68*3600,))
        self.assertIsNone(self.peek())

    def test_newer_meeting_hides_preview(self):
        self.review(self.now - 10)
        self.assertIsNone(self.peek())

    def test_no_false_hold_or_live_reason(self):
        self.trace([dict(symbol=self.sym, action="hold", reason="unscoped"),
                    dict(symbol=self.sym, action="hold", accounts=["live"], reason="PRIVATE")])
        self.assertEqual(self.peek()["state"], "prompted")
        self.assertNotIn("reason", self.peek())
        self.assertNotIn("PRIVATE", str(self.peek()))

    def test_hold_exact_stock_and_day(self):
        self.trace([dict(action="hold", symbol="000001", accounts=["paper"], reason="观察")])
        self.assertEqual(self.peek()["state"], "hold")
        self.assertEqual(self.peek()["reason"], "观察")
        self.assertIsNone(autopilot._paper_recheck(self.now+86400))

    def test_wrong_prior_and_duplicate(self):
        self.hint["prior_run_id"] = True
        self.trace()
        self.assertIsNone(self.peek())
        self.hint["prior_run_id"] = self.old
        self.trace()
        self.assertIsNone(self.peek())

    def test_rejection_uses_structured_code(self):
        self.trace([self.buy], [dict(action="buy", account="paper", symbol=self.sym,
                                     status="rejected", reason="通过", denial_source="confidence")])
        self.assertEqual(self.peek()["denial"], "confidence")
        self.assertEqual(self.peek()["state"], "rejected")

    def refer(self):
        rid = self.review(self.now-20)
        self.trace([self.buy], [dict(action="buy", account="paper", symbol=self.sym,
                                     status="committee_running", committee_run=rid)])
        return rid

    def test_review_is_not_a_fill(self):
        rid = self.refer()
        self.assertEqual(self.peek()["state"], "approved")
        for status, label in (("running", "referred"), ("rejected", "declined"), ("error", "error")):
            db.run("UPDATE committee_runs SET status=? WHERE id=?", (status, rid))
            self.assertEqual(self.peek()["state"], label)
        db.run("UPDATE committee_runs SET account='live' WHERE id=?", (rid,))
        self.assertEqual(self.peek()["state"], "prompted")

    def test_callback_and_trade_link(self):
        rid = self.refer()
        tid = db.run("INSERT INTO trades(ts,account,symbol,side,source) VALUES(?,?,?,?,?)",
                     (self.now-2, "paper", self.sym, "buy", "ai"))
        trade = dict(trade_id=tid, side="buy", symbol=self.sym, account="paper")
        did = self.trace([self.buy], [dict(action="buy", account="paper", symbol=self.sym, trade=trade,
                                           status="filled", committee_run=rid)], callback=rid)
        self.assertEqual(self.peek()["state"], "approved")
        db.run("UPDATE trades SET decision_id=? WHERE id=?", (did, tid))
        self.assertEqual(self.peek()["state"], "filled")
        self.assertEqual(self.peek()["trade_id"], tid)
        for field, val in (("source", "manual"), ("account", "live"), ("symbol", "sz000002"), ("side", "sell")):
            db.run("UPDATE trades SET source='ai',account='paper',symbol=?,side='buy' WHERE id=?", (self.sym, tid))
            db.run("UPDATE trades SET " + field + "=? WHERE id=?", (val, tid))
            self.assertEqual(self.peek()["state"], "approved")

    def test_followup_rejected_not_bought(self):
        rid = self.refer()
        self.trace([self.buy], [dict(action="buy", account="paper", symbol=self.sym, status="rejected",
                                     denial_source="entry", committee_run=rid)], callback=rid)
        self.assertEqual(self.peek()["state"], "rejected")
        self.assertEqual(self.peek()["denial"], "entry")
