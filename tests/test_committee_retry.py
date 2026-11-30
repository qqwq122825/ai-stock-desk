"""Manual committee retries: isolated SQLite fixtures, no model or network calls."""
import threading
import time
from unittest.mock import patch

# Set the project's existing temporary data sandbox before importing the app.
from test_core import Base, db
from core import committee, llm
import app


REAL_THREAD = threading.Thread


class HoldingThread:
    """Register a background job without executing its paid work."""
    def __init__(self, target, **kwargs):
        self.target = target
        self.alive = False

    def start(self):
        # Widen the original check/create/start race deterministically enough
        # for simultaneous HTTP-handler fixtures, without starting the worker.
        time.sleep(0.01)
        self.alive = True

    def is_alive(self):
        return self.alive


class TestCommitteeRetry(Base):
    def setUp(self):
        super().setUp()
        self._patch(committee, "_running", {})
        self._patch(committee, "PROGRESS", {})
        self._patch(committee.threading, "Thread", HoldingThread)
        self._patch(llm, "enabled", return_value=True)
        self.worker = self._patch(committee, "run_builtin")
        self.trade = self._patch(committee.agent, "apply_decision")

    def _patch(self, target, name, *args, **kwargs):
        patcher = patch.object(target, name, *args, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def record(self, status="error", account="paper", symbol="sh603109", intent="open"):
        rid = committee._new_run(symbol, "fixture", account, intent, "builtin", "fixture")
        db.run("UPDATE committee_runs SET status=?,error=?,finished_at=? WHERE id=?",
               (status, "fixture: model unavailable" if status == "error" else None, 1234.0, rid))
        return rid

    def row(self, rid):
        return db.one("SELECT * FROM committee_runs WHERE id=?", (rid,))

    def rows(self):
        return db.all("SELECT * FROM committee_runs ORDER BY id")

    def test_error_creates_new_review_and_preserves_original_record(self):
        old = self.record(intent="add")
        before = self.row(old)
        result = committee.retry_run(old, "paper")
        self.assertTrue(result["started"])
        self.assertNotEqual(result["run_id"], old)
        new = self.row(result["run_id"])
        self.assertEqual((new["symbol"], new["account"], new["intent"]),
                         (before["symbol"], "paper", "add"))
        self.assertEqual(new["status"], "running")
        self.assertEqual(new["trigger"], "网页重试#%d" % old)
        self.assertEqual(self.row(old), before)
        self.worker.assert_not_called()
        self.trade.assert_not_called()

    def test_repeat_request_reuses_same_review_even_after_it_finishes(self):
        old = self.record()
        first = committee.retry_run(old, "paper")
        repeated = committee.retry_run(old, "paper")
        self.assertEqual(repeated, dict(first, started=False))
        committee._running[("paper", "sh603109")][0].alive = False
        db.run("UPDATE committee_runs SET status='approved' WHERE id=?", (first["run_id"],))
        finished_repeat = committee.retry_run(old, "paper")
        self.assertFalse(finished_repeat["started"])
        self.assertEqual(finished_repeat["run_id"], first["run_id"])
        self.assertEqual(finished_repeat.get("status"), "approved")
        self.assertEqual(len(self.rows()), 2)

    def test_latest_error_requires_explicit_retry_of_its_own_id(self):
        old = self.record()
        first = committee.retry_run(old, "paper")
        committee._running[("paper", "sh603109")][0].alive = False
        db.run("UPDATE committee_runs SET status='error',error='fixture retry failed' WHERE id=?",
               (first["run_id"],))
        stale_click = committee.retry_run(old, "paper")
        self.assertFalse(stale_click["started"])
        self.assertEqual(stale_click["run_id"], first["run_id"])
        self.assertEqual(stale_click.get("status"), "error")
        self.assertEqual(len(self.rows()), 2)
        next_try = committee.retry_run(first["run_id"], "paper")
        self.assertTrue(next_try["started"])
        self.assertEqual(self.row(next_try["run_id"])["trigger"], "网页重试#%d" % first["run_id"])

    def test_newer_review_from_another_entry_point_is_not_reopened(self):
        for status in ("approved", "rejected", "running", "error"):
            with self.subTest(status=status):
                symbol = "sh60000%d" % (len(self.rows()) + 1)
                old = self.record(symbol=symbol)
                newer = self.record(status=status, symbol=symbol)
                count = len(self.rows())
                result = committee.retry_run(old, "paper")
                self.assertFalse(result["started"])
                self.assertEqual(result["run_id"], newer)
                self.assertEqual(len(self.rows()), count)

    def test_accounts_are_isolated_and_cross_account_retry_is_rejected(self):
        paper = self.record(account="paper")
        live = self.record(account="live")
        before = self.rows()
        with self.assertRaises(ValueError):
            committee.retry_run(paper, "live")
        self.assertEqual(self.rows(), before)
        paper_retry = committee.retry_run(paper, "paper")
        live_retry = committee.retry_run(live, "live")
        self.assertNotEqual(paper_retry["run_id"], live_retry["run_id"])
        self.assertEqual(self.row(paper_retry["run_id"])["account"], "paper")
        self.assertEqual(self.row(live_retry["run_id"])["account"], "live")
        self.trade.assert_not_called()

    def test_non_error_unknown_and_invalid_account_are_rejected_without_writes(self):
        for status in ("approved", "rejected", "running", "external"):
            with self.subTest(status=status):
                rid = self.record(status=status)
                before = self.rows()
                with self.assertRaises(ValueError):
                    committee.retry_run(rid, "paper")
                self.assertEqual(self.rows(), before)
        old = self.record()
        for rid, account in ((999999, "paper"), (old, "unknown"), (old, "")):
            with self.subTest(rid=rid, account=account):
                before = self.rows()
                with self.assertRaises(ValueError):
                    committee.retry_run(rid, account)
                self.assertEqual(self.rows(), before)

    def _parallel(self, action, count=8):
        barrier = threading.Barrier(count)
        results, errors = [], []

        def run():
            try:
                barrier.wait(timeout=5)
                results.append(action())
            except BaseException as error:
                errors.append(error)

        threads = [REAL_THREAD(target=run, daemon=True) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertTrue(all(not thread.is_alive() for thread in threads), "handler deadlock")
        self.assertEqual(errors, [])
        self.assertEqual(len(results), count)
        return results

    def test_concurrent_retries_create_only_one_background_review(self):
        old = self.record()
        results = self._parallel(lambda: committee.retry_run(old, "paper"))
        self.assertEqual(len({r["run_id"] for r in results}), 1)
        self.assertEqual(sum(bool(r["started"]) for r in results), 1)
        self.assertEqual(len(self.rows()), 2)

    def test_existing_run_endpoint_concurrency_also_reuses_worker(self):
        results = self._parallel(lambda: committee.run_async("sh603109", "paper", trigger="fixture"))
        self.assertEqual(len({r["run_id"] for r in results}), 1)
        self.assertEqual(sum(bool(r["started"]) for r in results), 1)
        self.assertEqual(len(self.rows()), 1)

    def test_failed_thread_start_leaves_explicit_error_not_stuck_running(self):
        old = self.record()
        with patch.object(HoldingThread, "start", side_effect=RuntimeError("fixture worker start failed")):
            with self.assertRaises(RuntimeError):
                committee.retry_run(old, "paper")
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        failed = rows[-1]
        self.assertEqual(failed["status"], "error")
        self.assertTrue(failed["error"])
        self.assertNotIn(failed["id"], committee.PROGRESS)
        self.assertNotIn(("paper", "sh603109"), committee._running)

    def test_retry_never_passes_automatic_trade_action(self):
        old = self.record()
        with patch.object(committee, "run_async", return_value={"started": True, "run_id": 999}) as start:
            committee.retry_run(old, "paper")
        start.assert_called_once()
        self.assertIsNone(start.call_args.kwargs.get("then_execute"))
        self.assertLessEqual(len(start.call_args.args), 4)
        self.trade.assert_not_called()

    def test_invalid_run_id_types_do_not_write(self):
        self.record()
        before = self.rows()
        for run_id in (None, True, False, 0, -1, "1", 1.5, [], {}):
            with self.subTest(run_id=run_id), self.assertRaises(ValueError):
                committee.retry_run(run_id, "paper")
        self.assertEqual(self.rows(), before)

    def test_legacy_empty_account_is_paper_not_live(self):
        old = self.record(account="")
        with self.assertRaises(ValueError):
            committee.retry_run(old, "live")
        result = committee.retry_run(old, "paper")
        self.assertTrue(result["started"])
        self.assertEqual(self.row(result["run_id"])["account"], "paper")
        self.assertEqual(self.row(old)["account"], "")

    def test_approved_retry_worker_still_never_places_an_order(self):
        old = self.record()
        result = committee.retry_run(old, "paper")
        new_id = result["run_id"]

        def approve(*args, **kwargs):
            self.assertEqual(kwargs["rid"], new_id)
            db.run("UPDATE committee_runs SET status='approved' WHERE id=?", (new_id,))
            return {"run_id": new_id, "status": "approved", "decision": "buy", "summary": "fixture"}

        self.worker.side_effect = approve
        committee._running[("paper", "sh603109")][0].target()
        self.worker.assert_called_once()
        self.assertEqual(self.row(old)["status"], "error")
        self.assertEqual(self.row(new_id)["status"], "approved")
        self.trade.assert_not_called()

    def test_worker_preflight_failure_is_error_and_can_be_retried(self):
        old = self.record()
        result = committee.retry_run(old, "paper")
        new_id = result["run_id"]
        worker_thread = committee._running[("paper", "sh603109")][0]
        self.worker.side_effect = RuntimeError("fixture model disabled before worker started")
        with self.assertLogs("committee", level="ERROR"):
            worker_thread.target()
        worker_thread.alive = False
        self.assertEqual(self.row(new_id)["status"], "error")
        self.assertTrue(self.row(new_id)["error"])
        self.assertNotIn(new_id, committee.PROGRESS)
        next_try = committee.retry_run(new_id, "paper")
        self.assertTrue(next_try["started"])
        self.assertNotEqual(next_try["run_id"], new_id)
        self.trade.assert_not_called()

    def test_notification_failure_does_not_overwrite_finalized_review(self):
        for index, status in enumerate(("approved", "rejected"), 1):
            with self.subTest(status=status):
                symbol = "sh60010%d" % index
                old = self.record(symbol=symbol)
                result = committee.retry_run(old, "paper")
                new_id = result["run_id"]

                def finalize(*args, **kwargs):
                    db.run("UPDATE committee_runs SET status=?,finished_at=? WHERE id=?",
                           (status, 6789.0, new_id))
                    return {"run_id": new_id, "status": status,
                            "decision": "buy" if status == "approved" else "pass", "summary": "fixture"}

                self.worker.side_effect = finalize
                with patch.object(committee.agent.notify, "send", side_effect=RuntimeError("fixture notification failed")):
                    with self.assertLogs("committee", level="ERROR"):
                        committee._running[("paper", symbol)][0].target()
                self.assertEqual(self.row(new_id)["status"], status)
                self.assertEqual(self.row(new_id)["finished_at"], 6789.0)
                self.assertIsNone(self.row(new_id)["error"])
                self.assertNotIn(new_id, committee.PROGRESS)
                self.trade.assert_not_called()

    def test_api_delegates_review_only_and_route_is_registered(self):
        expected = {"started": True, "run_id": 123}
        with patch.object(committee, "retry_run", return_value=expected) as retry:
            result = app.api_committee_retry({}, {"run_id": 64, "account": "paper"})
        self.assertEqual(result, expected)
        retry.assert_called_once_with(64, "paper")
        self.trade.assert_not_called()
        self.assertTrue(any(method == "POST" and pattern.fullmatch("/api/committee/retry")
                            and fn is app.api_committee_retry for method, pattern, fn in app.ROUTES))

    def test_api_rejects_retry_when_builtin_model_is_disabled(self):
        with patch.object(llm, "enabled", return_value=False), patch.object(committee, "retry_run") as retry:
            with self.assertRaises((ValueError, app.ApiError)):
                app.api_committee_retry({}, {"run_id": 64, "account": "paper"})
        retry.assert_not_called()
