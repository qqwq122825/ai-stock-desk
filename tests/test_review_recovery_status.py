"""Offline, fixed-clock cases for status reporting and bounded automatic recovery."""
import datetime
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from test_core import config  # initializes sandbox before importing application modules
import app
from core import close_job as job, llm, market


class RecoveryStatus(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup); self.base=Path(tmp.name)
        self.clock=datetime.datetime(2026,11,30,15,20,tzinfo=market.CN_TZ)
        self.cfg={"ai":{"accounts":["paper"],"llm_enabled":True,"llm_api_key":"PRIVATE_FIXTURE",
                        "llm_model":"decision","committee_model":"committee","llm_base_url":"https://fixture.invalid"},
                  "screener":{"auto_daily":True}}
        (self.base/"config.json").write_text("{}")
        self.start_patch(job,"DATA_DIR",str(self.base)); self.start_patch(config,"CONFIG_PATH",str(self.base/"config.json"))
        self.start_patch(job,"load_config",return_value=self.cfg)
        self.start_patch(market,"now",side_effect=lambda:self.clock)
        self.start_patch(market,"_day_cache",{})
        self.mon=MagicMock(); self.mon.is_alive.return_value=True; self.mon.stop_flag.is_set.return_value=False
        self.start_patch(app,"MONITOR",self.mon)
        self.day=self.clock.strftime("%Y%m%d")
        self.cp={"version":1,"day":self.day,"status":"retry_wait","attempts":1,"probes":0,
                 "next_retry":self.clock.timestamp()+600,
                 "checkpoint":{"account_order":["paper"],"accounts":{"paper":{
                       "screen":{"screen_id":7},"picked":[{"symbol":"sh600001"},{"symbol":"sh600010"},{"symbol":"SECRET"}],
                       "results":{"sh600010":{"status":"approved","private":"PRIVATE_FIXTURE"}}}}}}
    def start_patch(self,obj,key,*args,**kw):
        p=patch.object(obj,key,*args,**kw); self.addCleanup(p.stop); return p.start()
    def save(self): job._save(self.cp)
    def snap(self,account="paper"): return app.api_recovery_status({"account":account},{})
    def test_status_reads_only_active_account_data_and_never_tests_a_model(self):
        self.save(); f=Path(job.state_path(self.day)); before=f.read_bytes(); files=list(self.base.iterdir())
        with patch.object(llm,"test_connection",side_effect=AssertionError), patch.object(job,"poll",side_effect=AssertionError), \
             patch.object(market,"get_quotes",side_effect=AssertionError), patch.object(job,"_save",side_effect=AssertionError):
            a=self.snap(); self.assertEqual((a["state"],a["next_check_at"],a["interval_sec"]),("waiting",self.cp["next_retry"],600))
            self.assertEqual((a["screen_id"],a["pending_symbols"]),(7,["sh600001"]))
            self.assertNotIn("PRIVATE_FIXTURE",json.dumps(a));self.assertNotIn("SECRET",json.dumps(a))
            other=self.snap("live");self.assertEqual((other["state"],other["screen_id"],other["pending_symbols"]),("not_in_batch",None,[]))
        self.assertEqual(f.read_bytes(),before);self.assertEqual(list(self.base.iterdir()),files)
        with self.assertRaises(ValueError):self.snap("../")
    def test_402_reason_and_actual_interval_are_visible_only_with_a_schedule(self):
        self.cp.update(probe_code=402,probe_interval=1140,probes=1,next_retry=self.clock.timestamp()+1140)
        self.save()
        a=self.snap()
        self.assertEqual((a["state"],a["interval_sec"],a["next_check_at"]),("waiting",1140,self.cp["next_retry"]))
        self.assertIn("402",a["label"])
        self.assertNotIn("402",self.snap("live")["label"])
        self.cp.update(status="exhausted",probes=job.MAX_PROBES,next_retry=0)
        self.save()
        self.assertIn("402",self.snap()["label"])
        self.assertIsNone(self.snap()["next_check_at"])

    def test_mixed_failure_exposes_real_interval_not_a_fresh_402(self):
        self.cp.update(balance_pending=True,probe_interval=1140,probes=2,next_retry=self.clock.timestamp()+1140)
        self.save()
        a=self.snap()
        self.assertEqual((a["state"],a["interval_sec"],a["next_check_at"]),("waiting",1140,self.cp["next_retry"]))
        self.assertIn("本批此前曾报 402",a["label"])
        self.assertNotIn("probe_code",a)
        self.assertNotIn("402",self.snap("live")["label"])
        self.clock += datetime.timedelta(minutes=19)
        self.assertEqual(self.snap()["state"],"due")
        self.assertIsNone(self.snap()["next_check_at"])

    def test_dashboard_counts_only_unique_finalized_symbols_for_current_account(self):
        part = self.cp["checkpoint"]["accounts"]["paper"]
        part["picked"] += [{"symbol": s} for s in ("sh600002", "sh600003", "sh600003")]
        part["results"].update(sh600002={"status":"rejected","decision":"wait"},
                               sh600003={"status":"rejected","decision":"pass"})
        part["summary"] = {"failure_kinds":{"sh600001":"market", "sh600010":"balance"}}
        self.cp["probe_code"] = 402
        self.save()
        with patch("core.autopilot.status", return_value={}), patch.object(llm, "test_connection") as model:
            plan = app.api_autopilot({"account":"paper"}, {})["recovery"]
            self.assertEqual(plan["batch"], dict(planned=4, completed=3, approved=1, wait=1,
                                                  rejected=1, causes=["market"]))
            self.assertEqual(plan["probe_code"], 402)
            self.assertNotIn("PRIVATE_FIXTURE", json.dumps(plan))
            self.assertNotIn("batch", self.snap("live"))
            model.assert_not_called()

    def test_current_day_only_and_legacy_marker_never_promises_a_retry(self):
        self.save();self.clock+=datetime.timedelta(days=1)
        self.assertEqual((self.snap()["state"],self.snap()["next_check_at"]),("idle",None))
        (self.base/"daily_close.done").write_text(self.clock.strftime("%Y%m%d"))
        self.assertEqual(self.snap()["state"],"legacy");self.assertEqual(self.snap()["pending_symbols"],[])
    def test_offline_broken_and_disabled_never_claim_a_schedule(self):
        self.save();self.mon.is_alive.return_value=False;self.assertEqual(self.snap()["state"],"paused")
        self.assertIsNone(self.snap()["next_check_at"]);self.mon.is_alive.return_value=True
        self.cfg["ai"]["llm_enabled"]=False;self.assertEqual(self.snap()["state"],"paused")
        Path(job.state_path(self.day)).write_text("{");self.assertEqual(self.snap()["state"],"unknown")
    def test_checkpoint_running_does_not_mean_worker_still_alive(self):
        self.cp["status"]="running";self.save(); self.assertEqual(self.snap()["state"],"waiting")
        with patch.object(job,"busy",return_value=True):
            self.clock=self.clock.replace(hour=17);a=self.snap()
            self.assertEqual((a["state"],a["next_check_at"]),("running",None))
        self.assertEqual(self.snap()["state"],"outside_window")
        self.clock=self.clock.replace(hour=16,minute=0);self.assertEqual(self.snap()["state"],"due")
        self.cp["next_retry"]=self.clock.replace(hour=17).timestamp();self.save()
        self.assertEqual((self.snap()["state"],self.snap()["next_check_at"]),("outside_window",None))
    def test_final_failed_probe_persists_one_terminal_alert_across_restart(self):
        self.cp.update(probes=job.MAX_PROBES-1,next_retry=self.clock.timestamp());self.save()
        with patch.object(job,"_window",return_value=True),patch.object(llm,"enabled",return_value=True), \
             patch.object(llm,"test_connection",return_value={"ok":False}) as probe, \
             patch.object(job.daily,"run_daily_close",side_effect=AssertionError),patch.object(job.notify,"send") as send:
            job._run(self.mon,self.clock);job._run(MagicMock(),self.clock)
            probe.assert_called_once_with(committee_only=True);send.assert_called_once()
        saved=job.read_state(self.day);self.assertEqual((saved["status"],saved["probes"]),("exhausted",job.MAX_PROBES))
        self.assertFalse((self.base/"daily_close.done").exists());self.assertIsNone(self.snap()["next_check_at"])
    def test_failure_without_another_window_stops_without_spending_on_next_poll(self):
        self.clock=self.clock.replace(hour=16,minute=56)
        self.cp.update(next_retry=0);self.save()
        with patch.object(job,"_window",return_value=True),patch.object(llm,"enabled",return_value=True), \
             patch.object(llm,"test_connection",return_value={"ok":False}) as probe, \
             patch.object(job.daily,"run_daily_close",side_effect=AssertionError),patch.object(job.notify,"send") as send:
            job._run(self.mon,self.clock);job._run(MagicMock(),self.clock)
            probe.assert_called_once();send.assert_called_once();self.assertEqual(self.snap()["state"],"exhausted")
    def test_newly_granted_other_account_cannot_resume_or_probe_revoked_plan(self):
        self.cp["next_retry"]=0; self.save();self.cfg["ai"]["accounts"]=["live"]
        with patch.object(job,"_window",return_value=True),patch.object(llm,"test_connection",side_effect=AssertionError), \
             patch.object(job.daily,"run_daily_close",side_effect=AssertionError):
            job._run(self.mon,self.clock)
        self.assertEqual(job.read_state(self.day)["probes"],0)
    def test_short_probe_uses_only_effective_committee_model_settings_tests_both(self):
        reply=MagicMock();reply.status=200;reply.read.return_value=b'{"choices":[{"message":{"content":"OK"}}]}'
        opener=MagicMock();opener.open.return_value.__enter__.return_value=reply
        with patch.object(llm,"load_config",return_value=self.cfg),patch.object(llm.urllib.request,"build_opener",return_value=opener), \
             patch.object(llm,"_record_usage"):
            for kwargs,expected in (({"committee_only":True},["committee"]),({},["decision","committee"])):
                opener.open.reset_mock(); self.assertTrue(llm.test_connection(**kwargs)["ok"])
                self.assertEqual([json.loads(call.args[0].data)["model"] for call in opener.open.call_args_list],expected)
