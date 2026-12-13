"""收盘批次只读历史。全部使用测试目录、固定时间与本地记录。"""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_core import db, market
from core import close_job as job, llm, llm_usage
import app


class BatchHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.usage = Path(tmp.name, "fixture.jsonl")
        self.now = dt.datetime(2026, 12, 13, 16, tzinfo=market.CN_TZ)
        for p in (patch.object(job, "DATA_DIR", tmp.name), patch.object(llm_usage, "PATH", str(self.usage)),
                  patch.object(market, "now", return_value=self.now)):
            p.start()
            self.addCleanup(p.stop)

    def write(self, day, sid, account="paper", *, empty=False, invalid=False):
        picked = [{"symbol": "sh60000%d" % i, "name": "PRIVATE"} for i in range(4)]
        results = {picked[i]["symbol"]: dict(status=status, decision=decision, summary="PRIVATE")
                   for i, (status, decision) in enumerate([("approved", "buy"), ("rejected", "pass"),
                                                          ("rejected", "wait")])}
        if invalid:
            results["sh600000"]["decision"] = "wait"
        part = dict(screen=dict(account=account, screen_id=sid, regime=dict(position_cap=0 if empty else .8)),
                    picked=[] if empty else picked+picked[:1], results={} if empty else results,
                    summary=dict(failure_kinds={"sh600003": "market", "sh600000": "balance"}))
        job._save(dict(version=1, day=day, status="done" if empty else "exhausted", attempts=2, probes=6,
                       next_retry=0, checkpoint=dict(account_order=[account], accounts={account: part})))

    def get(self, account="paper"):
        return app.api_close_history({"account": account}, {})

    def test_snapshot_counts_one_per_symbol_per_batch_read_only(self):
        self.write("20261211", 27)
        self.write("20261210", 26)
        self.write("20261209", 25, empty=True)
        self.write("20261208", 24, "live")
        with patch.object(job, "_save", side_effect=AssertionError), patch.object(db, "run", side_effect=AssertionError), \
                patch.object(llm, "chat", side_effect=AssertionError), patch.object(llm, "test_connection", side_effect=AssertionError), \
                patch.object(market, "is_trading_day", side_effect=AssertionError):
            data = self.get()
            self.assertEqual(data["totals"], dict(planned=8, completed=6, approved=2, wait=2, rejected=2, pending=2))
            self.assertEqual(data["items"][0]["pending_symbols"], ["sh600003"])
            self.assertEqual(data["items"][0]["causes"], ["market"])
            self.assertTrue(data["items"][2]["no_position"])
            self.assertEqual(data["usage"], "unavailable")
            self.assertNotIn("PRIVATE", str(data))
            self.assertEqual([x["screen_id"] for x in self.get("live")["items"]], [24])
            with self.assertRaises(ValueError):
                self.get("other")

    def test_only_exact_approved_ids_and_same_day_start_leave_the_checkpoint(self):
        self.write("20261211",27)
        st=job.read_state("20261211")
        part=st["checkpoint"]["accounts"]["paper"]
        part["started_at"]=self.now.replace(day=11,hour=15).timestamp()
        for i,key in enumerate(part["results"]):
            part["results"][key]["run_id"]=123+i
        job._save(st)
        with patch.object(db,"all",side_effect=AssertionError), patch.object(db,"one",side_effect=AssertionError):
            row=self.get()["items"][0]
        self.assertEqual(row["approval_refs"],[{"symbol":"sh600000","run_id":123}])
        self.assertEqual(row["started_at"],part["started_at"])
        self.assertNotIn("PRIVATE", str(row))
        for invalid in [None, True, -1, "123", 2**53]:
            part["results"]["sh600000"]["run_id"]=invalid
            job._save(st)
            row=self.get()["items"][0]
            self.assertEqual((row["approved"],row["approval_refs"]),(1,[]))
        part["started_at"]-=86400
        job._save(st)
        self.assertNotIn("approval_refs", self.get()["items"][0])

    def test_legacy_pending_only_accepts_exact_markers_no_error_text_or_guessing(self):
        self.write("20261211",27)
        st = job.read_state("20261211")
        part = st["checkpoint"]["accounts"]["paper"]
        part["results"] = {}
        st["attempts"] = 1
        summary = part["summary"] = dict(screen_id=27, errors=[
            "sh600000: PRIVATE HTTP 402", "sh600001: 前批故障，尚未审核（不确定）",
            "sh600002: 前批故障，尚未审核", "sh600003: 前批故障，尚未审核"])
        def reasons():
            job._save(st)
            data = self.get()
            self.assertNotIn("PRIVATE",str(data))
            self.assertEqual(data["totals"]["pending"],4)
            return data["items"][0]["pending_kinds"]
        self.assertEqual(reasons(),{"sh600002":"deferred","sh600003":"deferred"})
        summary["deferred_symbols"] = []
        self.assertEqual(reasons(),{})
        summary["failure_kinds"] = {"sh600000":"market","sh600001":"balance","sh600002":"PRIVATE"}
        summary["deferred_symbols"] = ["sh600003"]
        self.assertEqual(reasons(),{"sh600000":"market","sh600001":"balance","sh600003":"deferred"})
        st["attempts"] = 2
        self.assertEqual(reasons(),{"sh600000":"market","sh600001":"balance"})
        st["status"] = "running"
        self.assertEqual(reasons(),{})
        st.update(status="exhausted",attempts=1)
        summary["screen_id"] = 28
        self.assertEqual(reasons(),{})

    def test_unreadable_duplicate_and_invalid_not_counted_as_zero_or_rejection(self):
        self.write("20261211", 27)
        self.write("20261210", 27)
        self.write("20261209", 25, invalid=True)
        Path(job.state_path("20261208")).write_text("{oops")
        data = self.get()
        self.assertEqual((data["skipped"], data["totals"]["rejected"]), (3, 1))
        self.assertEqual(self.get("live")["items"], [])

    def test_only_newest_five_within_last_thirty_days(self):
        self.write("20261112", 3)
        self.assertEqual(self.get()["items"], [])
        for i in range(1, 8):
            self.write("2026120%d" % i, i)
        self.assertEqual([x["screen_id"] for x in self.get()["items"]], [7, 6, 5, 4, 3])

    def test_system_evidence_is_bounded_and_not_attributed_to_pending_stock(self):
        self.write("20261211", 27)
        self.write("20261210", 26)
        self.write("20261213", 28)
        def event(day, hour, minute, source, status=402):
            t = self.now.replace(day=day, hour=hour, minute=minute).timestamp()
            return json.dumps(dict(ts=t, source=source, status=status, ok=False, model="PRIVATE"))
        self.usage.write_text("\n".join([event(11,15,5,"connection_test"),event(11,16,59,"committee:risk"),
                                        event(10,15,4,"connection_test"),event(10,17,0,"connection_test"),
                                        event(10,16,4,"decision"),event(10,16,4,"committee:risk",429),
                                        event(13,16,1,"connection_test"),"{broken"]))
        data = self.get()
        self.assertEqual(data["usage"], "partial")
        self.assertEqual([r["system_402"] for r in data["items"]], [[], ["committee","probe"], []])
        self.assertEqual(data["items"][1]["causes"], ["market"])
        self.assertNotIn("PRIVATE", str(data))
