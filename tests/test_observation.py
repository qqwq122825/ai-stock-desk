"""禁开仓时的模拟盘研究与次日复核。全离线假行情、假模型、隔离数据库。"""
from datetime import datetime
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import test_close_recovery as recovery
from test_core import Base, REGIME, PRICES, agent, broker, config, db, fake_quote, market
from core import close_job, committee, daily, llm, observation, operations, screener


def frozen():
    return dict(state="冰点", style="momentum", position_cap=0,
                index=dict(hs300=3990, ma20=4005, ma60=4111),
                emotion=dict(stage="修复", position_cap=.5))


class CloseObservation(unittest.TestCase):
    def setUp(self):
        t = self.job = recovery.TestDailyCheckpointRecovery()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.cfg["screener"]["committee_top"] = 10
        t.screen.update(screen_id=32, account="paper", regime=frozen())
        for name, obj, attr in (("chat", llm, "chat"), ("start", committee, "run_builtin"),
                                ("fail", operations, "failure")):
            p = patch.object(obj, attr)
            self.addCleanup(p.stop)
            setattr(self, name, p.start())
        self.chat.side_effect = self.vote

    def vote(self, messages, ai):
        rows = json.loads(messages[-1]["content"])
        return json.dumps({r["symbol"]: dict(view="skip" if r["rank"] == 2 and
                                             ai["_usage_source"] == "observation:bear" else "watch",
                                             note="量能待确认") for r in rows})

    def part(self):
        return self.job.checkpoint["accounts"]["paper"]

    def test_two_requests_three_candidates_zero_orders_no_replay(self):
        t = self.job
        t.cands.extend(dict(t.cands[0], rank=i, symbol="sz%06d" % i) for i in range(4, 21))
        before = db.all("SELECT * FROM watchlist")
        result = t.run_close()
        t.run_close()
        self.assertEqual(result["candidates"], 20)
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual([c.args[1]["_usage_source"] for c in self.chat.call_args_list],
                         ["observation:technical", "observation:bear"])
        self.start.assert_not_called()
        self.assertFalse(result["approved"] or result["reviewed"])
        self.assertIn("观察2只", close_job._completed_message(result))
        self.assertEqual(before, db.all("SELECT * FROM watchlist"))
        for table in ("entry_watch", "trades", "committee_runs"):
            self.assertFalse(db.all("SELECT * FROM " + table))
        st = dict(checkpoint=t.checkpoint, status="done")
        with patch.object(close_job, "read_state", side_effect=lambda day: st if day == "20261130" else None):
            row, = close_job.batch_history("paper")["items"]
            self.assertFalse(close_job.batch_history("live")["items"])
        self.assertEqual((row["planned"], row["approved"], row["pending"]), (0, 0, 0))
        obs = row["observation"]
        self.assertEqual([r["rank"] for r in obs["items"] if r["view"] == "watch"], [1, 3])
        self.assertEqual(obs["status"], "done")
        self.part()["observation"]["items"][0]["rank"] = 2
        self.assertIsNone(observation.public(self.part()))

    def test_retreat_and_existing_filters(self):
        t = self.job
        t.screen["regime"].update(state="弱势", emotion=dict(stage="退潮", position_cap=0))
        t.cfg["screener"]["freeze_committee_top"] = 1
        t.cands[1]["score"] = 0
        with patch.object(broker, "get_positions", side_effect=[[t.cands[0]], []]):
            self.assertFalse(t.run_close().get("error"))
        self.assertEqual([x["rank"] for x in self.part()["observation"]["items"]], [3])
        self.start.assert_not_called()

    def test_settings_missing_data_and_manual_close_do_not_spend(self):
        t = self.job
        t.screen["regime"]["index"] = {}
        t.run_close()
        t.screen["regime"] = frozen()
        t.run_close()  # 旧批次不能因为修复了行情而补跑
        daily.run_daily_close(checkpoint={})
        daily.run_daily_close(force=True)
        t.screen["account"] = "live"
        daily._close_one("live", checkpoint={}, save_checkpoint=lambda: None, batch=committee.ReviewBatch())
        t.screen["account"] = "paper"
        t.cfg["screener"]["committee_top"] = 0
        t.checkpoint.clear()
        t.run_close()
        self.chat.assert_not_called()
        self.start.assert_not_called()

    def test_checkpoint_failure_stops_before_first_paid_request(self):
        def save():
            if self.job.checkpoint.get("accounts", {}).get("paper", {}).get("observation"):
                raise OSError("offline")
        with self.assertRaises(daily.CheckpointError):
            daily.run_daily_close(checkpoint=self.job.checkpoint, save_checkpoint=save)
        self.chat.assert_not_called()

    def test_after_deadline_or_no_market_data(self):
        with patch.object(market, "now", return_value=market.now().replace(hour=17, minute=0)):
            self.job.run_close()
        self.assertEqual(self.part()["observation"]["status"], "skipped")
        self.chat.assert_not_called()
        self.assertFalse(observation.eligible(dict(self.job.screen, regime=dict(frozen(), risk_error="行情缺失"))))

    def test_recheck_authority_before_second_role(self):
        def revoke(*args):
            self.job.cfg["ai"]["accounts"] = []
            return self.vote(*args)
        self.chat.side_effect = revoke
        self.job.run_close()
        self.assertEqual(self.chat.call_count, 1)
        self.assertEqual(self.part()["observation"]["status"], "skipped")
        self.assertFalse(self.part()["observation"]["items"])

    def test_402_one_alert_no_paid_retry(self):
        error = HTTPError("offline", 402, "offline", {}, None)
        self.addCleanup(error.close)
        self.chat.side_effect = error
        self.job.run_close()
        self.job.run_close()
        self.assertEqual(self.chat.call_count, 1)
        self.assertEqual(self.fail.call_count, 1)
        self.assertIn("402", observation.public(self.part())["reason"])
        self.assertFalse(self.part()["picked"])

    def test_invalid_vote_and_interrupted_checkpoint(self):
        self.chat.side_effect = lambda *a: '{"sz000001":{"view":"watch","authorized":true}}'
        self.job.run_close()
        self.assertEqual(self.part()["observation"]["status"], "error")
        self.part().update(complete=False, observation=dict(status="running", planned=3, items=[]))
        self.assertTrue(close_job._restore_finished({"checkpoint": self.job.checkpoint}, self.job.cfg, market.now()))
        self.job.run_close()
        self.assertEqual(self.chat.call_count, 1)
        self.assertIn("中断", self.part()["observation"]["reason"])
        self.assertFalse(self.part()["results"])


class Reconsider(Base):
    sym = "sz000001"
    timer = "内置定时(10分钟)"

    def mock(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        super().setUp()
        now = datetime(2026, 12, 14, 10, tzinfo=market.CN_TZ)
        self.mock(market, "now", return_value=now)
        self.mock(agent.time, "time", return_value=now.timestamp())
        self.mock(llm, "_last_call", new={})
        self.mock(llm, "enabled", return_value=True)
        self.mock(operations, "success")
        self.mock(operations, "failure")
        self.chat = self.mock(llm, "chat", return_value='{"actions":[]}')
        self.start = self.mock(committee, "run_async", return_value=dict(run_id=55, started=True))
        self.live = self.mock(broker, "create_live_order")
        config.save_config({"committee": {"required_for_buy": True, "auto_run_builtin": True}})
        t = now.replace(day=11, hour=15, minute=29).timestamp()
        cand = dict(symbol=self.sym, name="样本", score=9, rank=1)
        screen = dict(account="paper", regime=frozen(), screen_id=32, ts_epoch=t,
                      ts="12-11 15:29", candidates=[cand])
        item = dict(cand, view="watch", strength="高分", risk="量能待确认")
        self.part = dict(screen=dict(screen), started_at=t, picked=[], results={}, complete=True,
                         observation=dict(planned=1, items=[item], status="done"))
        self.mock(screener, "latest_candidates", side_effect=lambda n, a: screen if a == "paper" else None)
        self.mock(close_job, "read_state", return_value=dict(status="done", checkpoint={
            "account_order": ["paper"], "accounts": {"paper": self.part}}))
        self.buy = dict(action="buy", symbol=self.sym, confidence=.95, accounts=["paper"], shares=100)

    def hint(self):
        return agent.build_context(session_recheck=True).get("observation_recheck")

    def test_recovery_only_timed_once_even_if_hold(self):
        self.assertFalse(self.hint()["authorized"])
        self.assertNotIn("量能待确认", str(self.hint()))
        self.assertNotIn("observation_recheck", llm.decide("manual"))
        self.assertEqual(llm.decide(self.timer)["observation_recheck"]["symbols"], [self.sym])
        self.assertNotIn("observation_recheck", llm.decide(self.timer))
        self.start.assert_not_called()

    def test_fresh_review_never_queues_execution(self):
        self.chat.return_value = json.dumps({"actions": [self.buy, self.buy]})
        result = llm.decide(self.timer)
        self.assertEqual([a["status"] for a in result["actions"]], ["committee_running", "rejected"])
        self.start.assert_called_once_with(self.sym, "paper", "open", trigger="观察池正式复核")
        self.assertFalse(db.all("SELECT id FROM trades"))
        self.live.assert_not_called()

    def test_cap_price_age_identity_and_view(self):
        REGIME["position_cap"] = 0
        self.assertIsNone(self.hint())
        REGIME["position_cap"] = .8
        PRICES[self.sym] = dict(fake_quote(self.sym), time="20261211150000", date="20261211")
        self.assertIsNone(self.hint())
        PRICES.clear()
        self.part["screen"]["screen_id"] = 45
        self.assertIsNone(self.hint())
        self.part["screen"]["screen_id"] = 32
        self.part["observation"]["items"][0]["view"] = "skip"
        self.assertIsNone(self.hint())

    def test_rank_outside_default_context_stays_visible_only_in_observation(self):
        screen = self.part["screen"]
        self.part["observation"]["items"][0]["rank"] = 11
        original = dict(screen["candidates"][0], rank=11)
        screen["candidates"] = [dict(original, rank=i, symbol="sz%06d" % (i+100))
                                for i in range(1, 11)] + [original]
        with patch.object(screener, "latest_candidates", side_effect=lambda n, a:
                          dict(screen, candidates=screen["candidates"][:n]) if a == "paper" else None):
            ctx = agent.build_context(session_recheck=True)
        self.assertEqual(len(ctx["candidates"]["paper"]["items"]), 10)
        self.assertIn(self.sym, ctx["observation_recheck"]["quotes"])

    def test_recheck_does_not_bypass_existing_gates(self):
        hint = self.hint()
        self.assertIsNotNone(hint)
        for accounts in (None, ["live"], ["paper", "live"]):
            buy = dict(self.buy, accounts=accounts)
            if accounts is None:
                buy.pop("accounts")
            r = agent.apply_decision({"actions": [buy]}, observation_recheck=hint)
            self.assertTrue(all(a["status"] == "rejected" for a in r["actions"]))
        REGIME["position_cap"] = 0
        r = agent.apply_decision({"actions": [self.buy]}, observation_recheck=hint)
        self.assertEqual(r["actions"][0]["status"], "rejected")
        self.start.assert_not_called()
        self.live.assert_not_called()
        self.assertFalse(db.all("SELECT id FROM trades"))
