import test from 'node:test'
import assert from 'node:assert/strict'
import {createLiveApi,canRecordReview,reviewState} from '../src/live-api.js'
const run={id:7,account:'paper',symbol:'sh600123',status:'error',ts:1700000200}
const body={account:'paper',run_id:run.id,symbol:run.symbol,run_ts:run.ts,status:'observe',conclusion:'虚构样本说明',previous_id:0,request_id:'dce9f354-2951-4916-9e4a-2653c4b5c329'}
test('独立复核仅展示，失败状态保留；实盘和非失败状态在发请求前拒绝',async()=>{
  const calls=[]
  const api=createLiveApi(async(path,opt)=>{calls.push([path,opt]);return {ok:true,json:async()=>({...body,id:1,created_at:1})}},()=> 'fixture-token')
  assert.equal(reviewState({...run,independent_review:{status:'observe'}}),'error')
  for(const r of [{...run,account:'live'},{...run,status:'approved'},{...run,status:'running'},{...run,account:null}]){
    assert.equal(canRecordReview('paper',r),false)
    await assert.rejects(api.recordReview('paper',r,body))
  }
  for(const state of ['wait','approved','rejected','',null,'toString'])await assert.rejects(api.recordReview('paper',run,{...body,status:state}))
  await assert.rejects(api.recordReview('live',run,body))
  await assert.rejects(api.recordReview('paper',run,{...body,symbol:'sz000123'}))
  await assert.rejects(api.recordReview('paper',run,{...body,run_ts:3}))
  await assert.rejects(api.recordReview('paper',run,{...body,conclusion:' '}))
  assert.equal(calls.length,0)
  const result=await api.recordReview('paper',run,body)
  assert.equal(result.request_id,body.request_id)
  assert.equal(calls[0][0],'/api/committee/independent-review')
  assert.equal(calls[0][1].headers['X-Token'],'fixture-token')
  assert.equal(calls[0][1].credentials,'same-origin')
  assert.deepEqual(JSON.parse(calls[0][1].body),body)
})
test('不匹配回执不能冒充保存成功',async()=>{
  const api=createLiveApi(async()=>({ok:true,json:async()=>({...body,run_id:8})}))
  await assert.rejects(api.recordReview('paper',run,body),/不匹配/)
})
