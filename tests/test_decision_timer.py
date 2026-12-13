"""模拟盘定时与异动竞争：只模拟行情、时间和模型，不启动常驻监控。"""
import threading
import time
from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from test_core import Base, agent, config, db, market
from core import engine, llm, operations


class BalanceError(Exception):
    code = 402


class Inline:
    def __init__(self, target, **kw):
        self.target = target

    def start(self):
        self.target()


class TestDecisionTimer(Base):
    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.cfg["ai"]["llm_interval_min"] = 10
        self.cfg["monitor"]["record_ticks"] = False
        self.clock = datetime(2026, 12, 14, 10, 0, tzinfo=market.CN_TZ)
        self.mon = engine.Monitor()
        self.mon._last_equity = self.clock.timestamp()
        stack = ExitStack()
        self.addCleanup(stack.close)

        def fix(obj, name, **kw):
            return stack.enter_context(patch.object(obj, name, **kw))

        fix(time, "time", side_effect=lambda: self.clock.timestamp())
        fix(market, "now", side_effect=lambda: self.clock)
        fix(llm, "enabled", return_value=True)
        fix(llm, "_last_call", new={"ts": 0})
        fix(llm, "_lock", new=threading.Lock())
        fix(llm, "threading", new=SimpleNamespace(Thread=Inline))
        fix(operations, "threading", new=SimpleNamespace(Thread=Inline))
        fix(operations, "_state", new={})
        fix(operations, "_sent", new={})
        fix(agent, "build_context", return_value={"accounts": {"paper": {}}})
        self.chat = fix(llm, "chat", return_value='{"actions":[]}')
        for method in ("check_news", "evaluate", "check_entry_watch"):
            fix(self.mon, method, return_value=None)

    def tick(self, minute, second=0, opened=True):
        self.clock = self.clock.replace(minute=minute, second=second)
        self.mon.tick(self.cfg, opened)

    def test_busy_when_due_recovers_after_402_without_burst(self):
        self.chat.side_effect = [BalanceError("402"), '{"actions":[]}']
        self.tick(0)
        self.assertEqual(operations.status()["decision"]["code"], 402)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM decisions")["n"], 0)
        self.tick(9, 57)
        with llm._lock:
            self.tick(10)
            self.tick(10, 3)
        self.tick(10, 6, opened=False)
        self.chat.assert_called_once()
        self.tick(10, 9)
        self.tick(10, 12)
        self.tick(20, 6)
        self.assertEqual(self.chat.call_count, 2)
        self.assertTrue(operations.status()["decision"]["ok"])
        self.assertEqual(db.one("SELECT COUNT(*) n FROM decisions")["n"], 1)
        for table in ("trades", "orders"):
            self.assertEqual(db.one("SELECT COUNT(*) n FROM " + table)["n"], 0)

    def test_pending_thread_reserves_slot_and_does_not_queue(self):
        queue = []

        class Pending(Inline):
            def start(self):
                queue.append(self.target)

        llm.threading.Thread = Pending
        self.assertTrue(llm.decide_async("异动"))
        self.assertFalse(llm.decide_async("定时", force=True))
        self.tick(0)
        self.assertEqual(len(queue), 1)
        self.assertEqual(self.mon._last_llm_timer, 0)
        queue.pop()()
        self.assertFalse(llm._lock.locked())
        self.assertFalse(llm.decide_async("异动"))
        self.assertFalse(llm._lock.locked())
        self.tick(0, 3)
        self.assertEqual(len(queue), 0)
        self.chat.assert_called_once()

    def test_same_tick_alert_even_if_already_finished(self):
        self.mon.evaluate.side_effect = lambda *a: llm.decide_async("异动")
        self.tick(0)
        self.mon.evaluate.side_effect = None
        self.tick(9, 57)
        self.chat.assert_called_once()
        self.tick(10)
        self.assertEqual(self.chat.call_count, 2)

    def test_worker_start_failure_releases_slot_and_leaves_timer_due(self):
        class Broken(Inline):
            def start(self):
                raise RuntimeError("no worker")

        with patch.object(llm.threading, "Thread", Broken):
            with self.assertRaisesRegex(RuntimeError, "no worker"):
                self.tick(0)
        self.assertFalse(llm._lock.locked())
        self.assertEqual(llm.last_decision_started(), 0)
        self.assertEqual(self.mon._last_llm_timer, 0)
        self.tick(0, 3)
        self.chat.assert_called_once()

    def test_disabled_and_repeated_402_keep_interval(self):
        self.chat.side_effect = BalanceError("402")
        self.cfg["ai"]["llm_interval_min"] = 0
        self.tick(0)
        self.chat.assert_not_called()
        self.cfg["ai"]["llm_interval_min"] = 10
        with patch.object(llm, "enabled", return_value=False):
            self.tick(1)
        self.chat.assert_not_called()
        for minute in (2, 3, 7, 11, 12, 13, 21):
            self.tick(minute)
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM decisions")["n"], 0)
        self.chat.side_effect = None
        self.tick(22)
        self.assertEqual(self.chat.call_count, 3)
        self.assertTrue(operations.status()["decision"]["ok"])

    def test_real_worker_late_402_no_lost_round(self):
        started, finish = threading.Event(), threading.Event()
        workers = []

        def worker(**kw):
            workers.append(threading.Thread(**kw))
            return workers[-1]

        def slow(*args):
            started.set()
            if not finish.wait(5):
                raise RuntimeError("fixture timeout")
            raise BalanceError("402")

        self.chat.side_effect = slow
        with patch.object(llm.threading, "Thread", worker):
            try:
                self.tick(0)
                self.assertTrue(started.wait(3))
                self.tick(10)
                self.assertEqual(len(workers), 1)
            finally:
                finish.set()
                for thread in workers:
                    thread.join(5)
                    self.assertFalse(thread.is_alive())
        self.assertEqual(operations.status()["decision"]["code"], 402)
        self.chat.side_effect = None
        self.tick(10, 3)
        self.assertTrue(operations.status()["decision"]["ok"])
        self.assertEqual(self.chat.call_count, 2)
