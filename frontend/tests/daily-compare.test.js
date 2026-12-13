import test from 'node:test'
import assert from 'node:assert/strict'
import {createLiveApi} from '../src/live-api.js'
import {readComparison,strategies} from '../src/daily-compare.js'
import {createReadResource} from '../src/resource.js'
const symbol='sh600865'
const fixture=()=>({symbol,requested:120,days:82,warmup:60,state:'ready',start:'2026-07-01',end:'2026-11-06',buy_hold_pct:2,
  rows:Object.keys(strategies).map(strategy=>({strategy,return_pct:0,excess_pct:-2,max_drawdown_pct:0,
    fees:0,trades:0,win_rate_pct:null,holding_at_end:false,blocked_sells:0,pending_exit:null,trade_log:[]}))})
test('一只股票四策略只有一次 GET，不默认发起写操作，不带账户或自定义参数',async()=>{
  const calls=[]
  const api=createLiveApi(async(path,init)=>{
    calls.push([path,init.method,init.body]);return {ok:true,json:async()=>fixture()}
  },()=>'')
  assert.equal((await api.compareDaily(symbol,120)).rows.length,4)
  for(const args of [['',120],['../',120],[symbol,500],[symbol,'60']])await assert.rejects(api.compareDaily(...args))
  assert.deepEqual(calls,[['/api/backtest/compare?symbol=sh600865&days=120','GET',undefined]])
})
test('短历史不等价于零收益，拒绝错股、缺项、无效收益和订单混入',()=>{
  const x=fixture()
  assert.equal(readComparison({...x,days:1,state:'insufficient',rows:[]},symbol,120).state,'insufficient')
  for(const update of [x=>x.symbol='sz000001',x=>x.rows.pop(),x=>x.days=122,x=>x.requested=60,x=>x.end='2026-09-31',
    x=>x.rows.reverse(),x=>x.rows[2].return_pct=null,x=>x.rows[0].excess_pct=0,x=>x.rows[1].trades=1,
    x=>x.rows[0].win_rate_pct=0,x=>x.rows[1].pending_exit={},x=>x.rows[1].fees=-1]){
    const f=fixture();update(f);assert.throws(()=>readComparison(f,symbol,120))
  }
})
test('持仓与受阻退出不是已卖，最多 20 笔的截断记录允许首笔是卖出',()=>{
  const x=fixture(),r=x.rows[0]
  const buy={side:'buy',date:'2026-07-03',price:10,shares:100,why:'信号'}
  r.holding_at_end=true;r.blocked_sells=1
  r.pending_exit={side:'sell',signal_date:'2026-11-05',blocked_opens:1,why:'出场'}
  r.trade_log=[buy]
  assert.equal(readComparison(x,symbol,120).rows[0].trades,0)
  r.trades=10;r.win_rate_pct=20
  r.trade_log=Array.from({length:20},(_,i)=>({...buy,date:'2026-07-'+(10+i),side:i%2?'buy':'sell',signal_date:'2026-07-'+String(9+i).padStart(2,'0'),pnl:10,blocked_opens:0}))
  assert.equal(readComparison(x,symbol,120).rows[0].trade_log.length,20)
  r.trade_log[3].date='2026-03-01'
  assert.throws(()=>readComparison(x,symbol,120))
})
test('改区间、切走或收起后，不接受过时响应',async()=>{
  const res=createReadResource()
  let finish
  const pending=res.load(()=>new Promise(ok=>{finish=ok}))
  await res.load(()=>Promise.resolve(60),{clear:true});finish(120);await pending
  assert.equal(res.value.value,60)
  const next=res.load(()=>new Promise(ok=>{finish=ok}),{clear:true})
  res.cancel();finish(250);await next
  assert.equal(res.value.value,null)
})
