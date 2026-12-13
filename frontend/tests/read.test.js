import test from 'node:test'
import assert from 'node:assert/strict'
import {createReadResource} from '../src/resource.js'

const deferred=()=>{let ok,fail;const promise=new Promise((a,b)=>{ok=a;fail=b});return {promise,ok,fail}}
test('迟到的上次请求不能覆盖新列表',async()=>{
  const state=createReadResource(),old=deferred(),fresh=deferred()
  let firstSignal
  const a=state.load(signal=>{firstSignal=signal;return old.promise})
  const b=state.load(()=>fresh.promise)
  assert.equal(firstSignal.aborted,true);assert.equal(state.loading.value,true)
  fresh.ok(2);await b;old.ok(1);await a
  assert.equal(state.value.value,2);assert.equal(state.loading.value,false)
})
test('刷新失败保留旧列表；清空模式不泄漏旧详情；可在原位重新读取',async()=>{
  const state=createReadResource()
  await state.load(async()=>['旧列表'])
  await state.load(async()=>{throw new Error('断连')})
  assert.deepEqual(state.value.value,['旧列表']);assert.equal(state.error.value,'断连')
  const wait=deferred(),promise=state.load(()=>wait.promise,{clear:true})
  assert.equal(state.value.value,null);wait.ok('新详情');await promise
  assert.equal(state.value.value,'新详情');assert.equal(state.error.value,'')
})
test('卸载后迟到的请求不会写回错误状态',async()=>{
  const state=createReadResource(),old=deferred()
  const a=state.load(()=>old.promise);state.cancel();old.fail(new Error('abort'));await a
  assert.equal(state.loading.value,false);assert.equal(state.value.value,null);assert.equal(state.error.value,'')
})
