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
