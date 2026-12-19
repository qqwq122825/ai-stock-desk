"""收盘故障恢复：离线、临时数据目录，不访问生产数据或模型。"""
import copy
import datetime
import json
import tempfile
import types
import unittest
from urllib.error import HTTPError
from pathlib import Path
from unittest.mock import Mock, patch

# Must initialise the existing test sandbox before importing application modules.
from test_core import Base, config, db, SENT
from core import daily, engine, llm, market


class InlineThread:
    def __init__(self, target, args=(), kwargs=None, **unused):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


class TestCloseRecoveryScheduler(unittest.TestCase):
    def setUp(self):
        from core import close_job
        self.job = close_job
        tmp = tempfile.TemporaryDirectory(prefix="close_recovery_test_")
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.now = datetime.datetime(2026, 11, 30, 15, 5, tzinfo=market.CN_TZ)
        self.day = self.now.strftime("%Y%m%d")
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg["ai"].update(accounts=["paper"], llm_enabled=True, llm_api_key="FIXTURE_ONLY")
        self.cfg["screener"]["auto_daily"] = True
        self.mon = types.SimpleNamespace(status={})
        self.success = {"approved": [], "reviewed": [], "errors": []}
        self.failure = {"approved": [], "reviewed": [], "errors": ["fixture: HTTP 402"]}
        self.run = self._patch(daily, "run_daily_close", return_value=self.success)
        self.probe = self._patch(llm, "test_connection", return_value={"ok": True, "results": []})
        self._patch(llm, "enabled", return_value=True)
        self._patch(close_job, "DATA_DIR", str(self.directory))
        self._patch(close_job.threading, "Thread", InlineThread)
        self._patch(close_job.market, "now", side_effect=lambda: self.now)
        self._patch(close_job.market, "is_trading_day", return_value=True)
        self._patch(close_job, "load_config", return_value=self.cfg)

    def _patch(self, target, name, *args, **kwargs):
        p = patch.object(target, name, *args, **kwargs)
        value = p.start()
        self.addCleanup(p.stop)
        return value

    def poll(self, minutes=0, monitor=None):
        self.now += datetime.timedelta(minutes=minutes)
        self.job.poll(monitor or self.mon, self.now, self.cfg)

    def state(self):
        return self.job.read_state(self.day)

    def test_only_success_writes_done_and_restart_does_not_duplicate(self):
        self.poll()
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.state()["status"], "done")
        self.assertEqual((self.directory / "daily_close.done").read_text().strip(), self.day)
        self.poll(minutes=11, monitor=types.SimpleNamespace(status={}))
        self.assertEqual(self.run.call_count, 1)
        self.probe.assert_not_called()
        self.assertFalse(self.job.busy())

    def test_failure_then_recharge_resumes_only_after_backoff(self):
        self.run.side_effect = [self.failure, self.success]
        self.poll()
        self.assertFalse((self.directory / "daily_close.done").exists())
        self.assertEqual(self.state()["status"], "retry_wait")
        self.assertEqual(self.state()["attempts"], 1)
        self.poll(minutes=9)
        self.assertEqual(self.run.call_count, 1)
        self.probe.assert_not_called()
        self.poll(minutes=1, monitor=types.SimpleNamespace(status={}))
        self.probe.assert_called_once()
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.state()["status"], "done")

    def test_failed_short_probe_does_not_reopen_committee(self):
        self.run.return_value = self.failure
        self.probe.return_value = {"ok": False, "results": [{"ok": False, "code": 402}]}
        self.poll()
        self.poll(minutes=10)
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.state()["attempts"], 1)
        self.assertEqual(self.state()["probes"], 1)
        self.assertFalse((self.directory / "daily_close.done").exists())

    def test_402_spreads_remaining_checks_and_resumes_after_late_recharge(self):
        self.run.side_effect = [self.failure, self.success]
        self.probe.side_effect = [{"ok": False, "results": [{"code": 402}]}] * 4 + [{"ok": True}]
        self.poll()
        self.poll(minutes=10)
        self.assertEqual(self.state()["probe_interval"], 19 * 60)
        self.poll(minutes=18, monitor=types.SimpleNamespace(status={}))
        self.assertEqual(self.probe.call_count, 1)
        self.poll(minutes=1)
        for _ in range(2):
            self.poll(minutes=19)
        self.assertEqual(self.run.call_count, 1)
        self.poll(minutes=19, monitor=types.SimpleNamespace(status={}))
        self.assertEqual(self.now.strftime("%H:%M"), "16:31")
        self.assertEqual(self.state()["status"], "done")
        self.assertNotIn("probe_code", self.state())
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.probe.call_count, 5)

    def test_402_budget_and_final_probe_success_with_new_failure(self):
        for ok in (False, True):
            with self.subTest(last_probe_ok=ok):
                self.now = self.now.replace(hour=15, minute=5)
                self.job._save(dict(version=1, day=self.day, status="retry_wait", attempts=1,
                                    probes=0, next_retry=self.now.timestamp()+600, checkpoint={}))
                self.run.reset_mock()
                self.run.return_value = self.failure
                self.probe.reset_mock()
                self.probe.side_effect = ([{"ok": False, "results": [{"code": 402}]}] * 5
                                          + [{"ok": ok, "results": [{"code": 200 if ok else 402}]}])
                for _ in range(116):
                    self.poll(minutes=1)
                self.assertEqual(self.probe.call_count, 6)
                self.assertEqual(self.run.call_count, int(ok))
                self.assertEqual(self.state()["status"], "exhausted")
                self.assertEqual(self.state()["next_retry"], 0)
                self.assertEqual(self.state().get("probe_code"), None if ok else 402)

    def test_mixed_errors_after_402_reserve_last_probe_across_restarts(self):
        self.run.side_effect = [self.failure, self.success]
        stamps = []
        def connect(*, committee_only):
            self.assertTrue(committee_only)
            stamps.append(self.now.strftime("%H:%M"))
            code = 200 if stamps[-1] >= "16:35" else [402, 429, None, 503, 429, 503][len(stamps)-1]
            return {"ok": code == 200, "results": [{"code": code, "message": "PRIVATE_TEST"}]}
        self.probe.side_effect = connect
        for n in range(121):
            self.poll(int(n > 0), monitor=types.SimpleNamespace(status={}))
            st = self.state()
            if 1 < st["probes"] < 6:
                self.assertNotIn("probe_code", st)
                self.assertTrue(st["balance_pending"])
                self.assertEqual(st["probe_interval"], 19*60)
                self.assertEqual(self.run.call_count, 1)
            self.assertNotIn("PRIVATE_TEST", json.dumps(st))
        self.assertEqual(stamps, ["15:15", "15:34", "15:53", "16:12", "16:31", "16:50"])
        self.assertEqual((st["status"], st["attempts"], st["probes"]), ("done", 2, 6))
        self.assertNotIn("balance_pending", st)
        self.assertNotIn("probe_interval", st)

    def test_success_followed_by_other_error_returns_to_ten_minutes(self):
        self.run.side_effect = [self.failure, self.failure, self.success]
        self.probe.side_effect = [{"ok":False, "results":[{"code":402}]}, {"ok":True},
                                  {"ok":False, "results":[{"code":429}]}, {"ok":True}]
        for delay in (0, 10, 19, 10):
            self.poll(delay)
        self.assertNotIn("balance_pending", self.state())
        self.assertNotIn("probe_interval", self.state())
        self.assertEqual(self.state()["next_retry"], self.now.timestamp()+600)
        self.poll(10)
        self.assertEqual(self.state()["status"], "done")

    def test_legacy_402_survives_market_and_ledger_failures_without_model_calls(self):
        self.market_failure()
        st = self.state()
        st.update(probes=1, probe_code=402)
        self.job._save(st)
        with patch.object(self.job, "_restore_finished", side_effect=OSError("PRIVATE_TEST")):
            self.poll(29)
        st = self.state()
        self.assertEqual(st["next_retry"], self.now.timestamp() + 19 * 60)
        self.assertNotIn("probe_code", st)
        self.assertNotIn("PRIVATE_TEST", json.dumps(st))
        with patch.object(self.job.committee, "required_market_data",
                          side_effect=self.job.committee.MarketDataUnavailable()):
            for n in range(4):
                self.poll(19)
                st = self.state()
                self.assertEqual(st["probes"], n+3)
        self.assertEqual((st["status"], st["next_retry"]), ("exhausted", 0))
        self.probe.assert_not_called()
        self.run.assert_not_called()

    def test_non_402_does_not_use_balance_schedule_or_save_error_text(self):
        self.run.return_value = self.failure
        self.probe.return_value = {"ok": False, "results": [{"code": 429, "message": "FIXTURE 402"}]}
        self.poll()
        self.poll(minutes=10)
        self.assertEqual(self.state()["next_retry"], self.now.timestamp()+600)
        self.assertNotIn("probe_code", self.state())
        self.assertNotIn("FIXTURE", json.dumps(self.state()))

    def market_failure(self):
        part = {"picked": [{"symbol": s} for s in ("sz000001", "sz000002", "sz000003")],
                "results": {"sz000001": {"status": "approved"}},
                "summary": {"failure_kinds": {"sz000001": "market", "sz000002": "market",
                                               "sz000004": "market"}}}
        self.job._save(dict(version=1, day=self.day, status="retry_wait", attempts=1,
                            probes=0, next_retry=self.now.timestamp(),
                            checkpoint={"account_order": ["paper"], "accounts": {"paper": part}}))

    def test_recheck_only_unfinished_failed_market_data_before_model(self):
        self.market_failure()
        failure = self.job.committee.MarketDataUnavailable()
        with patch.object(self.job.committee, "required_market_data", side_effect=[failure, ({}, [])]) as quotes:
            self.poll()
            self.probe.assert_not_called()
            self.run.assert_not_called()
            self.assertEqual(self.state()["probes"], 1)
            self.poll(minutes=10)
            self.probe.assert_called_once_with(committee_only=True)
            self.run.assert_called_once()
            self.assertEqual(self.state()["status"], "done")
            self.assertEqual([c.args[0] for c in quotes.call_args_list], ["sz000002", "sz000002"])

    def test_continuous_market_failure_uses_same_budget_no_model_calls(self):
        self.market_failure()
        with patch.object(self.job.committee, "required_market_data",
                          side_effect=self.job.committee.MarketDataUnavailable()) as quotes:
            for _ in range(8):
                self.poll(minutes=10)
        self.assertEqual(quotes.call_count, self.job.MAX_PROBES)
        self.assertEqual(self.state()["status"], "exhausted")
        self.probe.assert_not_called()
        self.run.assert_not_called()

    def test_recheck_ending_after_cutoff_never_calls_model(self):
        self.market_failure()
        def late(sym):
            self.now = self.now.replace(hour=17)
        with patch.object(self.job.committee, "required_market_data", side_effect=late):
            self.poll()
        self.assertEqual(self.state()["status"], "exhausted")
        self.probe.assert_not_called()
        self.run.assert_not_called()

    def test_actual_attempts_are_bounded(self):
        self.run.return_value = self.failure
        self.poll()
        for _ in range(5):
            self.poll(minutes=10)
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(self.state()["status"], "exhausted")
        self.assertFalse((self.directory / "daily_close.done").exists())

    def test_probe_attempts_are_bounded(self):
        self.run.return_value = self.failure
        self.probe.return_value = {"ok": False, "results": []}
        self.poll()
        for _ in range(8):
            self.poll(minutes=10)
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.probe.call_count, 6)
        self.assertEqual(self.state()["status"], "exhausted")

    def test_old_done_without_checkpoint_is_not_blindly_replayed(self):
        (self.directory / "daily_close.done").write_text(self.day)
        self.poll()
        self.run.assert_not_called()
        self.probe.assert_not_called()
        self.assertNotIn("完成：", self.mon.status.get("daily", ""))

    def test_corrupt_state_fails_closed(self):
        path = Path(self.job.state_path(self.day))
        path.write_text("{broken", encoding="utf-8")
        self.poll()
        self.run.assert_not_called()
        self.probe.assert_not_called()
        self.assertEqual(path.read_text(), "{broken")
        self.assertFalse((self.directory / "daily_close.done").exists())

    def test_window_nontrading_and_disabled_do_not_run(self):
        for hour, minute in ((9, 30), (15, 4), (17, 0), (20, 0)):
            self.now = self.now.replace(hour=hour, minute=minute)
            self.poll()
        self.now = self.now.replace(hour=15, minute=5)
        with patch.object(self.job.market, "is_trading_day", return_value=False):
            self.poll()
        self.cfg["screener"]["auto_daily"] = False
        self.poll()
        self.run.assert_not_called()
        self.probe.assert_not_called()

    def test_deferred_worker_prevents_duplicate_scheduling(self):
        queued = []

        class DeferredThread(InlineThread):
            def start(self):
                queued.append(self.target)

        with patch.object(self.job.threading, "Thread", DeferredThread):
            self.poll()
            self.poll()
        self.assertEqual(len(queued), 1)
        self.assertTrue(self.job.busy())
        try:
            queued[0]()
        finally:
            if self.job.busy():
                self.job._lock.release()
        self.assertEqual(self.run.call_count, 1)
        self.assertFalse(self.job.busy())

    def test_other_process_lock_prevents_execution(self):
        with patch.object(self.job.fcntl, "flock", side_effect=BlockingIOError):
            self.poll()
        self.run.assert_not_called()
        self.probe.assert_not_called()
        self.assertFalse(self.job.busy())

    def test_checkpoint_write_failure_prevents_model_work(self):
        with patch.object(self.job.os, "replace", side_effect=PermissionError("fixture")):
            self.poll()
        self.run.assert_not_called()
        self.probe.assert_not_called()
        self.assertFalse((self.directory / "daily_close.done").exists())
        self.assertFalse(self.job.busy())

    def test_interrupted_running_checkpoint_is_resumed_not_assumed_complete(self):
        st = {"version": 1, "day": self.day, "status": "running", "attempts": 1,
              "probes": 0, "next_retry": self.now.timestamp() + 600,
              "checkpoint": {"account_order": ["paper"], "accounts": {}}}
        Path(self.job.state_path(self.day)).write_text(json.dumps(st))
        self.poll()
        self.run.assert_not_called()
        self.poll(minutes=10)
        self.probe.assert_called_once()
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.kwargs["checkpoint"], st["checkpoint"])
        self.assertEqual(self.state()["status"], "done")

    def test_probe_crossing_window_cannot_start_actual_work(self):
        self.run.return_value = self.failure
        self.now = self.now.replace(hour=16, minute=49)
        self.poll()

        def probe(*, committee_only):
            self.assertTrue(committee_only)
            self.now = self.now.replace(hour=17, minute=0)
            return {"ok": True, "results": []}

        self.probe.side_effect = probe
        self.poll(minutes=10)
        self.assertEqual(self.run.call_count, 1)
        self.assertFalse((self.directory / "daily_close.done").exists())

    def test_noop_poll_does_not_block_idle_restart(self):
        self.poll()  # finished job
        with patch.object(self.job.threading, "Thread") as thread:
            self.poll()
        thread.assert_not_called()
        self.assertFalse(self.job.busy())
        # Waiting for a future retry is also idle, not an active worker.
        st = self.state()
        st.update(status="retry_wait", next_retry=self.now.timestamp() + 600)
        Path(self.job.state_path(self.day)).write_text(json.dumps(st))
        with patch.object(self.job.threading, "Thread") as thread:
            self.poll()
        thread.assert_not_called()
        self.assertFalse(self.job.busy())

    def test_disabled_or_unauthorized_recovery_is_idle_without_thread(self):
        self.run.return_value = self.failure
        self.poll()
        self.now += datetime.timedelta(minutes=10)
        with patch.object(self.job.threading, "Thread") as thread, \
                patch.object(llm, "enabled", return_value=False):
            self.poll()
        thread.assert_not_called()
        self.assertFalse(self.job.busy())
        self.cfg["ai"]["accounts"] = []
        with patch.object(self.job.threading, "Thread") as thread:
            self.poll()
        thread.assert_not_called()
        self.assertFalse(self.job.busy())
        self.probe.assert_not_called()
        self.assertEqual(self.run.call_count, 1)

    def test_quote_error_does_not_starve_daily_recovery(self):
        from core import operations
        calls = []
        mon = types.SimpleNamespace(
            status={"loops": 0}, _last_refresh=0,
            stop_flag=Mock(),
            daily_close=Mock(side_effect=lambda *args: calls.append("daily")),
            check_restart=Mock(side_effect=lambda *args: calls.append("restart")),
            premarket_brief=Mock(),
        )
        mon.stop_flag.is_set.side_effect = [False, True]

        def broken_tick(*args):
            calls.append("tick")
            raise OSError("fixture-market-failure")

        mon.tick = Mock(side_effect=broken_tick)
        with patch.object(engine, "load_config", return_value=self.cfg), \
                patch.object(engine.market, "is_market_open", return_value=False), \
                patch.object(engine.market, "session_label", return_value="已收盘"), \
                patch.object(operations, "failure"):
            engine.Monitor.run(mon)
        self.assertEqual(calls[:3], ["daily", "restart", "tick"])
        mon.daily_close.assert_called_once()
        self.assertIn("fixture-market-failure", mon.status["last_error"])

    def test_running_worker_blocks_restart_without_consuming_request(self):
        restart = self.directory / "restart.request"
        restart.write_text("fixture-restart")
        with patch.object(engine, "RESTART_FLAG", str(restart)), \
                patch.object(engine.market, "is_trading_session", return_value=False), \
                patch.object(self.job, "busy", return_value=True), \
                patch.object(engine.os, "execv") as execute:
            engine.Monitor.check_restart(self.mon, self.now)
        self.assertTrue(restart.exists())
        execute.assert_not_called()


class TestDailyCheckpointRecovery(Base):
    def setUp(self):
        super().setUp()
        self.cfg = copy.deepcopy(config.load_config())
        self.cfg["ai"].update(accounts=["paper"], llm_enabled=True, llm_api_key="FIXTURE_ONLY")
        self.cfg["screener"].update(committee_top=2, committee_parallel=1, committee_min_score=0.5)
        self.cands = [{"rank": i + 1, "symbol": s, "name": s, "score": 9 - i,
                       "price": 10, "pct": 1, "reasons": []}
                      for i, s in enumerate(("sz000001", "sh600036", "sh600900"))]
        self.screen = {"screen_id": 1, "candidates": self.cands,
                       "regime": {"state": "震荡", "position_cap": 0.5}}
        self.checkpoint = {}
        self.saved = []
        fixture_now = datetime.datetime(2026, 11, 30, 15, 5, tzinfo=market.CN_TZ)
        self.patches = [patch.object(daily, "load_config", return_value=self.cfg),
                        patch.object(daily.llm, "enabled", return_value=True),
                        patch.object(daily.screener, "run", return_value=self.screen),
                        patch.object(daily.market, "now", return_value=fixture_now),
                        # Checkpoint epoch and market clock must refer to the same fixture day.
                        patch.object(daily, "time", types.SimpleNamespace(time=fixture_now.timestamp,
                                                                         sleep=daily.time.sleep))]
        self.mocks = [p.start() for p in self.patches]
        for p in self.patches:
            self.addCleanup(p.stop)
        from core import housekeeping
        p = patch.object(housekeeping, "daily", return_value={"ok": True})
        p.start(); self.addCleanup(p.stop)

    def save(self):
        self.saved.append(copy.deepcopy(self.checkpoint))

    def result(self, rid, status="approved"):
        return {"run_id": rid, "status": status, "decision": "buy" if status == "approved" else "wait",
                "summary": "fixture", "entry_max": 10.2, "stop_loss": 9.4, "target": 11.5,
                "gate_notes": []}

    def run_close(self):
        return daily.run_daily_close(checkpoint=self.checkpoint, save_checkpoint=self.save)

    def test_market_cap_is_not_relabeled_as_emotion_or_review_failure(self):
        from core import close_job
        self.screen["regime"].update(state="冰点", position_cap=0,
                                      emotion={"stage": "修复", "position_cap": 0.5})
        with patch.object(daily.committee, "run_builtin") as run:
            result = self.run_close()
            run.assert_not_called()
        title, body = next((t, b) for t, b in SENT if "收盘总结" in t)
        self.assertIn("未送审", title)
        self.assertIn("今天没有送审（大盘冰点，新开仓上限 0%）", body)
        self.assertNotIn("审核结果已保存", close_job._completed_message(result))
        self.assertTrue(self.checkpoint["accounts"]["paper"]["complete"])
        self.assertEqual(result["reviewed"], [])
        both = {"accounts": {"paper": result, "live": {"reviewed": [{"run_id": 1}]}}}
        self.assertIn("模拟盘未送审（大盘冰点，新开仓上限 0%）；实盘已审核 1 只",
                      close_job._completed_message(both))

    def test_missing_index_is_not_described_as_normal_market_timing(self):
        self.screen["regime"].update(state="冰点", position_cap=0, risk_error="沪深300指数行情缺失")
        self.assertEqual(self.run_close()["no_review_reason"], "行情数据异常，新开仓上限 0%")

    def test_emotion_zero_cap_and_no_candidates_are_distinct(self):
        reason = daily._zero_cap_reason({"state": "震荡", "position_cap": 0,
                                        "emotion": {"stage": "退潮", "position_cap": 0}})
        self.assertIn("情绪退潮", reason)
        self.cands.clear()
        self.assertEqual(self.run_close()["no_review_reason"], "本批没有候选")

    def test_summary_identifies_approval_without_promising_a_purchase(self):
        self.cfg["screener"]["committee_top"] = 1
        with patch.object(daily.committee, "run_builtin", return_value=self.result(123)):
            self.run_close()
        recap = next(body for title,body in SENT if "收盘总结" in title)
        self.assertIn("#123", recap)
        self.assertIn("批准不等于成交", recap)
        self.assertIn("可能在下个交易时段前到期", recap)
        self.assertNotIn("会自动买入", recap)

    def ten_candidates(self):
        self.cfg["screener"].update(committee_top=10, committee_parallel=3)
        self.cands[:] = [dict(self.cands[0], symbol="sz%06d" % n, rank=n) for n in range(1,11)]

    def test_isolated_quote_failure_saves_before_continuing_and_only_retries_missing(self):
        self.ten_candidates()
        self.setup_scheduler()
        seen = []
        def review(sym,*args,**kwargs):
            n = int(sym[2:])
            seen.append(n)
            if n == 6 and seen.count(6) == 1:
                raise daily.committee.MarketDataUnavailable()
            if n == 7:
                saved = self.job.read_state(self.date.strftime("%Y%m%d"))
                part = saved["checkpoint"]["accounts"]["paper"]
                self.assertEqual(part["summary"]["failure_kinds"], {"sz000006":"market"})
                self.assertEqual(len(part["results"]),5)
            return self.result(n,"rejected")
        with patch.object(daily.committee,"run_builtin",side_effect=review), \
                patch.object(daily.committee,"required_market_data",side_effect=[
                    daily.committee.MarketDataUnavailable(), ({"price":10},[{}])]) as quotes:
            st = self.tick()
            part = st["checkpoint"]["accounts"]["paper"]
            self.assertEqual(st["status"],"retry_wait")
            self.assertEqual(len(part["results"]),9)
            self.assertEqual(part["summary"]["deferred_symbols"],[])
            self.assertEqual(seen[6:], [7,8,9,10])
            self.assertEqual(self.tick(10)["status"],"retry_wait")
            self.short.assert_not_called()
            self.short.return_value={"ok":True}
            self.assertEqual(self.tick(10)["status"],"done")
            self.assertEqual([x.args[0] for x in quotes.call_args_list],["sz000006"]*2)
            self.assertEqual(sorted(seen),sorted(list(range(1,11))+[6]))
            self.assertEqual(self.mocks[2].call_count,1)
            self.assertFalse(db.one("SELECT 1 FROM orders"))
            self.assertFalse(db.one("SELECT 1 FROM trades"))

    def test_second_failure_in_serial_tail_stops_all_later_work(self):
        self.ten_candidates()
        for failure in (daily.committee.BalanceUnavailable(), daily.committee.MarketDataUnavailable(),
                        RuntimeError("unknown"), {"status":"error","summary":"fixture"}):
            with self.subTest(failure=type(failure).__name__):
                self.checkpoint={}
                calls=[]
                def review(sym,*args,**kwargs):
                    n=int(sym[2:])
                    calls.append(n)
                    if n==6: raise daily.committee.MarketDataUnavailable()
                    if n==7:
                        if isinstance(failure,Exception): raise failure
                        return failure
                    return self.result(n,"rejected")
                with patch.object(daily.committee,"run_builtin",side_effect=review):
                    out=self.run_close()
                self.assertEqual(sorted(calls),list(range(1,8)))
                self.assertEqual(out["deferred_symbols"],["sz000008","sz000009","sz000010"])
                self.assertEqual(len(out["reviewed"]),5)

    def test_cached_peer_is_not_evidence_of_market_recovery(self):
        self.ten_candidates()
        self.checkpoint = {"account_order":["paper"],"accounts":{"paper":{
            "screen":self.screen, "started_at":market.now().timestamp(), "picked":self.cands,
            "results":{self.cands[n]["symbol"]:self.result(n+1,"rejected") for n in (0,1)}}}}
        with patch.object(daily.committee,"run_builtin",side_effect=daily.committee.MarketDataUnavailable()) as run:
            out=self.run_close()
        self.assertEqual(run.call_count,1)
        self.assertEqual(len(out["deferred_symbols"]),7)

    def test_cannot_continue_if_checkpoint_fails_after_isolating_market_fault(self):
        self.ten_candidates()
        def save():
            if self.checkpoint.get("accounts",{}).get("paper",{}).get("summary"):
                raise OSError("snapshot error")
        def review(sym,*args,**kwargs):
            if sym=="sz000001": raise daily.committee.MarketDataUnavailable()
            return self.result(int(sym[2:]),"rejected")
        with patch.object(daily.committee,"run_builtin",side_effect=review) as run:
            with self.assertRaises(daily.CheckpointError):
                daily.run_daily_close(checkpoint=self.checkpoint,save_checkpoint=save)
            self.assertEqual(run.call_count,3)

    def test_real_batch_402_in_tail_does_not_fan_out_to_remaining_stocks(self):
        from core import committee,operations
        self.ten_candidates()
        self.cfg["screener"]["committee_parallel"]=2
        self.cfg["committee"]["debate_rounds"]=1
        entered=[]
        def dossier(sym,*args):
            entered.append(sym)
            if sym=="sz000002": raise committee.MarketDataUnavailable()
            return dict(account={},risk_limits={},market_regime={},fundamentals={},existing_plan=None)
        err=HTTPError("https://fixture.invalid",402,"fixture",{},None)
        self.addCleanup(err.close)
        def chat(*args):
            if "sz000003" in entered: raise err
            return json.dumps(dict(stance="中性",summary="fixture",veto=False,decision="wait"))
        with patch.object(committee,"load_config",return_value=self.cfg), \
                patch.object(committee,"build_dossier",side_effect=dossier), \
                patch.object(operations,"failure") as failed,patch.object(operations,"success"), \
                patch.object(llm,"chat",side_effect=chat):
            out=self.run_close()
        self.assertEqual(sorted(entered),["sz000001","sz000002","sz000003"])
        self.assertEqual(out["failure_kinds"],{"sz000002":"market","sz000003":"balance"})
        self.assertEqual(len(out["deferred_symbols"]),7)
        failed.assert_called_once()

    def test_isolation_never_crosses_cutoff_or_revoked_account(self):
        self.ten_candidates()
        for mode in ("cutoff", "revoked", "disabled"):
            with self.subTest(mode=mode):
                self.checkpoint = {}
                self.cfg["ai"]["accounts"] = ["paper"]
                self.cfg["screener"]["auto_daily"] = True
                self.mocks[3].return_value = self.mocks[3].return_value.replace(hour=15,minute=5)
                def save():
                    if self.checkpoint.get("accounts", {}).get("paper", {}).get("summary"):
                        if mode == "cutoff":
                            self.mocks[3].return_value = self.mocks[3].return_value.replace(hour=17)
                        elif mode == "revoked":
                            self.cfg["ai"]["accounts"] = []
                        else:
                            self.cfg["screener"]["auto_daily"] = False
                def review(sym,*args,**kwargs):
                    if sym == "sz000001":
                        raise daily.committee.MarketDataUnavailable()
                    return self.result(int(sym[2:]),"rejected")
                with patch.object(daily.committee,"run_builtin",side_effect=review) as run:
                    out = daily.run_daily_close(checkpoint=self.checkpoint,save_checkpoint=save)
                self.assertEqual(run.call_count,3)
                self.assertTrue(out["errors"])
                self.assertFalse(self.checkpoint["accounts"]["paper"].get("complete"))

    def test_missing_quotes_do_not_expand_live_or_outage_batches(self):
        self.ten_candidates()
        self.cfg["ai"]["accounts"] = ["paper","live"]
        for account in ("paper","live"):
            with self.subTest(account=account):
                def review(sym,*args,**kwargs):
                    if account=="paper" or sym=="sz000001":
                        raise daily.committee.MarketDataUnavailable()
                    return self.result(int(sym[2:]),"rejected")
                with patch.object(daily.committee,"run_builtin",side_effect=review) as run:
                    out = daily._close_one(account,checkpoint={},save_checkpoint=lambda:None,
                                           batch=daily.committee.ReviewBatch())
                self.assertEqual(run.call_count,3)
                self.assertEqual(len(out["deferred_symbols"]),7)
                self.assertEqual(len(out["reviewed"]),0 if account=="paper" else 2)

    def test_first_402_stops_three_concurrent_committees_and_reset_resumes(self):
        from core import committee, operations
        self.cfg["screener"].update(committee_top=3, committee_parallel=3)
        self.cfg["committee"]["debate_rounds"] = 4
        dossier = dict(account={}, risk_limits={}, market_regime={}, fundamentals={}, existing_plan=None)
        error = HTTPError("https://fixture.invalid", 402, "PRIVATE_FIXTURE", {}, None)
        self.addCleanup(error.close)
        with patch.object(committee, "load_config", return_value=self.cfg), \
                patch.object(committee, "build_dossier", return_value=dossier), \
                patch.object(operations, "failure") as failure, patch.object(operations, "success"), \
                patch.object(llm, "chat", side_effect=error) as chat:
            first = self.run_close()
            self.assertEqual(chat.call_count, 1)
            failure.assert_called_once()
            self.assertNotIn("_review_batch", chat.call_args.args[1])
            self.assertNotIn("PRIVATE_FIXTURE", json.dumps(self.checkpoint))
            self.assertEqual(first["failure_kinds"], {c["symbol"]: "balance" for c in self.cands})
            self.assertFalse(first["reviewed"])
            self.assertFalse(db.one("SELECT id FROM committee_runs WHERE status!='error'"))
            self.checkpoint = json.loads(json.dumps(self.checkpoint))
            chat.reset_mock()
            chat.side_effect = None
            chat.return_value = json.dumps(dict(stance="中性", summary="fixture", veto=False, decision="wait"))
            second = self.run_close()
            self.assertEqual(len(second["reviewed"]), 3)
            self.assertFalse(second["errors"])
            self.assertEqual(chat.call_count, 51)
            chat.reset_mock()
            self.run_close()
            chat.assert_not_called()
            self.assertEqual(self.mocks[2].call_count, 1)

    def test_402_mid_batch_cancels_later_roles_not_prior_results(self):
        from core import committee, operations
        self.cfg["committee"]["debate_rounds"] = 1
        dossier = dict(account={}, risk_limits={}, market_regime={}, fundamentals={}, existing_plan=None)
        roles = []
        def send(msgs, cfg):
            roles.append(cfg["_usage_source"])
            if len(roles) == 17:  # 11 roles for first symbol, then 5 analysts and first bull
                error = HTTPError("https://fixture.invalid", 402, "fixture", {}, None)
                self.addCleanup(error.close)
                raise error
            return json.dumps(dict(summary="fixture", veto=False, decision="pass"))
        with patch.object(committee, "load_config", return_value=self.cfg), \
                patch.object(committee, "build_dossier", return_value=dossier), \
                patch.object(operations, "failure"), patch.object(operations, "success"), \
                patch.object(llm, "chat", side_effect=send):
            first = self.run_close()
            self.assertEqual(len(roles), 17)
            self.assertEqual(roles[-1], "committee:bull")
            self.assertEqual(first["failure_kinds"], {"sh600036": "balance"})
            self.assertEqual(len(first["reviewed"]), 1)
            second = self.run_close()
            self.assertEqual(len(roles), 28)
            self.assertEqual(len(second["reviewed"]), 2)
            self.assertEqual(first["reviewed"][0]["run_id"], second["reviewed"][0]["run_id"])

    def test_kline_402_text_is_not_model_balance(self):
        with patch.object(market, "get_kline", side_effect=ValueError("fixture 402")), \
                patch.object(llm, "chat") as chat:
            result = self.run_close()
        self.assertEqual(result["failure_kinds"], {"sz000001": "market"})
        self.assertNotIn("fixture 402", json.dumps(self.checkpoint))
        self.assertFalse(result["reviewed"])
        chat.assert_not_called()

    def test_partial_failure_retries_only_original_failed_candidate(self):
        calls = []

        def review(sym, *args, **kwargs):
            calls.append(sym)
            if sym == "sh600036" and calls.count(sym) == 1:
                return {"status": "error", "summary": "HTTP 402"}
            return self.result(len(calls))

        with patch.object(daily.committee, "run_builtin", side_effect=review):
            first = self.run_close()
            self.assertTrue(first.get("errors"))
            # Simulate loading persisted JSON into a new process, not reusing object identity.
            self.checkpoint = json.loads(json.dumps(self.checkpoint))
            second = self.run_close()
        self.assertEqual(calls, ["sz000001", "sh600036", "sh600036"])
        self.assertNotIn("sh600900", calls)
        self.assertFalse(second.get("errors"))
        self.assertEqual(self.mocks[2].call_count, 1)
        self.assertGreaterEqual(len(self.saved), 3)

    def test_completed_wait_is_not_repeated_during_failed_peer_retry(self):
        calls = []

        def review(sym, *args, **kwargs):
            calls.append(sym)
            if sym == "sz000001":
                return self.result(1, "rejected")
            if calls.count(sym) == 1:
                raise TimeoutError("fixture")
            return self.result(2)

        with patch.object(daily.committee, "run_builtin", side_effect=review):
            self.run_close()
            self.run_close()
        self.assertEqual(calls.count("sz000001"), 1)
        self.assertEqual(calls.count("sh600036"), 2)

    def test_failed_review_summary_never_says_no_candidates_were_reviewed(self):
        with patch.object(daily.committee, "run_builtin", return_value={"status": "error", "summary": "HTTP 402"}):
            result = daily.run_daily_close()
        self.assertTrue(result["errors"])
        text = "\n".join(title + "\n" + content for title, content in SENT)
        self.assertNotIn("今天没有送审", text)
        self.assertIn("失败", text)

    def setup_scheduler(self):
        from core import close_job
        self.job = close_job
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.date = market.now()
        self.short = Mock(return_value={"ok": False, "results": [{"code": 402}]})
        for p in (patch.object(close_job, "DATA_DIR", td.name),
                  patch.object(close_job, "load_config", return_value=self.cfg),
                  patch.object(llm, "test_connection", self.short),
                  patch.object(market, "now", side_effect=lambda: self.date)):
            p.start()
            self.addCleanup(p.stop)

    def tick(self, minutes=0):
        # 新监控对象，进度只从磁盘读取；保留实际调度、数据库、选股检查点和汇总流程。
        self.date += datetime.timedelta(minutes=minutes)
        self.job._run(types.SimpleNamespace(status={}), self.date)
        return self.job.read_state(self.date.strftime("%Y%m%d"))

    def receipt(self, sym, account="paper", intent="open", status="rejected", offset=60):
        t = self.date.timestamp() + offset
        final = self.result(99, status)
        final.update(reasoning="PRIVATE_TEST", status="untrusted")
        return db.run("INSERT INTO committee_runs(ts,symbol,account,intent,status,decision,finished_at,final) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (t, sym, account, intent, status, final["decision"], t+1, json.dumps(final)))

    def test_all_finished_on_disk_needs_no_market_or_balance_check(self):
        self.setup_scheduler()
        with patch.object(daily.committee, "run_builtin", side_effect=daily.committee.MarketDataUnavailable()) as run, \
                patch.object(daily.committee, "required_market_data") as quotes:
            self.tick()
            first = self.receipt("sz000001", status="approved")
            self.receipt("sh600036")
            self.assertEqual(self.tick(9)["status"], "retry_wait")
            st = self.tick(1)
            self.assertEqual((st["status"], st["probes"]), ("done", 0))
            part = st["checkpoint"]["accounts"]["paper"]
            self.assertEqual(part["results"]["sz000001"]["run_id"], first)
            self.assertEqual(self.job._batch_counts(part)[0]["wait"], 1)
            self.assertNotIn("PRIVATE_TEST", json.dumps(st))
            self.assertIn("未测试模型连接", SENT[-1][1])
            self.tick(20)
            quotes.assert_not_called()
            self.short.assert_not_called()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(self.mocks[2].call_count, 1)
            self.assertFalse(db.one("SELECT 1 FROM trades"))
            self.assertFalse(db.one("SELECT 1 FROM orders"))

    def test_committee_balance_then_only_transient_errors_and_late_success(self):
        self.setup_scheduler()
        self.short.side_effect = [{"ok":False, "results":[{"code":c}]} for c in (429, None, 503, 429, None)] + [{"ok":True}]
        with patch.object(daily.committee, "run_builtin", side_effect=[
                daily.committee.BalanceUnavailable(), self.result(101, "rejected")]) as review:
            self.tick()
            for delay in (10, 19, 19, 19, 19):
                st = self.tick(delay)
                self.assertTrue(st["balance_pending"])
                self.assertNotIn("probe_code", st)
                self.assertEqual(st["probe_interval"], 19 * 60)
                self.assertEqual(review.call_count, 1)
            self.receipt("sz000001")
            self.tick(18)
            self.assertEqual(self.short.call_count, 5)
            st = self.tick(1)
            self.assertEqual(self.date.strftime("%H:%M"), "16:50")
            self.assertEqual((st["status"], st["attempts"], st["probes"]), ("done", 2, 6))
            self.assertNotIn("balance_pending", st)
            self.assertEqual([c.args[0] for c in review.call_args_list], ["sz000001","sh600036"])
            self.assertEqual(self.mocks[2].call_count, 1)
            self.assertFalse(db.one("SELECT 1 FROM orders"))
            self.assertFalse(db.one("SELECT 1 FROM trades"))

    def test_402_partial_saved_before_probe_then_only_remaining_symbol(self):
        self.setup_scheduler()
        with patch.object(daily.committee, "run_builtin", side_effect=[
                daily.committee.BalanceUnavailable(), self.result(100, "rejected")]) as run:
            self.tick()
            self.receipt("sz000001")
            st = self.tick(10)
            part = st["checkpoint"]["accounts"]["paper"]
            self.assertEqual(self.job._batch_counts(part)[1], ["sh600036"])
            self.assertEqual(st["probe_code"], 402)
            self.assertEqual(run.call_count, 1)
            self.short.return_value = {"ok": True}
            self.tick(18)
            self.assertEqual(self.short.call_count, 1)
            self.assertEqual(self.tick(1)["status"], "done")
            self.assertEqual([c.args[0] for c in run.call_args_list], ["sz000001", "sh600036"])
            self.assertEqual(self.tick(10)["probes"], 2)

    def test_restore_does_not_use_other_account_old_or_replaced_rows(self):
        self.setup_scheduler()
        with patch.object(daily.committee, "run_builtin", side_effect=daily.committee.BalanceUnavailable()):
            self.tick()
            self.receipt("sz000001", status="approved")
            self.receipt("sz000001", status="error", offset=80)
            self.receipt("sh600036", account="live")
            self.receipt("sh600036", offset=-10)
            self.receipt("sh600900")
            st = self.tick(10)
            self.assertEqual(st["checkpoint"]["accounts"]["paper"]["results"], {})
            self.receipt("sh600036", intent="add")
            self.receipt("sz000001", offset=2000)
            st = self.tick(19)
            self.assertEqual(st["checkpoint"]["accounts"]["paper"]["results"], {})
            self.assertEqual(self.short.call_count, 1)  # 未来时间的回执不能当作已完成，也不盲目探测。
            self.assertEqual(st["probes"], 2)

    def test_conflicting_decision_is_not_replayed(self):
        self.setup_scheduler()
        with patch.object(daily.committee, "run_builtin", side_effect=daily.committee.BalanceUnavailable()) as run:
            self.tick()
            rid = self.receipt("sz000001")
            db.run("UPDATE committee_runs SET decision='buy' WHERE id=?", (rid,))
            st = self.tick(10)
            self.assertEqual(st["checkpoint"]["accounts"]["paper"]["results"], {})
            self.assertEqual(st["status"], "retry_wait")
            self.short.assert_not_called()
            self.assertEqual(run.call_count, 1)

    def test_db_outage_bounded_and_no_probe_or_replay(self):
        self.setup_scheduler()
        with patch.object(daily.committee, "run_builtin", side_effect=daily.committee.BalanceUnavailable()) as run:
            self.tick()
            with patch.object(daily, "finished_reviews", side_effect=OSError("PRIVATE_TEST")):
                for _ in range(7):
                    st = self.tick(10)
            self.assertEqual((st["status"], st["probes"]), ("exhausted", 6))
            self.assertNotIn("PRIVATE_TEST", json.dumps(st))
            self.short.assert_not_called()
            self.assertEqual(run.call_count, 1)

    def test_authorization_revoked_or_cutoff_during_database_check(self):
        self.setup_scheduler()
        with patch.object(daily.committee, "run_builtin", side_effect=daily.committee.BalanceUnavailable()) as run:
            self.tick()
            with patch.object(daily, "finished_reviews", side_effect=lambda *a: self.cfg["ai"].update(accounts=[]) or {}):
                self.tick(10)
            self.cfg["ai"]["accounts"] = ["paper"]
            def late(*a):
                self.date = self.date.replace(hour=17)
                return {}
            with patch.object(daily, "finished_reviews", side_effect=late):
                self.assertEqual(self.tick(1)["status"], "exhausted")
            self.short.assert_not_called()
            self.assertEqual(run.call_count, 1)

    def test_actual_committee_pipeline_402_until_1625_with_disk_resume(self):
        from core import committee, operations
        self.setup_scheduler()
        self.cfg["screener"].update(committee_top=3, committee_parallel=3)
        self.cfg["committee"]["debate_rounds"] = 4
        dossier = dict(account={}, risk_limits={}, market_regime={}, fundamentals={}, existing_plan=None)
        self.short.side_effect = lambda **kw: {"ok": self.date.hour == 16 and self.date.minute >= 25,
                                               "results": [{"code": 402 if self.date.hour < 16 or
                                                            self.date.minute < 25 else 200}]}
        err = HTTPError("https://fixture.invalid", 402, "fixture", {}, None)
        self.addCleanup(err.close)
        with patch.object(committee, "load_config", return_value=self.cfg), \
                patch.object(committee, "build_dossier", return_value=dossier), \
                patch.object(operations, "failure"), patch.object(operations, "success"), \
                patch.object(llm, "chat", side_effect=err) as chat:
            self.tick()
            self.assertEqual(chat.call_count, 1)
            self.receipt("sz000001")
            for delay in (10, 19, 19, 19, 18):
                self.assertEqual(self.tick(delay)["status"], "retry_wait")
            self.assertEqual(chat.call_count, 1)
            chat.side_effect = None
            chat.return_value = json.dumps(dict(stance="中性", summary="fixture", veto=False, decision="wait"))
            st = self.tick(1)
            self.assertEqual(self.date.strftime("%H:%M"), "16:31")
            self.assertEqual((st["status"], st["attempts"], st["probes"]), ("done", 2, 5))
            self.assertEqual(len(st["checkpoint"]["accounts"]["paper"]["results"]), 3)
            self.tick(10)
            self.assertEqual(chat.call_count, 1 + 2*17)
            self.assertEqual(self.mocks[2].call_count, 1)
            self.assertFalse(db.one("SELECT 1 FROM trades"))
            self.assertFalse(db.one("SELECT 1 FROM orders"))

    def test_database_finalized_result_is_reused_after_checkpoint_gap(self):
        with patch.object(daily.committee, "run_builtin", return_value={"status": "error", "summary": "HTTP 402"}):
            self.run_close()
        cp = self.checkpoint["accounts"]["paper"]
        result = self.result(99, "rejected")
        db.run("INSERT INTO committee_runs(ts,symbol,account,intent,status,decision,finished_at,final) "
               "VALUES(?,?,?,?,?,?,?,?)",
               (cp["started_at"] + 1, "sz000001", "paper", "open", "rejected", "wait",
                cp["started_at"] + 2, json.dumps(result)))
        self.mocks[3].return_value += datetime.timedelta(minutes=10)
        with patch.object(daily.committee, "run_builtin", return_value=self.result(100)) as run:
            self.run_close()
        self.assertEqual([call.args[0] for call in run.call_args_list], ["sh600036"])
        self.assertEqual(cp["results"]["sz000001"]["status"], "rejected")

    def test_checkpoint_save_failure_stops_before_any_committee_request(self):
        with patch.object(daily.committee, "run_builtin") as run:
            with self.assertRaises(daily.CheckpointError):
                daily.run_daily_close(checkpoint={}, save_checkpoint=lambda: (_ for _ in ()).throw(
                    PermissionError("fixture")))
        run.assert_not_called()

    def test_failed_batch_does_not_start_later_candidates_until_recovery(self):
        with patch.object(daily.committee, "run_builtin", return_value={"status": "error", "summary": "HTTP 402"}) as run:
            result = self.run_close()
        self.assertEqual([call.args[0] for call in run.call_args_list], ["sz000001"])
        self.assertEqual(len(result["errors"]), 2)
        self.assertIn("尚未审核", result["errors"][1])
        self.assertEqual(result["deferred_symbols"], ["sh600036"])

    def test_deferred_excludes_later_saved_receipts_on_retry(self):
        with patch.object(daily.committee,"run_builtin",return_value={"status":"error"}) as review:
            self.run_close()
            part = self.checkpoint["accounts"]["paper"]
            part["results"]["sh600036"] = self.result(31,"rejected")
            second = self.run_close()
        self.assertEqual(review.call_count,2)
        self.assertEqual(second["deferred_symbols"],[])
        self.assertEqual(len(second["errors"]),1)
        self.assertEqual(part["results"]["sh600036"]["run_id"],31)

    def test_save_failure_after_first_result_does_not_start_later_batch(self):
        def fail_after_result():
            cp = self.checkpoint.get("accounts", {}).get("paper", {})
            if cp.get("results"):
                raise PermissionError("fixture")

        with patch.object(daily.committee, "run_builtin", return_value=self.result(1)) as run:
            with self.assertRaises(daily.CheckpointError):
                daily.run_daily_close(checkpoint=self.checkpoint, save_checkpoint=fail_after_result)
        self.assertEqual([c.args[0] for c in run.call_args_list], ["sz000001"])

    def test_recovery_does_not_add_newly_authorized_account(self):
        with patch.object(daily.committee, "run_builtin", return_value={"status": "error", "summary": "HTTP 402"}):
            self.run_close()
        self.cfg["ai"]["accounts"] = ["paper", "live"]
        # Even with capital, adding live permission after the original plan must not expand the recovery plan.
        db.run("UPDATE accounts SET cash=50000 WHERE id='live'")
        with patch.object(daily.committee, "run_builtin", return_value=self.result(10)) as run:
            self.run_close()
        self.assertEqual({call.args[1] for call in run.call_args_list}, {"paper"})
        self.assertEqual(self.checkpoint["account_order"], ["paper"])

    def test_revoked_account_cannot_resume_old_checkpoint(self):
        with patch.object(daily.committee, "run_builtin", return_value={"status": "error", "summary": "HTTP 402"}) as run:
            self.run_close()
            run.reset_mock()
            self.cfg["ai"]["accounts"] = []
            self.run_close()
            run.assert_not_called()

    def test_disabled_model_cannot_resume_failed_candidates(self):
        with patch.object(daily.committee, "run_builtin", return_value={"status": "error", "summary": "HTTP 402"}) as run:
            self.run_close()
            run.reset_mock()
            with patch.object(daily.llm, "enabled", return_value=False):
                self.run_close()
            run.assert_not_called()


class TestCloseRecoveryDisplay(Base):
    def test_inflight_worker_after_cutoff_is_still_running_not_failed(self):
        from core import autopilot, close_job
        now = datetime.datetime(2026, 11, 30, 17, 1, tzinfo=market.CN_TZ)
        with patch.object(autopilot.market, "now", return_value=now), \
                patch.object(autopilot.market, "is_trading_day", return_value=True), \
                patch.object(close_job, "read_state", return_value={"status": "running", "message": "运行中"}), \
                patch.object(close_job, "busy", return_value=True):
            result = autopilot.status()
        step = next(s for s in result["steps"] if s["name"] == "收盘选股 + 委员会")
        self.assertEqual(step["state"], "run")
        self.assertNotIn("需人工检查", step["note"])

    def test_failed_or_legacy_close_never_displays_completed(self):
        from core import autopilot, close_job
        now = datetime.datetime(2026, 11, 30, 16, 0, tzinfo=market.CN_TZ)
        with tempfile.TemporaryDirectory(prefix="close_display_test_") as directory, \
                patch.object(autopilot, "DATA_DIR", directory), \
                patch.object(autopilot.market, "now", return_value=now), \
                patch.object(autopilot.market, "is_trading_day", return_value=True):
            (Path(directory) / "daily_close.done").write_text("20261130")
            with patch.object(close_job, "read_state", return_value=None):
                result = autopilot.status()
                step = next(s for s in result["steps"] if s["name"] == "收盘选股 + 委员会")
                self.assertEqual(step["state"], "error")
                self.assertIn("待核实", step["note"])
            for state, expected in (("retry_wait", "retry"), ("exhausted", "error"), ("done", "done")):
                with patch.object(close_job, "read_state", return_value={"status": state, "message": "fixture"}):
                    result = autopilot.status()
                    step = next(s for s in result["steps"] if s["name"] == "收盘选股 + 委员会")
                    self.assertEqual(step["state"], expected)


if __name__ == "__main__":
    unittest.main()
