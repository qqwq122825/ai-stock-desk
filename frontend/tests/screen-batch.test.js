import test from 'node:test'
import assert from 'node:assert/strict'
import {screenBatch} from '../src/screen-batch.js'
import {createLiveApi} from '../src/live-api.js'

const regime={state:'冰点',style:'momentum',position_cap:0,index:{hs300:3990.7,ma20:4005.04,ma60:4111.8},
  emotion:{stage:'修复',position_cap:0.5}}
const screen={account:'paper',screen_id:32,ts_epoch:Date.parse('2026-12-18T15:07:00+08:00')/1000,regime,
  candidates:[{symbol:'sh600000'},{symbol:'sz000001'}]}
const zero={planned:0,completed:0,approved:0,rejected:0,wait:0,pending:0}
const row={...zero,screen_id:32,day:'20261218',no_position:true,causes:[],stopped:false,pending_symbols:[],system_402:[]}
const history={account:'paper',items:[row],skipped:0,totals:zero,usage:'unused'}
const info=(s={},b={})=>screenBatch('paper',{...screen,...s},{...history,items:[{...row,...b}]})

test('按同账户收盘批次解释选股与零仓位，模拟盘和实盘均只读取历史',async()=>{
  for(const account of ['paper','live']){
    const api=createLiveApi(async(path,init)=>{
      assert.equal(path,'/api/recovery/history?account='+account)
      assert.equal(init.method,'GET')
      return {ok:true,json:async()=>({...history,account})}
    },()=>'')
    const x=screenBatch(account,{...screen,account},await api.closeHistory(account))
    assert.match(x.title,/已选出 2 只 · 按规则未送审/)
    assert.match(x.detail,/大盘冰点 · 情绪修复.*仓位上限 0%.*不是模型审核失败/)
  }
  const x=info({regime:{...regime,state:'震荡',emotion:{stage:'退潮',position_cap:0}}})
  assert.match(x.detail,/大盘震荡 · 情绪退潮/)
  assert.doesNotMatch(x.detail,/大盘冰点/)
})

test('缺历史、不同批次/账户/日期、候选为空及不一致上限均不归因于规则',()=>{
  for(const x of [screenBatch('paper',screen,null),screenBatch('paper',screen,{...history,account:'live'}),
      info({screen_id:33}),info({ts_epoch:NaN}),info({ts_epoch:1e14}),info({},{day:'20261217'}),
      info({},{no_position:false}),info({regime:{...regime,position_cap:0.2}})]){
    assert.doesNotMatch(x.title+x.detail,/未送审|冰点|模型审核失败/)
  }
  assert.equal(screenBatch('live',screen,history),null)
  assert.equal(info({candidates:[]}),null)
  assert.equal(info({ts_epoch:Date.parse('2026-12-17T16:03:00Z')/1000}).title,info().title)
})

test('行情不全或情绪异常触发零上限时不冒充大盘冰点，不回显错误原文',()=>{
  for(const data of [{risk_error:'SECRET'},{index:{}},{index:{...regime.index,ma60:0}},
      {emotion_error:'SECRET'},{emotion:null},{emotion:{...regime.emotion,risk_error:'SECRET'}}]){
    const x=info({regime:{...regime,...data}})
    assert.equal(x.warn,true)
    assert.match(x.title,/行情/)
    assert.doesNotMatch(x.title+x.detail,/未送审|冰点|SECRET/)
  }
})

test('区分本批模型 402、行情缺失和同期其他 402，计划不等于已完成',()=>{
  const plan={planned:2,completed:1,approved:1,pending:1,no_position:false}
  const quota=info({},{...plan,causes:['balance'],stopped:true})
  assert.match(quota.title,/已完成 1 \/ 2/)
  assert.match(quota.detail,/未完成 1.*余额或额度不足.*402.*停止重试/)
  const market=info({},{...plan,causes:['market'],system_402:['committee']})
  assert.match(market.detail,/行情或日线缺失/)
  assert.doesNotMatch(market.detail,/402|未送审/)
})
