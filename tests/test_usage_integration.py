"""Offline usage entry points and UI semantics; never initializes production data."""
import pathlib
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_core import config  # Isolate the data directory before importing entry points.
from core import db, llm, llm_usage
import agent_cli
import app


class TestUsageIntegration(unittest.TestCase):
    def test_cli_usage_is_read_only_without_db_init_or_model(self):
        result = {"calls": 2, "metering_available": True}
        with patch.object(sys, "argv", ["agent_cli.py", "llm-usage", "--hours", "48"]), \
             patch.object(db, "init_db", side_effect=AssertionError("DB initialization forbidden")) as init, \
             patch.object(llm, "chat", side_effect=AssertionError("Model call forbidden")) as chat, \
             patch.object(llm_usage, "summary", return_value=result) as summary, \
             patch.object(agent_cli, "out") as out:
            agent_cli.main()
        init.assert_not_called();chat.assert_not_called()
        summary.assert_called_once_with(hours=48.0);out.assert_called_once_with(result)

    def test_api_usage_only_reads_summary_without_model(self):
        result = {"calls": 0, "metering_available": False}
        with patch.object(llm, "chat", side_effect=AssertionError("Model call forbidden")) as chat, \
             patch.object(llm, "test_connection", side_effect=AssertionError("Connection test forbidden")) as connection, \
             patch.object(db, "init_db", side_effect=AssertionError("DB initialization forbidden")) as init, \
             patch.object(llm_usage, "summary", return_value=result) as summary:
            self.assertIs(app.api_llm_usage({}, {}), result)
        chat.assert_not_called();connection.assert_not_called();init.assert_not_called()
        summary.assert_called_once_with(hours=24)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for frontend VM test")
    def test_frontend_partial_missing_corrupt_usage_and_stale_responses(self):
        html = pathlib.Path(__file__).resolve().parents[1] / "web/index.html"
        probe = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(process.argv[1],'utf8');
const a=html.indexOf('async function loadLLMUsage(){'), b=html.indexOf('async function testLLMConnection(){',a);
assert(a>=0&&b>a);
let response, calls=[], el={innerHTML:'',textContent:''}, deferred;
const c={viewEpoch:1, esc:x=>String(x).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'),
  $:()=>el, api:async path=>{calls.push(path);return deferred?await deferred:response}};
vm.createContext(c);vm.runInContext(html.slice(a,b),c);
(async()=>{
 response={calls:0,metering_available:false};await c.loadLLMUsage();
 assert(el.innerHTML.includes('尚无用量账本'));assert(el.innerHTML.includes('不能据此判断未发生调用'));
 response={metering_available:true,calls:3,successes:2,failures:1,unknown_usage_calls:1,
   token_totals:{prompt_tokens:12,completion_tokens:null,total_tokens:10},
   known_token_calls:{prompt_tokens:2,completion_tokens:0,total_tokens:1},malformed_lines:2,truncated:true,
   by_source:{'<img>':{calls:2,token_totals:{total_tokens:10},known_token_calls:{total_tokens:1}}}};
 await c.loadLLMUsage();
 for(const t of ['输入已知部分 12','覆盖 2/3','输出已知部分 未知','合计已知部分 10','覆盖 1/3','覆盖 1/2',
   '接口成功不代表决策或交易成功','跳过 2 行损坏记录，统计不完整','非完整账单','&lt;img&gt;']) assert(el.innerHTML.includes(t),t);
 assert(!el.innerHTML.includes('<img>'));
 response={metering_available:false,error:'<secret>'};await c.loadLLMUsage();
 assert(el.innerHTML.includes('读取失败'));assert(el.innerHTML.includes('&lt;secret&gt;'));
 let resolve;deferred=new Promise(r=>resolve=r);el.innerHTML='new-view';
 const pending=c.loadLLMUsage();c.viewEpoch++;resolve(response);await pending;
 assert.equal(el.innerHTML,'new-view');assert(calls.every(p=>p==='/api/llm/usage'));
 console.log('USAGE_UI_SEMANTICS=PASS');
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        r = subprocess.run(["node", "-e", probe, str(html)], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("USAGE_UI_SEMANTICS=PASS", r.stdout)
