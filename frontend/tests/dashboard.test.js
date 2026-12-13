import test from 'node:test'
import assert from 'node:assert/strict'
import {performanceOf,pilotStatus,closeProgress} from '../src/performance.js'
import {createLiveApi} from '../src/live-api.js'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'

test('区间收益、峰谷回撤与当前回撤：按时间排序，不外推，不把空值当作零',()=>{
  const run=amounts=>performanceOf(amounts.map((equity,i)=>({ts:i+1,equity})).reverse())
  const stats=run([10000,12000,9000,11000])
  assert.equal(stats.change.toFixed(2),'10.00')
  assert.equal(stats.worst,-25)
  assert.equal(stats.current.toFixed(2),'-8.33')
  assert.equal(run([1,1]).worst,0)
  assert.equal(run([5,0]).worst,-100)
  for(const rows of [[],[1],[0,10],[1,null],[1,Infinity],[1,-1]])assert.equal(run(rows),null)
})
test('资产历史独立只读，绑定盘别、期限和返回的账户',async()=>{
  const calls=[]
  const api=createLiveApi(async(path,opt)=>{
    calls.push([path,opt.method]);return {ok:true,json:async()=>[{account:'paper',ts:1,equity:0}]}
  },()=>'')
  await api.equity('paper',30)
  await assert.rejects(api.equity('live',60),/账户不匹配/)
  await assert.rejects(api.equity('paper',0),/无效区间/)
  assert.deepEqual(calls,[['/api/equity?account=paper&days=30','GET'],['/api/equity?account=live&days=60','GET']])
})
test('未定时、休市、失去心跳与实盘只读不能误报自动运行',()=>{
  const now='2026-12-11 10:00:00', t=Date.parse('2026-12-11T10:00:00+08:00')/1000
  const system={now,last_loop:t}
  const step={name:'AI 巡检决策',state:'run',when:'未开启定时'}
  const auto={ai_accounts:['paper'],llm_enabled:true,market_open:true,steps:[step]}
  const read=()=>pilotStatus(auto,system,'paper',false)
  assert.equal(read(),'定时巡检未开启')
  step.when='每 10 分钟'
  assert.equal(read(),'定时巡检已开启')
  auto.market_open=false;auto.phase_note='今天休市'
  assert.equal(read(),'今天休市')
  system.last_loop-=90
  assert.equal(read(),'监控心跳超时')
  assert.equal(pilotStatus(auto,system,'live',false),'实盘只读')
  assert.equal(pilotStatus(auto,system,'paper',true),'快照已过期')
})
test('正式首页与收藏的驾驶舱进入 Vue，保留指定盘别工具及回退入口',()=>{
  const html=readFileSync(new URL('../../web/index.html',import.meta.url),'utf8')
  const boot=html.match(/<script>([^]*?window\.vueLanding[^]*?)<\/script>/)[1]
  function start(hash,search='',stored='paper'){
    let destination=null
    runInNewContext(boot,{window:{},URLSearchParams,localStorage:{getItem:()=>stored},
      location:{hash,search,replace:s=>{destination=s}}})
    return destination
  }
  assert.equal(start(''),'/v2/#paper/home')
  assert.equal(start('','','live'),'/v2/#live/home')
  assert.equal(start('#cockpit'),'/v2/#paper/home')
  assert.equal(start('#desk'),'/v2/#live/home')
  assert.equal(start('#orders','?tools=live'),null)
  assert.equal(start('#cockpit','?tools=paper'),null)
  assert.equal(start('#settings'),null)
})

test('收盘进度区分等待、未完成、行情和 402；跨账户、过期快照不提示排程',()=>{
  const p={account:'paper',day:'20261201',state:'waiting',monitor_running:true,probe_code:402,
    next_check_at:Date.parse('2026-12-01T16:31:00+08:00')/1000,
    batch:{planned:10,completed:5,approved:1,wait:2,rejected:2,causes:['market']}}
  const current=closeProgress(p,'paper')
  assert.equal(current.detail,'通过 1 · 等待 2 · 未通过 2 · 未完成 5')
  assert.match(current.hint,/日 K.*402.*16:31/)
  assert.equal(closeProgress(p,'live'),null)
  assert.equal(closeProgress(null,'paper'),null)
  assert.doesNotMatch(closeProgress(p,'paper',true).hint,/16:31/)
  for (const change of [{day:'20261202'},{state:'exhausted'},{monitor_running:false}])
    assert.doesNotMatch(closeProgress({...p,...change},'paper').hint,/16:31/)
  p.batch.completed=6
  assert.equal(closeProgress(p,'paper'),null)
  p.batch={planned:0,completed:0,approved:0,wait:0,rejected:0,no_position:true}
  assert.match(closeProgress(p,'paper').detail,/仓位上限为零/)
})
