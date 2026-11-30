import assert from 'node:assert/strict'
import test from 'node:test'
import {startReadRecovery,READ_CHECK_MS} from '../src/read-recovery.js'
import {createLiveApi} from '../src/live-api.js'

test('可见页每10分钟只复查一次：隐藏、并发、切页、未到期与无故障不触发',async()=>{
  let scheduled,change,last=0,count=0,eligible=false,timerRemoved=false,resolve
  const visibility={hidden:false,addEventListener(k,f){change=f},removeEventListener(k,f){assert.equal(change,f);change=null}}
  const stop=startReadRecovery({visibility,eligible:()=>eligible,clock:()=>last,
    schedule(f,ms){scheduled=f;assert.equal(ms,600000);return 1},unschedule(id){assert.equal(id,1);timerRemoved=true},
    refresh(){count++;return new Promise(r=>{resolve=r})}})
  last=READ_CHECK_MS;await scheduled();assert.equal(count,0)
  visibility.hidden=true;eligible=true;await change();assert.equal(count,0)
  visibility.hidden=false;const p=change();await scheduled();assert.equal(count,1);resolve();await p
  last+=1000;await change();assert.equal(count,1)
  last+=READ_CHECK_MS;const p2=scheduled();assert.equal(count,2);stop();assert.equal(change,null);assert(timerRemoved);resolve();await p2
  last+=READ_CHECK_MS;await scheduled();assert.equal(count,2)
})
test('恢复计划仅从同一账户只读接口取得；接口失败不清空候选或伪造下次时间',async()=>{
  let mode='ok';const methods=[]
  const api=createLiveApi(async(url,init)=>{
    methods.push(init.method);if(url.startsWith('/api/recovery/')){
      if(mode==='error')throw new TypeError('fixture')
      return {ok:true,json:async()=>({account:mode==='other'?'live':'paper',state:'retry_wait',label:'待复查',next_check_at:1000,interval_sec:600})}
    }
    return {ok:true,json:async()=>url.startsWith('/api/screen')?{latest:{account:'paper',candidates:[{symbol:'X'}]}}:[]}
  },()=>'')
  const fresh=await api.read('screen','paper');assert.equal(fresh.recovery.next_check_at,1000)
  for(mode of ['error','other']){const r=await api.read('screen','paper');assert.equal(r.recovery.next_check_at,null);assert.equal(r.latest.candidates.length,1);assert.equal(r.recovery.state,'unavailable')}
  assert(methods.every(v=>v==='GET'))
})
