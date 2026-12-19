import test from 'node:test'
import assert from 'node:assert/strict'
import {paperBrief} from '../src/paper-brief.js'
const t=Date.parse('2026-12-01T08:45:00+08:00')/1000
const brief=(fields,stale=false)=>paperBrief({paper_brief:{account:'paper',...fields}},{now:'2026-12-01 08:45:00'},stale)
test('实盘与无效成交不能进入模拟盘',()=>{
  assert.equal(brief({account:'live'}),null)
  const trade={id:1,account:'paper',ts:t,symbol:'sz000001',side:'sell',source:'ai',shares:100,price:10}
  assert.equal(brief({trade}).trade,null)
  assert.equal(brief({trade:{...trade,decision_id:2,account:'live'}}).trade,null)
  assert.equal(brief({trade:{...trade,source:'plan'}}).trade.source,'持仓计划')
})
test('理由不能决定状态；不从模型文字推断成交和故障',()=>{
  const base={id:3,at:t,side:'buy',symbol:'sh600001',reason:'已成交 402'}
  const {items}=brief({items:[{...base,state:'filled'},{...base,state:'rejected',denial:'confidence'},{...base,state:'general'}]})
  assert.equal(items[0].title,'回执待核实')
  assert.match(items[1].title,/置信度不足/)
  assert.match(items[2].title,/未指定账户/)
})
test('402 恢复顺序、过期快照及历史日期',()=>{
  const d={at:t,state:'after_balance',balance_at:t-600}
  const {channels}=brief({channels:{decision:d,committee:{...d,balance_at:t+1}}})
  assert.equal(channels[0].previous,'12-01 08:35')
  assert.equal(channels[0].tone,'good')
  assert.equal(channels[1].tone,'')
  assert.equal(brief({channels:{decision:d}},true).channels[0].tone,'')
  assert.equal(brief({}).usage,'用量记录不可用')
})
test('收盘任务必须同日、监控在线、复查时间未过期才显示',()=>{
  const system={now:'2099-01-01 15:15:00'}
  const p={account:'paper',state:'waiting',monitor_running:true,day:'20990101',next_check_at:Date.parse('2099-01-01T15:25:00+08:00')/1000}
  const read=(fields,stale=false)=>paperBrief({paper_brief:{account:'paper'},recovery:{...p,...fields}},system,stale).check
  assert.equal(read({}),'01-01 15:25')
  for(const patch of [{state:'done'},{account:'live'},{monitor_running:false},{day:'20981231'},{next_check_at:p.next_check_at-600}])assert.equal(read(patch),'')
  assert.equal(read({},true),'')
})

const expired={account:'paper',symbol:'sz000001',prior:44,expired_at:t-86000,state:'expired'}
const hint={...expired,id:91,at:t-100,state:'prompted'}
const card=(r,stale)=>brief({recheck:r},stale).recheck
test('到期并非复核，未明确决定不称观望',()=>{
  assert.match(card(expired).title,/暂无复核回执/)
  assert.equal(card(hint).title,'已提醒 AI')
  assert.equal(card({...hint,state:'hold'}).title,'AI 选择观望')
  assert.equal(card({...hint,account:'live'}),null)
  assert.equal(card({...hint,at:t-86500,expired_at:t-90000}),null)
  assert.equal(card(expired,true),null)
})
test('新审核、审核批准和成交逐级核实',()=>{
  const r={...hint,run:55}
  for(const [state,word] of [['referred','已送审'],['declined','未通过'],['error','出错'],['approved','审核通过'],['rejected','被拒']]){
    const row=card({...r,state})
    assert(row.title.includes(word))
    assert.equal(row.link,'#paper/reviews')
  }
  const fill={...r,state:'filled',trade_id:18}
  assert.equal(card(fill).link,'#paper/holdings')
  for(const change of [{trade_id:0},{run:44},{prior:0},{at:NaN},{symbol:'x'}])assert.equal(card({...fill,...change}),null)
})

const balance={account:'paper',symbol:'sh600694',prior:8,failed_at:t-700,state:'interrupted'}
const reminded={...balance,id:20,at:t-80,state:'prompted'}
const recovery=(r,stale=false)=>brief({balance_review:r},stale).balanceReview
test('模型渠道恢复不能冒充额度复审，过期或错户隐藏',()=>{
  assert.equal(brief({channels:{committee:{state:'after_balance',at:t,balance_at:t-900}}}).balanceReview,null)
  assert.match(recovery(balance).title,/额度中断/)
  assert.match(recovery(reminded).title,/提醒/)
  assert.match(recovery({...reminded,state:'hold'}).title,/观望/)
  assert.match(recovery({...reminded,state:'denied',denial:'risk'}).detail,/风控/)
  for(const patch of [{account:'live'},{symbol:'bad'},{failed_at:t-86400},{failed_at:t+999},{id:0},{at:t-999},{run:9}]){
    assert.equal(recovery({...reminded,...patch}),null)
  }
  assert.equal(recovery(balance,true),null)
  const broken=brief({balance_review_unavailable:true,balance_review:balance})
  assert.equal(broken.balanceReview,null)
  assert.equal(broken.balanceUnavailable,true)
})
test('首场 402、复审结果和后续独立决策的成交逐级展示',()=>{
  const a={...reminded,run:9}
  for(const [state,label] of [['reviewing','进行中'],['balance_again','再次遇到 402'],['error','出错'],
    ['wait','等待'],['declined','未通过'],['approved','曾通过'],['unverified','重新送审']]){
    const row=recovery({...a,state})
    assert(row.title.includes(label))
    assert.equal(row.link,'#paper/reviews')
  }
  const done={...a,state:'filled',follow:21,trade_id:9}
  assert.match(recovery(done).detail,/新决策 #21 对应模拟成交 #9/)
  assert.equal(recovery(done).link,'#paper/holdings')
  for(const patch of [{follow:20},{follow:0},{run:8},{trade_id:null},{state:'approved'},{state:'constructor'}]){
    assert.equal(recovery({...done,...patch}),null)
  }
})

test('到价复审 402 单列来源，不承诺补单，不丢失后续回执',()=>{
  const watch={...balance,source:'entry_watch'}
  assert.equal(recovery(watch).origin,'到价复审')
  assert.match(recovery(watch).detail,/当日盯盘.*不会补发旧单/)
  assert.equal(recovery(balance).origin,'原审核')
  assert.equal(recovery({...reminded,source:'entry_watch'}).origin,'到价复审')
  assert.equal(recovery({...watch,account:'live'}),null)
})
