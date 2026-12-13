import test from 'node:test'
import assert from 'node:assert/strict'
import {paperFills} from '../src/paper-fills.js'
const row=(id,source,side,extra={})=>({account:'paper',id,source,side,...extra})
test('AI 买卖只认模拟成交来源和决策号；计划、规则、人工与实盘不能冒充 AI',()=>{
  const d=paperFills([row(1,'ai','buy',{decision_id:3,pnl:450}),row(2,'ai','sell',{decision_id:4,pnl:0}),
    row(3,'plan','sell',{note:'AI',pnl:-5.2}),row(4,'rule','sell',{pnl:null}),
    row(5,'manual','buy',{decision_id:7}),row(6,'ai','sell',{account:'live',decision_id:8}),null])
  assert.deepEqual(d.rows.map(r=>[r.kind,r.decision,r.realized]),[
    ['aiBuy',3,null],['aiSell',4,0],['plan',null,-5.2],['rule',null,null],['manual',null,null]])
  assert.equal(d.groups.reduce((n,g)=>n+g.count,0),5)
})
test('未看到 AI 卖出时保留零笔，不从卖出备注或缺失编号推断',()=>{
  const d=paperFills([row(1,'ai','sell'),row(2,'ai','sell',{decision_id:'5'}),
    row(3,'ai','other',{decision_id:4}),row(4,'plan','buy'),row(5,'__proto__','sell',{note:'AI 卖出'}),
    row(6,'ai','sell',{decision_id:0}),row(7,'rule','buy')])
  assert.deepEqual(d.groups.map(g=>[g.kind,g.count]),[['aiBuy',0],['aiSell',0],['unknown',7]])
  assert.ok(d.rows.every(r=>r.decision===null))
})
test('重复、无效的成交号不计数，空账户保留空态',()=>{
  assert.equal(paperFills([row(1,'ai','buy'),row(1,'plan','sell')]),null)
  assert.equal(paperFills([row(undefined,'rule','sell')]),null)
  assert.deepEqual(paperFills([]).rows,[])
})
