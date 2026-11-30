"""Offline metering invariants: no secrets, no trade side effects, no result changes."""
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from test_core import config
from core import llm, llm_usage


class TestLLMUsage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aistock_usage_test_")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"llm_usage.jsonl"
        p = patch.object(llm_usage, "PATH", str(self.path));p.start();self.addCleanup(p.stop)
        self.cfg = copy.deepcopy(config.DEFAULTS["ai"])
        self.cfg.update(llm_api_key="SECRET_KEY", llm_base_url="https://private.invalid/v1", llm_model="fixture", _usage_source="decision")

    def fake_response(self, usage=None, content="fixture-content"):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        body = {"choices": [{"message": {"content": content}}]}
        if usage is not None:
            body["usage"] = usage
        response.read.return_value = json.dumps(body).encode()
        return response

    def test_chat_preserves_payload_and_response_records_only_metadata(self):
        usage = {"prompt_tokens": 101, "completion_tokens": 9, "total_tokens": 110,
                 "prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 21,
                 "completion_tokens_details": {"reasoning_tokens": 3}, "secret": "SECRET_USAGE"}
        messages = [{"role": "user", "content": "SECRET_PROMPT"}]
        with patch.object(llm.urllib.request, "urlopen", return_value=self.fake_response(usage, "SECRET_RESULT")) as call:
            result = llm.chat(messages, self.cfg)
        self.assertEqual(result, "SECRET_RESULT")
        self.assertEqual(json.loads(call.call_args.args[0].data), {
            "model": "fixture", "messages": messages, "temperature": .3, "response_format": {"type": "json_object"}})
        text = self.path.read_text()
        self.assertNotIn("SECRET", text);self.assertNotIn("private.invalid", text)
        row = json.loads(text)
        self.assertEqual(row["source"], "decision");self.assertEqual(row["status"], 200)
        self.assertTrue(row["ok"]);self.assertEqual(row["usage"]["cache_hit_tokens"], 80)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_unknown_usage_is_null_not_zero(self):
        with patch.object(llm.urllib.request, "urlopen", return_value=self.fake_response()):
            llm.chat([], self.cfg)
        s = llm_usage.summary()
        self.assertEqual(s["calls"], 1);self.assertEqual(s["unknown_usage_calls"], 1)
        self.assertIsNone(s["token_totals"]["total_tokens"])
        self.assertEqual(s["known_token_calls"]["total_tokens"], 0)

    def test_http_error_is_unchanged_and_secrets_not_recorded(self):
        error = urllib.error.HTTPError("https://SECRET.invalid", 402, "SECRET", {}, None)
        self.addCleanup(error.close)
        with patch.object(llm.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                llm.chat([], self.cfg)
        self.assertIs(caught.exception, error)
        row = json.loads(self.path.read_text())
        self.assertEqual(row["status"], 402);self.assertFalse(row["ok"])
        self.assertNotIn("SECRET", self.path.read_text())

    def test_metering_failure_does_not_change_success_or_failure(self):
        with patch.object(llm_usage, "record", side_effect=OSError("SECRET")), patch.object(
                llm.urllib.request, "urlopen", return_value=self.fake_response()):
            self.assertEqual(llm.chat([], self.cfg), "fixture-content")
        error = TimeoutError("original")
        with patch.object(llm_usage, "record", side_effect=OSError("SECRET")), patch.object(
                llm.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(TimeoutError) as caught:llm.chat([], self.cfg)
        self.assertIs(caught.exception, error)
        with patch.object(llm_usage.os, "open", side_effect=PermissionError("SECRET")):
            llm_usage.record(source="decision", model="fixture", ok=True)

    def test_token_validation_and_known_partial_sums(self):
        llm_usage.record(source="committee:risk", model="fixture", ok=True,
                         usage={"prompt_tokens": 10, "completion_tokens": -1, "total_tokens": True,
                                "prompt_tokens_details": {"cached_tokens": 7}})
        llm_usage.record(source="wechat", model="fixture", ok=False)
        llm_usage.record(source="unknown SECRET", model="https://SECRET.invalid", ok=True,
                         usage={"prompt_tokens": 0, "completion_tokens": "5"})
        s = llm_usage.summary()
        self.assertEqual(s["calls"], 3);self.assertEqual(s["failures"], 1)
        self.assertEqual(s["known_usage_calls"], 2);self.assertEqual(s["unknown_usage_calls"], 1)
        self.assertEqual(s["token_totals"]["prompt_tokens"], 10)
        self.assertEqual(s["known_token_calls"]["prompt_tokens"], 2)
        self.assertIsNone(s["token_totals"]["total_tokens"])
        self.assertIn("committee:risk", s["by_source"]);self.assertIn("unknown", s["by_model"])
        self.assertNotIn("SECRET", self.path.read_text())

    def test_read_is_bounded_and_marks_truncation_and_bad_rows(self):
        for _ in range(30):llm_usage.record(source="decision", model="fixture", ok=True)
        with self.path.open('a') as f:f.write('{broken}\n')
        s = llm_usage.summary(max_bytes=1024)
        self.assertTrue(s["truncated"]);self.assertEqual(s["malformed_lines"], 1)
        self.assertLess(s["calls"], 30)
        before = self.path.read_bytes();llm_usage.summary();self.assertEqual(self.path.read_bytes(), before)

    def test_no_file_does_not_create_or_fabricate_history(self):
        s = llm_usage.summary()
        self.assertFalse(s["metering_available"]);self.assertFalse(self.path.exists())
        self.assertEqual(s["calls"], 0);self.assertIsNone(s["token_totals"]["total_tokens"])

    def test_concurrent_appends_remain_parseable(self):
        threads = [threading.Thread(target=lambda: [llm_usage.record(source="decision", model="fixture", ok=True)
                                                   for _ in range(20)]) for _ in range(5)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(llm_usage.summary()["calls"], 100)
        self.assertEqual(llm_usage.summary()["malformed_lines"], 0)

    def test_connection_test_also_metered_without_trading(self):
        self.cfg["committee_model"] = "fixture"
        opener = MagicMock();opener.open.return_value = self.fake_response({"total_tokens": 12})
        with patch.object(llm, "load_config", return_value={"ai": self.cfg}), patch.object(
                llm.urllib.request, "build_opener", return_value=opener), patch.object(
                llm.agent, "apply_decision") as apply:
            result = llm.test_connection()
        self.assertTrue(result["ok"]);apply.assert_not_called()
        s = llm_usage.summary()
        self.assertEqual(s["by_source"]["connection_test"]["calls"], 1)
        self.assertEqual(s["token_totals"]["total_tokens"], 12)

    def test_key_pasted_as_model_is_not_in_ledger_summary_or_connection_result(self):
        # Both are invented strings. The first is not identifiable by a generic pattern.
        for model in ("opaque-fixture-credential", "vendor/sk-not-a-real-provider-key"):
            self.cfg.update(llm_api_key="opaque-fixture-credential", llm_model=model, committee_model=model)
            with patch.object(llm.urllib.request, "urlopen", return_value=self.fake_response()) as call:
                llm.chat([], self.cfg)
            self.assertEqual(json.loads(call.call_args.args[0].data)["model"], model)
            opener = MagicMock()
            opener.open.return_value = self.fake_response()
            with patch.object(llm, "load_config", return_value={"ai": self.cfg}), \
                 patch.object(llm.urllib.request, "build_opener", return_value=opener):
                result = llm.test_connection()
            self.assertEqual(result["results"][0]["model"], "unknown")
            self.assertNotIn(model, self.path.read_text())
        self.assertEqual(set(llm_usage.summary()["by_model"]), {"unknown"})
        self.assertEqual(llm_usage.model_label("deepseek-ai/deepseek-v4-flash"), "deepseek-ai/deepseek-v4-flash")

    def test_damaged_rows_never_fabricate_success_or_break_later_records(self):
        ts = time.time() - 1
        rows = [{"ts": ts}, {"ts": ts, "ok": "false"}, {"ts": 10**330, "ok": True},
                {"ts": ts, "ok": True, "usage": []}]
        with self.path.open("w") as handle:
            for row in rows:
                handle.write(json.dumps(row) + "\n")
            handle.write("[" * 2000 + "]" * 2000 + "\n")
        llm_usage.record(source="decision", model="fixture", ok=False, status=402,
                         usage={"total_tokens": 10**330})
        result = llm_usage.summary()
        self.assertEqual((result["calls"], result["failures"], result["successes"]), (1, 1, 0))
        self.assertEqual(result["malformed_lines"], len(rows)+1)
        self.assertIsNone(result["token_totals"]["total_tokens"])

    def test_tail_alignment_keeps_first_complete_row_but_not_partial_row(self):
        row = {"ts": time.time() - 1, "ok": True, "usage": {"total_tokens": 1}}
        # Exactly 512 bytes including newline. JSON permits trailing whitespace.
        encoded = json.dumps(row).encode().ljust(511) + b"\n"
        self.path.write_bytes(encoded * 3)
        for byte_limit, expected in ((1024, 2), (1025, 2), (1535, 2), (1536, 3)):
            with self.subTest(byte_limit=byte_limit):
                s = llm_usage.summary(max_bytes=byte_limit)
                self.assertEqual(s["calls"], expected)
                self.assertEqual(s["malformed_lines"], 0)
                self.assertEqual(s["truncated"], byte_limit < 1536)
