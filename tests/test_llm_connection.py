"""模型连接测试只能探测，不能调用决策或写交易数据。"""
import copy
import json
import pathlib
import shutil
import subprocess
import urllib.error
from unittest.mock import MagicMock, patch

from test_core import Base, config
from core import llm


class TestLLMConnection(Base):
    def setUp(self):
        super().setUp()
        self.cfg = copy.deepcopy(config.DEFAULTS["ai"])
        self.cfg.update(llm_api_key="SECRET_FIXTURE", llm_model="fixture-decision", committee_model="fixture-committee")

    def run_probe(self, response=None, error=None):
        opener = MagicMock()
        if error:
            opener.open.side_effect = error
        else:
            r = opener.open.return_value.__enter__.return_value
            r.status = 200
            r.read.return_value = json.dumps(response if response is not None else
                                            {"choices": [{"message": {"content": "OK"}}]}).encode()
        with patch.object(llm, "load_config", return_value={"ai": self.cfg}), patch.object(
                llm.urllib.request, "build_opener", return_value=opener), patch.object(
                llm.agent, "build_context") as context, patch.object(llm.agent, "apply_decision") as apply:
            result = llm.test_connection()
            context.assert_not_called(); apply.assert_not_called()
        self.assertNotIn("SECRET", json.dumps(result))
        return result, opener

    def test_both_models_with_short_request_and_bounded_timeout(self):
        result, opener = self.run_probe()
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["results"]), 2)
        for call in opener.open.call_args_list:
            req = call.args[0]; payload = json.loads(req.data)
            self.assertEqual(call.kwargs["timeout"], 10)
            self.assertEqual(payload["max_tokens"], 32)
            self.assertNotIn("response_format", payload)
            self.assertEqual(req.get_header("Authorization"), "Bearer SECRET_FIXTURE")

    def test_same_model_only_called_once(self):
        self.cfg["committee_model"] = ""
        result, opener = self.run_probe()
        self.assertTrue(result["ok"]); self.assertEqual(opener.open.call_count, 1)

    def test_known_http_errors_sanitized(self):
        for code, text in [(401, "无效"), (402, "余额"), (403, "无权"), (404, "不存在"), (429, "限流"), (302, "重定向"), (503, "503")]:
            with self.subTest(code=code):
                error = urllib.error.HTTPError("https://secret.invalid/SECRET", code, "SECRET", {}, None)
                result, _ = self.run_probe(error=error)
                self.assertFalse(result["ok"])
                self.assertIn(text, result["results"][0]["message"])

    def test_timeout_network_and_bad_response(self):
        for err in [TimeoutError("SECRET"), urllib.error.URLError("SECRET")]:
            result, _ = self.run_probe(error=err)
            self.assertFalse(result["ok"])
            self.assertIn("网络", result["results"][0]["message"])
        result, _ = self.run_probe(response={"choices": []})
        self.assertFalse(result["ok"])
        self.assertIn("格式异常", result["results"][0]["message"])

    def test_no_key_and_invalid_url_do_not_send(self):
        self.cfg["llm_api_key"] = ""
        result, opener = self.run_probe(); self.assertFalse(result["ok"]); opener.open.assert_not_called()
        self.cfg.update(llm_api_key="SECRET_FIXTURE", llm_base_url="file:///tmp/SECRET")
        result, opener = self.run_probe(); self.assertFalse(result["ok"]); opener.open.assert_not_called()

    def test_concurrent_test_does_not_multiply_requests(self):
        with llm._test_lock:
            result, opener = self.run_probe()
        self.assertFalse(result["ok"]); opener.open.assert_not_called()
        self.assertTrue(self.run_probe()[0]["ok"])

    def test_redirect_policy_cannot_forward_credentials(self):
        with patch.object(llm, "load_config", return_value={"ai": self.cfg}), patch.object(
                llm.urllib.request, "build_opener") as build:
            llm.test_connection()
        handlers = build.call_args.args
        self.assertIsNone(handlers[1].redirect_request(None, None, 302, "", {}, "https://other.invalid"))
        self.assertEqual(handlers[0].proxies, {})

    def test_config_change_masked_key_and_test_route(self):
        import app
        original = config.load_config()
        a = app.api_cfg_save({}, {"ai": {"llm_api_key": "SECRET_FIXTURE"}})
        self.assertTrue(a["llm_test_required"])
        self.assertEqual(a["ai"]["llm_api_key"], "******")
        b = app.api_cfg_save({}, {"ai": {"llm_api_key": "******"}})
        self.assertFalse(b["llm_test_required"])
        for key in ("accounts",):
            self.assertEqual(config.load_config()["ai"][key], original["ai"][key])
        for key in ("risk", "committee", "sizing", "live"):
            self.assertEqual(config.load_config()[key], original[key])
        with patch.object(app.llm, "test_connection", return_value={"ok": True}) as probe:
            self.assertEqual(app.api_llm_test({}, {"llm_api_key": "IGNORED"}), {"ok": True})
            probe.assert_called_once_with()

    @__import__('unittest').skipUnless(shutil.which("node"), "Node.js required")
    def test_frontend_save_auto_tests_and_escapes_results(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        r = subprocess.run(["node", str(root/"tests/llm_connection_probe.js"), str(root/"web/index.html")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("LLM_SAVE_AUTO_TEST=true", r.stdout)
        self.assertIn("LLM_RESULT_ESCAPED=true", r.stdout)
