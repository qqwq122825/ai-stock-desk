"""Contract of the account-specific committee list rendered by both UIs."""
from unittest.mock import patch

from test_core import Base, db
import app


class TestCommitteeListContract(Base):
    def seed(self, account, status):
        return db.run(
            "INSERT INTO committee_runs(ts,symbol,name,account,status,`trigger`) VALUES(?,?,?,?,?,?)",
            (1700000000.0, "sh600000", "fixture", account, status, "收盘"),
        )

    def test_empty_live_account_issues_only_its_own_list_query(self):
        self.seed("paper", "approved")
        with patch.object(db, "all", wraps=db.all) as reads:
            self.assertEqual(app.api_committee_list({"account": "live"}, {}), [])
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(reads.call_args[0][1], ("live",))

    def test_latest_first_and_watch_enrichment_are_scoped_to_returned_run_ids(self):
        legacy = self.seed("", "error")
        paper = self.seed("paper", "rejected")
        live = self.seed("live", "approved")
        db.run("INSERT INTO entry_watch(run_id,status,entry,kind,rerun_id) VALUES(?,?,?,?,?)",
               (paper, "active", 13.25, "wait", None))
        rows = app.api_committee_list({}, {})
        self.assertEqual([row["id"] for row in rows], [paper, legacy])
        self.assertEqual(rows[0]["trigger"], "收盘")
        self.assertIn("ts_str", rows[0])
        self.assertEqual(rows[0]["watch"], {"status": "active", "entry": 13.25, "kind": "wait", "rerun_id": None})
        self.assertNotIn("watch", rows[1])
        live_rows = app.api_committee_list({"account": "live"}, {})
        self.assertEqual([row["id"] for row in live_rows], [live])
        self.assertNotIn("watch", live_rows[0])
