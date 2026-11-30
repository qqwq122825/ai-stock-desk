"""模型输出与副作用的边界。所有模型、业务写入、告警均为离线替身。"""
import json
import unittest
from unittest.mock import patch

import isolated_data  # Bind a private root before importing any core module.
from core import agent, committee, llm, operations
from core.model_errors import ModelOutputError


class TestFormatContract(unittest.TestCase):
    def test_valid_plain_and_wrapped_objects(self):
        expected = {"summary": "包含 { }", "actions": []}
        doc = json.dumps(expected, ensure_ascii=False)
        for text in (doc, " \ufeff" + doc, "```JSON\r\n" + doc + "\r\n```"):
            self.assertEqual(llm.parse_json(text), expected)

    def test_never_extract_guesses_or_use_last_duplicate_key(self):
        for text in (None, dict(actions=[]), '[{"actions":[]}]', "true", '{"x":1}{"x":2}',
                     'explain {"actions":[]}', '{"x":{"id":1,"id":2}}', '{"x":NaN}',
                     '{"x":1e500}', '{"actions":[', '```json\n{"x":1}\n``` anything'):
            with self.subTest(type=type(text).__name__), self.assertRaises(ModelOutputError):
                llm.parse_json(text)

    def test_rule_removal_like_incident_aborts_before_other_mutations(self):
        batch = {"rules_add": [{"symbol":"*POS", "type":"price_below", "params":{"price": 10}}],
                 "rules_remove": [{"id": 7}], "actions": []}
        with patch.object(agent.db, "run") as writes, patch.object(agent.rules, "add_rule") as rule:
            with self.assertRaisesRegex(ModelOutputError, "rules_remove"):
                agent.apply_decision(batch)
        writes.assert_not_called()
        rule.assert_not_called()

    def test_numeric_objects_do_not_schedule_earlier_trades(self):
        for k in ("shares","amount","position_pct","confidence","stop_loss"):
            with self.subTest(k=k), patch.object(agent.db,"run") as writes, patch.object(committee,"run_async") as review:
                with self.assertRaises(ModelOutputError):
                    agent.apply_decision({"actions":[{"symbol":"600001","action":"buy"},
                                                     {"symbol":"600002","action":"buy",k:{"value":1}}]})
                writes.assert_not_called()
                review.assert_not_called()

    def test_one_recoverable_parse_fault_does_not_page(self):
        with patch.object(llm, "chat", side_effect=["bad", '{"summary":"ok"}']) as model, patch.object(
                operations, "failure") as alert, patch.object(operations, "success") as ok, patch.object(
                committee.time, "sleep"):
            self.assertEqual(committee._ask("technical", {}, {}, {})["summary"], "ok")
        self.assertEqual(model.call_count,2)
        alert.assert_not_called()
        ok.assert_called_once_with("committee")

    def test_repeated_invalid_risk_does_not_become_a_verdict(self):
        with patch.object(llm,"chat",return_value='{"veto":{"value":false}}') as model, patch.object(
                operations,"failure") as alert, patch.object(committee.time,"sleep"):
            error=committee._ask("risk",{},{},{})
        self.assertEqual((model.call_count,alert.call_count,error["error_kind"]),(2,1,"format"))
        self.assertIsInstance(alert.call_args.args[1],ModelOutputError)
        sql={"id":1,"status":"running"}
        with patch.object(committee,"load_config",return_value={"committee":{"min_confidence":0.65}}), patch.object(
                committee.db,"one",side_effect=[sql,{"content":json.dumps(error)}]), patch.object(committee.db,"run") as store:
            result=committee.finalize(1,{"decision":"buy","confidence":0.99})
        self.assertEqual(result["status"],"error")
        self.assertIn("格式",result["summary"])
        self.assertIn("status='error'",store.call_args.args[0])
