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

const candidates=[
  {symbol:'sh600000',rank:1,name:'候选甲'},
  {symbol:'sz000001',rank:2,name:'候选乙'},
  {symbol:'sh600001',rank:3,name:'候选丙'}
]
const entries=candidates.map(c=>({...c,name:'旧名称',view:c.rank===1?'skip':'watch',strength:'放量站稳',risk:'仍需观察承接'}))
const observation={status:'done',planned:3,items:entries}
const pool=(o=observation,s={},b={})=>info({candidates,...s},{observation:o,...b}).observation

test('研究观察只读同一批历史，不等于正式送审；按候选原排名和名称展示',async()=>{
  const routes=[]
  const api=createLiveApi(async(path,init)=>{
    routes.push([path,init.method])
    return {ok:true,json:async()=>({...history,items:[{...row,observation}]})}
  },()=>'')
  const x=screenBatch('paper',{...screen,candidates},await api.closeHistory('paper'))
  assert.deepEqual(routes,[['/api/recovery/history?account=paper','GET']])
  assert.match(x.title,/正式开仓未送审/)
  assert.match(x.observation.label,/研究 3 只 · 观察 2 只/)
  assert.equal(x.observation.items[1].name,'候选乙')
  assert.equal(x.observation.items[0].view,'skip')
  assert.equal(x.observation.items[1].view,'watch')
  assert.equal(x.observation.items[2].risk,'仍需观察承接')
  assert.doesNotMatch(JSON.stringify(x),/旧名称|已批准|已通过/)
  assert.deepEqual(pool({...observation,items:[...entries].reverse()}),x.observation)
  assert.equal(pool({...observation,planned:1,items:[entries[2]]}).items[0].rank,3)
})

test('研究面板不跨账户、批次、行情状态或正式审核计划，不改变旧批次',()=>{
  const live={...screen,candidates,account:'live'}
  assert.equal(screenBatch('live',live,{...history,account:'live',items:[{...row,observation}]}).observation,undefined)
  for(const x of [pool(observation,{screen_id:33}),pool(observation,{},{day:'20261217'}),
    pool(observation,{regime:{...regime,risk_error:'异常'}}),pool(observation,{regime:{...regime,position_cap:0.1}}),
    pool(observation,{},{no_position:false}),pool(observation,{},{planned:1,pending:1}),info().observation]){
    assert.equal(x,undefined)
  }
})

test('未完成、跳过或异常不展示股票，非法观察数据不影响候选页',()=>{
  for(const status of ['running','skipped','error']){
    const pending=pool({status,planned:status==='skipped'?0:3,reason:'请核查',items:[]})
    assert.equal(pending.status,status)
    assert.equal(pending.reason,'请核查')
    assert.deepEqual(pending.items,[])
    assert.equal(pool({...observation,status}),null)
  }
  assert.equal(pool({status:'error',planned:3,items:[],reason:'https://example.org/SECRET'}).reason,'')
  for(const bad of [false,{},[],{...observation,status:'approved'},{...observation,planned:0},
    {...observation,planned:4},{...observation,planned:2},{...observation,items:null},
    {...observation,items:[entries[0],entries[1],entries[0]]}]) assert.equal(pool(bad),null)
  for(const bad of [null,{rank:2},{symbol:'sh600999'},{view:'approved'},{risk:42},
    {strength:'<img>'},{strength:'允许买入'},{risk:'a'.repeat(65)}]){
    const item=bad===null?bad:{...entries[0],...bad}
    assert.equal(pool({...observation,planned:1,items:[item]}),null)
  }
})
