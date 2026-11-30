import test from 'node:test'
import assert from 'node:assert/strict'
import {createLiveApi} from '../src/live-api.js'

test('驾驶舱行情带与所选账户共用一次 overview；平盘、缺报价和跌幅不混淆',async()=>{
  const calls=[]
  const indexes=[{name:'平盘样本',price:101,pct:0},{name:'缺报价样本',price:null,pct:null},{name:'下跌样本',price:92,pct:-1.75}]
  const overview={accounts:{paper:{account:'paper',positions:[],equity:31}, live:{account:'live',positions:[],equity:91}},indexes:[...indexes,null]}
  const api=createLiveApi(async(p,o)=>{calls.push([p,o.method])
    const data=p==='/api/overview'?overview:p==='/api/status'?{now:'00:10'}:{today:{},steps:[]}
    return {ok:true,json:async()=>data}},()=>'')
  const result=await api.read('home','paper')
  assert.equal(result.snapshot.equity,31); assert.deepEqual(result.indexes,indexes)
  assert.deepEqual(calls.sort(),[['/api/autopilot?account=paper','GET'],['/api/overview','GET'],['/api/status','GET']])
  delete overview.indexes
  const missing=await api.read('home','live')
  assert.deepEqual(missing.indexes,[]); assert.equal(missing.snapshot.equity,91)
})
