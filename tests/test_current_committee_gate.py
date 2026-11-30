"""账户和标的的最新会议才可授权；全部交易数据由测试隔离夹具提供。"""
import json
import time
from unittest.mock import patch

from test_core import Base, PRICES, fake_quote, config, db, agent
from core import committee, llm


class TestCurrentCommitteeGate(Base):
    def setUp(self):
        super().setUp()
        config.save_config({"committee": {"required_for_buy": True, "auto_run_builtin": True}})
        PRICES["sz000001"] = fake_quote("000001", 10.0)

    def seed(self, status, decision, account="paper", stamp=None):
        ts = time.time() if stamp is None else stamp
        finished = None if status in ("running", "external") else ts
        return db.run("INSERT INTO committee_runs(ts,symbol,account,status,decision,final,finished_at) "
                      "VALUES(?,?,?,?,?,?,?)", (ts, "sz000001", account, status, decision,
                      json.dumps({"entry_max": 10.2, "position_pct": 0.25}), finished))

    def buy(self, **kwargs):
        return agent.apply_decision({"actions": [{"symbol": "000001", "action": "buy", "confidence": 0.9,
                                                  "accounts": ["paper"]}]}, **kwargs)["actions"][0]

    def test_newer_nonapproval_blocks_instead_of_reopening_paid_review(self):
        self.seed("approved", "buy")
        for status, decision in [("rejected", "wait"), ("rejected", "pass"), ("running", None),
                                 ("external", None), ("error", None)]:
            with self.subTest(status=status, decision=decision):
                last = self.seed(status, decision)
                self.assertIsNone(committee.approved_run("000001", "paper"))
                with patch.object(llm, "enabled", return_value=True), patch.object(committee, "run_async") as model:
                    result = self.buy()
                self.assertEqual((result["status"], result["committee_run"]), ("rejected", last))
                model.assert_not_called()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM trades")["n"], 0)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM orders")["n"], 0)

    def test_new_approval_and_account_isolation(self):
        self.seed("rejected", "wait")
        valid = self.seed("approved", "buy")
        self.seed("rejected", "pass", account="live")
        self.assertEqual(committee.approved_run("000001")["id"], valid)
        self.assertIsNone(committee.approved_run("000001", "live"))
        self.assertEqual(self.buy()["status"], "filled")

    def test_expired_latest_never_resurrects_older_run(self):
        self.seed("approved", "buy")  # even if an older id happened to finish later
        self.seed("rejected", "pass", stamp=time.time()-31*3600)
        self.assertIsNone(committee.approved_run("000001"))

    def test_late_callback_cannot_use_new_approval(self):
        stale = self.seed("approved", "buy")
        self.seed("approved", "buy")
        self.assertEqual(self.buy(expected_review_id=stale)["status"], "rejected")
        self.assertEqual(db.one("SELECT COUNT(*) n FROM trades")["n"], 0)

    def test_zero_risk_cap_with_or_without_pm_size_is_not_approval(self):
        for size in ({}, {"position_pct": 0.25}, {"position_pct": 0.0}):
            rid = self.seed("external", None)
            committee.save_opinion(rid, "risk", {"veto": False, "max_position_pct": 0})
            verdict = committee.finalize(rid, dict(size, decision="buy", confidence=0.9))
            self.assertEqual((verdict["status"], verdict["position_pct"]), ("rejected", 0))
            self.assertIsNone(committee.approved_run("000001"))

    def test_context_uses_same_account_and_latest_verdict_not_shared_note(self):
        paper = self.seed("approved", "buy")
        self.seed("approved", "buy", "live")
        live = self.seed("rejected", "wait", "live")
        p = committee.candidate_reviews("paper", ["sz000001"], 30)["sz000001"]
        self.assertEqual((p["id"], p["authorized"], p["entry_max"]), (paper, True, 10.2))
        l = committee.candidate_reviews("live", ["sz000001"], 30)["sz000001"]
        self.assertEqual((l["id"], l["authorized"], l["decision"]), (live, False, "wait"))
        self.assertNotIn("entry_max", l)
        self.assertEqual(committee.candidate_reviews("paper", [], 30), {})
