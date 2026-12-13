"""故障可观测性与机器人独立分类，全部离线。"""
import copy
import threading
import time
import urllib.error
from unittest.mock import patch, Mock

from test_core import Base, config, SENT, REAL_NOTIFY_SEND
from core import operations, dashboard, llm, notify, wechat_bot, committee
from core import market


class InlineThread:
    def __init__(self, target, **kw):
        self.target = target

    def start(self):
        self.target()


class TestOperations(Base):
    def setUp(self):
        super().setUp()
        operations._state.clear(); operations._sent.clear()
        dashboard._state.update(running=False, attempt=0, updated=0, value=None, error="")
        self.addCleanup(operations._state.clear)
        self.addCleanup(operations._sent.clear)
        self.addCleanup(dashboard._state.update, running=False, attempt=0, updated=0, value=None, error="")

    def test_402_alert_is_sanitized_and_deduplicated(self):
        err = urllib.error.HTTPError("https://secret.invalid?key=SECRET", 402, "SECRET", {}, None)
        with patch.object(operations.threading, "Thread", InlineThread):
            operations.failure("decision", err)
            operations.failure("decision", err)
        self.assertEqual(len(SENT), 1)
        self.assertIn("402", SENT[0][1])
        self.assertNotIn("SECRET", str(SENT))
        self.assertFalse(operations.status()["decision"]["ok"])
        operations.success("decision")
        self.assertTrue(operations.status()["decision"]["ok"])

    def test_llm_fault_emitted_without_another_model_call(self):
        cfg = copy.deepcopy(config.DEFAULTS["ai"])
        err = urllib.error.HTTPError("https://fixture", 402, "Payment Required", {}, None)
        with patch.object(llm, "enabled", return_value=True), patch.object(llm, "load_config", return_value={"ai": cfg}), patch.object(
                llm.agent, "build_context", return_value={}), patch.object(llm, "chat", side_effect=err) as chat, patch.object(
                operations.threading, "Thread", InlineThread):
            self.assertRaises(urllib.error.HTTPError, llm.decide)
        chat.assert_called_once()
        self.assertEqual(operations.status()["decision"]["code"], 402)
        self.assertEqual(len(SENT), 1)

    def test_model_output_fault_is_not_balance_network_or_raw_content(self):
        from core.model_errors import ModelOutputError
        with patch.object(operations.threading, "Thread", InlineThread):
            for _ in range(2):
                operations.failure("committee", ModelOutputError("FIXTURE-PRIVATE-RESPONSE"))
        state = operations.status()["committee"]
        self.assertFalse(state["ok"])
        self.assertIsNone(state["code"])
        self.assertIn("格式", state["message"])
        self.assertEqual(len(SENT), 1)
        for unexpected in ("402", "行情源", "FIXTURE-PRIVATE-RESPONSE"):
            # 时间戳的小数位也可能含 402；错误码已单独断言，只检查实际告警文案。
            self.assertNotIn(unexpected, str(SENT) + state["message"])

    def test_malformed_decisions_report_format_fault_before_business_writes(self):
        from core.model_errors import ModelOutputError
        cfg = dict(config.DEFAULTS["ai"])
        replies = ('{"actions":', '{"actions":[],"rules_remove":[5,{"id":6}]}')
        with patch.object(llm, "enabled", return_value=True), patch.object(
                llm, "load_config", return_value={"ai": cfg}), patch.object(
                llm.agent, "build_context", return_value={}), patch.object(
                llm, "chat", side_effect=replies) as model, patch.object(
                llm.agent.db, "run") as write, patch.object(operations.threading, "Thread", InlineThread):
            for _ in replies:
                with self.assertRaises(ModelOutputError):
                    llm.decide(trigger="offline-test")
            self.assertEqual(model.call_count, len(replies))
            write.assert_not_called()
        self.assertIn("格式", operations.status()["decision"]["message"])
        self.assertEqual(len(SENT), 1)

    def test_dashboard_returns_snapshot_without_waiting_for_upstream(self):
        targets = []

        class DeferredThread:
            def __init__(self, target, **kw): targets.append(target)
            def start(self): pass

        old = {"state": "冰点", "position_cap": 0}
        with patch.object(dashboard.threading, "Thread", DeferredThread), patch.object(
                dashboard.screener, "latest_candidates", return_value={"regime": old, "ts": "11-26 15:07"}), patch.object(
                dashboard.screener, "market_regime", return_value={"state": "弱势", "position_cap": 0.2, "index": {"hs300": 3900}}):
            t = time.monotonic()
            first = dashboard.regime()
            second = dashboard.regime()
            self.assertLess(time.monotonic()-t, 0.5)
            self.assertTrue(first["stale"] and second["refreshing"])
            self.assertEqual(first["state"], "冰点")
            self.assertEqual(len(targets), 1)
            targets[0]()
            self.assertEqual(dashboard.regime()["state"], "弱势")
            self.assertFalse(dashboard.regime()["refreshing"])
            self.assertEqual(old, {"state": "冰点", "position_cap": 0})

    def test_dashboard_failure_keeps_old_display_with_error(self):
        with patch.object(dashboard.threading, "Thread", InlineThread), patch.object(
                dashboard.screener, "market_regime", side_effect=OSError("SECRET")), patch.object(
                dashboard.screener, "latest_candidates", return_value={"regime": {"state": "冰点"}, "ts": "yesterday"}):
            dashboard.regime()
            result = dashboard.regime()
        self.assertIn("行情", result["display_error"])
        self.assertTrue(result["stale"])
        self.assertEqual(result["state"], "冰点")
        self.assertEqual(len(SENT), 1)

    def test_bot_category_is_independent_and_live_trade_still_sent(self):
        config.save_config({"notify": {"enabled": True, "pushplus_token": "", "serverchan_key": "", "kinds": {"llm_error": True}},
                            "wechat_bot": {"push_kinds": {"llm_error": False, "trade": False}}})
        with patch.object(wechat_bot, "push", return_value=(True, "ok")) as push:
            ok, _ = REAL_NOTIFY_SEND("模型故障", "fixture", kind="llm_error")
            self.assertFalse(ok); push.assert_not_called()
            ok, _ = REAL_NOTIFY_SEND("实盘订单", "fixture", kind="trade", account="live")
            self.assertTrue(ok); push.assert_called_once()
        config.save_config({"wechat_bot": {"push_kinds": {"llm_error": True, "trade": True}}})

    def test_committee_402_alert_and_no_pointless_retry(self):
        err = urllib.error.HTTPError("https://fixture", 402, "Payment Required", {}, None)
        with patch.object(llm, "chat", side_effect=err) as chat, patch.object(operations.threading, "Thread", InlineThread):
            result = committee._ask("pm", {}, {}, {})
        self.assertTrue(result["error"])
        chat.assert_called_once()
        self.assertEqual(operations.status()["committee"]["code"], 402)

    def test_committee_api_failure_is_error_not_investment_rejection(self):
        from core import db
        cfg = config.load_config()
        with patch.object(committee, "load_config", return_value=cfg), patch.object(
                db, "one", side_effect=[{"id": 123, "status": "running"}, {"content": "{}"}]), patch.object(db, "run") as write:
            result = committee.finalize(123, {"decision": "pass", "confidence": 0, "error": True})
        self.assertEqual(result["status"], "error")
        self.assertIn("status='error'", write.call_args.args[0])

    def test_missing_risk_report_cannot_approve(self):
        from core import db
        cfg = config.load_config()
        with patch.object(committee, "load_config", return_value=cfg), patch.object(
                db, "one", side_effect=[{"id": 123, "status": "running"}, {"content": '{"error": true}'}]), patch.object(db, "run"):
            result = committee.finalize(123, {"decision": "buy", "confidence": 0.99})
        self.assertEqual(result["decision"], "pass")
        self.assertEqual(result["status"], "error")

    def test_first_direct_timeout_switches_to_proxy_before_other_hosts(self):
        seen = []
        self.addCleanup(market._em_ok.update, host=None, until=0)
        market._em_ok.update(host=None, until=0)
        def direct(url, *a):
            seen.append("direct:"+url.split('/')[2]); raise TimeoutError()
        def via(url, *a):
            seen.append("proxy"); return "ok"
        with patch.object(market, "_proxy_mode", return_value="fallback"), patch.object(
                market, "_open", side_effect=direct), patch.object(market, "_via_proxy", side_effect=via):
            self.assertEqual(market._http_get("https://push2.eastmoney.com/api/x"), "ok")
            self.assertEqual(seen, ["direct:push2.eastmoney.com", "proxy"])
            seen.clear()
            market._http_get("https://push2.eastmoney.com/api/x")
            self.assertEqual(seen, ["proxy"])
        self.assertEqual(SENT, [])  # 切代理已恢复，不通知故障

    def test_kline_and_emotion_fallback_use_proxy_but_other_sites_do_not(self):
        self.addCleanup(market._em_proxy_until.clear)
        market._em_proxy_until.clear()
        seen = []
        def direct(url, *a):
            seen.append("direct")
            if "eastmoney.com" in url: raise TimeoutError()
            return "direct-ok"
        with patch.object(market, "_proxy_mode", return_value="fallback"), patch.object(
                market, "_open", side_effect=direct), patch.object(market, "_via_proxy", side_effect=lambda *a: seen.append("proxy") or "ok"):
            for host in ["push2his.eastmoney.com", "push2ex.eastmoney.com"]:
                seen.clear();self.assertEqual(market._http_get("https://"+host+"/api/x"), "ok")
                self.assertEqual(seen, ["direct", "proxy"])
                seen.clear();market._http_get("https://"+host+"/api/x")
                self.assertEqual(seen, ["proxy"])
            seen.clear();market._http_get("https://api.deepseek.com/fixture")
            self.assertEqual(seen, ["direct"])

    def test_all_routes_fail_before_high_level_market_alert(self):
        self.addCleanup(market._em_ok.update, host=None, until=0)
        market._em_ok.update(host=None, until=0)
        with patch.object(market, "_proxy_mode", return_value="fallback"), patch.object(market, "_open", side_effect=TimeoutError()), patch.object(
                market, "_via_proxy", side_effect=OSError()), patch.object(operations.threading, "Thread", InlineThread):
            self.assertRaises(TimeoutError, market._http_get, "https://push2.eastmoney.com/api/x")
            self.assertEqual(SENT, [])
            with patch.object(dashboard.screener, "market_regime", side_effect=TimeoutError()), patch.object(
                    dashboard.screener, "latest_candidates", return_value=None):
                dashboard.regime()
            self.assertEqual(len(SENT), 1)
