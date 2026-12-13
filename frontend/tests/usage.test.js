import test from 'node:test'
import assert from 'node:assert/strict'
import {createLiveApi} from '../src/live-api.js'
import {readUsageSummary} from '../src/usage.js'
const block={calls:3,successes:2,failures:1,unknown_usage_calls:1,
  token_totals:{prompt_tokens:30,completion_tokens:0,total_tokens:null},
  known_token_calls:{prompt_tokens:2,completion_tokens:1,total_tokens:0}}
const summary={...block,metering_available:true,error:null,by_source:{committee:block},by_model:{'model-A':block},truncated:true,malformed_lines:1}
test('用量只读同源服务总账，不发送账户，不调用模型',async()=>{
  const requests=[]
  const api=createLiveApi(async(path,init)=>{requests.push({path,...init});return {ok:true,status:200,json:async()=>summary}},()=>null)
  const report=await api.usage()
  assert.deepEqual(requests.map(x=>[x.method,x.path,x.credentials,x.body]),[['GET','/api/llm/usage','same-origin',undefined]])
  assert.deepEqual(report.fields.total_tokens,{value:null,known:0})
  assert.deepEqual(report.fields.completion_tokens,{value:0,known:1})
  assert.deepEqual(report.fields.prompt_tokens,{value:30,known:2})
  assert.equal(report.sources[0].label,'committee');assert.equal(report.models[0].label,'model-A')
  assert.equal(report.unknown,1);assert.equal(report.truncated,true);assert.equal(report.malformed,1)
})
test('缺少账本、真正空的窗口与不可读/畸形账本不可混淆',()=>{
  assert.deepEqual(readUsageSummary({metering_available:false,error:null}),{available:false})
  const empty=readUsageSummary({metering_available:true,calls:0,successes:0,failures:0,unknown_usage_calls:0,
    token_totals:{prompt_tokens:null,completion_tokens:null,total_tokens:null},known_token_calls:{prompt_tokens:0,completion_tokens:0,total_tokens:0},
    by_source:{},by_model:{},truncated:false,malformed_lines:0})
  assert.equal(empty.available,true);assert.equal(empty.calls,0)
  assert.throws(()=>readUsageSummary({metering_available:false,error:'secret exception'}),/未能读取用量账本/)
  assert.throws(()=>readUsageSummary({...summary,calls:null}),/格式不完整/)
  assert.throws(()=>readUsageSummary({...summary,token_totals:{...block.token_totals,total_tokens:0}}),/格式不完整/)
})
