"""只测现有定时巡检带入过期候选；离线，不触发真实委员会或交易。"""
import json
from datetime import datetime
from unittest.mock import patch
from urllib.error import HTTPError

from test_core import Base, PRICES, agent, broker, config, db, fake_quote, market
from core import close_job, committee, llm, operations, screener


class SessionRecheck(Base):
    symbol = "sz000001"
    timer = "内置定时(10分钟)"

    def mock(self, obj, attr, **kw):
        ctx = patch.object(obj, attr, **kw)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 14, 10, tzinfo=market.CN_TZ)
        self.mock(market, "now", side_effect=lambda: self.now)
        self.mock(agent.time, "time", side_effect=lambda: self.now.timestamp())
        self.mock(llm, "_last_call", new={})
        self.mock(llm, "enabled", return_value=True)
        self.chat = self.mock(llm, "chat", return_value='{"actions":[{"action":"hold"}]}')
        self.mock(operations, "success")
        self.mock(operations, "failure")
        self.start = self.mock(committee, "run_async", return_value={"run_id": 2, "started": True})
        self.live = self.mock(broker, "create_live_order")
        config.save_config({"committee": {"required_for_buy": True, "auto_run_builtin": True, "valid_hours": 30}})
        t = self.now.replace(day=11, hour=15, minute=44).timestamp()
        s = self.symbol
        rid = db.run("INSERT INTO committee_runs(ts,finished_at,account,symbol,status,decision,mode,trigger,intent)"
                     " VALUES(?,?,?,?,?,?,?,?,?)", (t-60, t, "paper", s, "approved", "buy", "builtin", "每日收盘自动", "open"))
        self.note = "模拟盘委员会#%d通过：入场≤5" % rid
        db.run("INSERT OR REPLACE INTO watchlist VALUES(?,?,?,?,?)", (s, "样本", self.note, "daily-close", t))
        PRICES[s] = fake_quote(s)
        screen = dict(account="paper", screen_id=27, ts_epoch=t-900, ts="12-11 15:29",
                      candidates=[dict(symbol=s, rank=6)])
        self.part = dict(screen=dict(screen), started_at=t-890, picked=screen["candidates"],
                         results={s: dict(run_id=rid, status="approved", decision="buy")})
        self.mock(screener, "latest_candidates", side_effect=lambda n, a: screen if a == "paper" else None)
        self.read = self.mock(close_job, "read_state", return_value={
            "status": "exhausted", "checkpoint": {"accounts": {"paper": self.part}}})

    def hint(self):
        return agent.build_context(session_recheck=True).get("session_recheck")

    def test_expired_not_authorized(self):
        ctx = agent.build_context(session_recheck=True)
        hint = ctx["session_recheck"]
        self.read.assert_called_once_with("20261211")
        self.assertFalse(hint["authorized"])
        self.assertIsNone(ctx["candidates"]["paper"]["items"][0]["current_review"])
        self.assertNotIn("入场", ctx["stocks"][self.symbol]["watch_note"])
        self.assertEqual(db.one("SELECT note FROM watchlist WHERE symbol=?", (self.symbol,))["note"], self.note)
        self.assertIsNone(committee.approved_run(self.symbol))
        self.chat.assert_not_called()
        self.start.assert_not_called()

    def test_skip_other_triggers_and_once_even_if_hold(self):
        for trigger in ("manual", "异动"):
            self.assertNotIn("session_recheck", llm.decide(trigger))
        self.assertEqual(llm.decide(self.timer)["session_recheck"]["symbol"], self.symbol)
        self.assertNotIn("session_recheck", llm.decide(self.timer))
        self.assertEqual(self.chat.call_count, 4)
        self.start.assert_not_called()

    def test_402_not_consumed(self):
        error = HTTPError("offline", 402, "offline", {}, None)
        self.addCleanup(error.close)
        self.chat.side_effect = [error, '{"actions":[]}']
        with self.assertRaises(HTTPError):
            llm.decide(self.timer)
        self.assertIn("session_recheck", llm.decide(self.timer))
        self.assertEqual(self.chat.call_count, 2)
        self.start.assert_not_called()

    def test_requires_same_batch_latest_paper_review(self):
        self.part["screen"]["screen_id"] += 1
        self.assertIsNone(self.hint())
        self.part["screen"]["screen_id"] -= 1
        self.part["screen"]["account"] = "live"
        self.assertIsNone(self.hint())
        self.part["screen"]["account"] = "paper"
        db.run("INSERT INTO committee_runs(ts,symbol,status,account) VALUES(?,?,?,?)",
               (self.part["started_at"]+100, self.symbol, "error", "paper"))
        self.assertIsNone(self.hint())

    def test_market_data_and_hours(self):
        with patch.object(market, "is_market_open", return_value=False):
            self.assertIsNone(self.hint())
        for q in (fake_quote(self.symbol, ask1=0), dict(fake_quote(self.symbol), time="20261214095939"),
                  fake_quote(self.symbol, pct=10)):
            with patch.object(market, "quotes_cached", return_value={self.symbol: q}):
                self.assertIsNone(self.hint())
        for hour, minute in ((9, 39), (11, 30), (14, 50)):
            self.now = self.now.replace(hour=hour, minute=minute)
            self.assertIsNone(self.hint())

    def test_no_cash_or_regime_capacity(self):
        with patch.object(screener, "market_regime", return_value={"state": "冰点", "position_cap": 0}):
            self.assertIsNone(self.hint())
        snap = broker.snapshot("paper")
        with patch.object(broker, "snapshot", return_value=dict(snap, cash=0)):
            self.assertIsNone(self.hint())

    def test_skip_trade_or_position(self):
        snap = broker.snapshot("paper")
        with patch.object(broker, "snapshot", return_value=dict(snap, positions=[{"symbol": self.symbol}])):
            self.assertIsNone(self.hint())
        db.run("INSERT INTO trades(ts,symbol,account,side) VALUES(?,?,?,?)",
               (self.now.timestamp()-60, self.symbol, "paper", "sell"))
        self.assertIsNone(self.hint())

    def test_only_expired_without_session(self):
        config.save_config({"committee": {"valid_hours": 80}})
        self.assertIsNone(self.hint())
        config.save_config({"committee": {"valid_hours": 66}})
        self.assertIsNone(self.hint())
        config.save_config({"committee": {"valid_hours": 30, "auto_run_builtin": False}})
        self.assertIsNone(self.hint())

    def test_bad_checkpoint_isolated(self):
        self.read.side_effect = ValueError("broken")
        self.assertNotIn("session_recheck", llm.decide(self.timer))
        self.chat.assert_called_once()

    def test_requires_explicit_paper_and_fresh_review(self):
        action = dict(symbol="000001", action="buy", shares=100, confidence=.95)
        hint = self.hint()
        for extra in ({}, {"accounts": ["paper", "live"]}, {"accounts": ["live"]}):
            res = agent.apply_decision({"actions": [dict(action, **extra)]}, session_recheck=hint)
            self.assertTrue(all(r["status"] == "rejected" for r in res["actions"]))
        action["accounts"] = ["paper"]
        with patch.object(committee, "current_review", return_value={"id": hint["prior_run_id"]}):
            res = agent.apply_decision({"actions": [action]}, session_recheck=hint)
            self.assertIn("不得复用", res["actions"][0]["error"])
        self.live.assert_not_called()
        self.start.assert_not_called()
        self.assertFalse(db.all("SELECT id FROM trades"))

    def test_explicit_paper_uses_normal_gate(self):
        self.chat.return_value = json.dumps({"actions": [dict(symbol=self.symbol, action="buy",
                                                              accounts=["paper"], confidence=.95, shares=100)]})
        res = llm.decide(self.timer)
        self.assertEqual(res["actions"][0]["status"], "committee_running")
        self.assertEqual(self.start.call_args.args, (self.symbol, "paper", "open"))
        self.assertEqual(self.start.call_args.kwargs["then_execute"]["shares"], 100)
        self.assertFalse(db.all("SELECT id FROM trades"))
        self.live.assert_not_called()
