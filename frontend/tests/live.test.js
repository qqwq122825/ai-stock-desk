import test from 'node:test'
import assert from 'node:assert/strict'
import {referralSummary,pendingDetails,linkBatchApprovals,createLiveApi,createRetryGate,explainFailure,reviewState,canRetry,mergedReviews,newestBySymbol} from '../src/live-api.js'
const reply=(val,status=200)=>({ok:status>=200 && status<300,status,json:async()=>val})
const fixture=(respond,token='')=>{
  const calls=[]
  return {calls,api:createLiveApi(async(path,init)=>{calls.push({path,...init});return respond(path,init)},()=>token)}
}
const fail={id:3,symbol:'sz000001',name:'样例甲',account:'paper',status:'error'}
const snap=a=>({account:a,positions:[],equity:a==='paper'?1234:980})
test('正式首页和持仓从生产接口契约读取，账户快照和成交不混用',async()=>{
  const {api,calls}=fixture(path=>reply(({
    '/api/status':{now:'2026-11-30 15:30:00'},
    '/api/autopilot?account=live':{today:{committee:1},steps:[]},
    '/api/overview':{accounts:{paper:snap('paper'),live:snap('live')}},
    '/api/trades?account=live':[{account:'paper',id:123},{account:'live',id:456}]
  })[path]),'fixture')
  const home=await api.read('home','live'), holdings=await api.read('holdings','live')
  assert.equal(home.snapshot.equity,980);assert.deepEqual(holdings.trades,[{account:'live',id:456}])
  assert(calls.every(c=>c.method==='GET' && c.credentials==='same-origin' && c.headers['X-Token']==='fixture' && !c.path.includes('token')))
  await assert.rejects(api.read('screen','invalid'),/账户/)
})
test('最近选股用 latest.account，不用正在选股的进程账户；历史空账户仅映射到模拟盘',async()=>{
  const rLive={...fail,id:4,account:'live'}
  const rows=[{...fail,account:null},rLive,{...fail,id:8,account:'live'}]
  const {api}=fixture(path=>reply(path.startsWith('/api/screen')?{account:'paper',latest:{account:'live',candidates:[]}}:rows))
  const out=await api.read('screen','live')
  assert.equal(out.latest.account,'live');assert.deepEqual(out.reviews.map(x=>x.id),[8,4])
  assert.deepEqual((await api.read('reviews','paper')).reviews.map(x=>x.id),[3])
  await assert.rejects(api.read('screen','paper'),/不匹配/)
})
test('空数据与读取错误分开，认证错误提示不回显密钥',async()=>{
  const {api}=fixture(path=>reply(path.startsWith('/api/screen')?{latest:null}:[]))
  const empty=await api.read('screen','paper'); assert.equal(empty.latest,null);assert.deepEqual(empty.reviews,[]);assert.equal(empty.recovery.state,'unavailable')
  for(const [res,re] of [[reply({login:true},401),/重新登录/],[reply({error:'token SECRET'},401),/接口认证失败/],[reply(null,503),/503/],[reply({}),/列表/]]){
    const {api:a}=fixture(()=>res);await assert.rejects(a.read('reviews','paper'),re)
  }
  assert(!explainFailure('authentication failed privatevalue').includes('privatevalue'))
})
test('详情核对 id、账户、股票，拒绝错配；参数不能注入 URL',async()=>{
  const {api,calls}=fixture(()=>reply({...fail,account:null,opinions:[]}))
  assert.equal((await api.detail('paper',3,fail.symbol)).id,3)
  await assert.rejects(api.detail('live',3,fail.symbol),/不匹配/)
  await assert.rejects(api.detail('paper',4,fail.symbol),/不匹配/)
  await assert.rejects(api.detail('paper',3,'other'),/不匹配/)
  await assert.rejects(api.detail('paper','3?token=x',fail.symbol),/编号/)
  assert.deepEqual(calls.map(c=>[c.path,c.method]),[3,3,4,3].map(i=>['/api/committee/'+i,'GET']))
})
test('拒绝、等待、成功、运行中、无记录和实盘均不能发起重试',async()=>{
  const {api,calls}=fixture(()=>{throw Error('意外的网络写入')})
  for(const [a,r] of [['live',fail],['paper',{...fail,account:'live'}],['paper',null],
                        ...['approved','rejected','external','running','wait'].map(status=>['paper',{...fail,status}]),
                        ['paper',{...fail,watch:{status:'active'}}],['paper',{...fail,decision:'wait'}]]){
    assert.equal(canRetry(a,r),false);await assert.rejects(api.retry(a,r),/只允许/)
  }
  assert.equal(reviewState({...fail,status:'rejected',decision:'wait'}),'wait')
  assert.equal(reviewState({...fail,status:'rejected'}),'rejected')
  assert.equal(calls.length,0)
})
test('费用确认取消不请求；连点只 POST 一次，复用回执，后续查进度只有 GET',async()=>{
  let finish
  const {api,calls}=fixture((path,opt)=>opt.method==='POST'?new Promise(ok=>{finish=()=>ok(reply({run_id:11,status:'running',started:false}))}):reply([{...fail,id:11,status:'approved'}]))
  const submit=createRetryGate(api)
  assert.equal(await submit('paper',fail,()=>false),null)
  const a=submit('paper',fail,m=>m.includes('消耗额度'))
  assert.equal(await submit('paper',fail,()=>true),null)
  finish();const res=await a
  assert.equal(res.started,false);assert.equal(res.row.id,11);assert.equal(res.row.error,undefined)
  const rows=mergedReviews([fail],[res.row]);assert.equal(newestBySymbol(rows).get(fail.symbol).status,'running')
  const fresh=await api.reviews('paper');assert.equal(newestBySymbol(mergedReviews(fresh,[res.row])).get(fail.symbol).status,'approved')
  assert.deepEqual(calls.map(c=>[c.method,c.path]),[['POST','/api/committee/retry'],['GET','/api/committee?account=paper']])
  assert.deepEqual(JSON.parse(calls[0].body),{account:'paper',run_id:3})
})

test('批准复盘仅 GET，拒绝错账户、重复会议和缺失盈亏；零收益是有效结果',async()=>{
  const row={id:7,symbol:'sz000001',finished_at:100,end_at:101,has_session:true,
    buys:1,window:'expired',outcome:'closed',net_pnl:0,fees:5}
  let data={account:'paper',hours:30,items:[row]}
  const {api,calls}=fixture(()=>reply(data))
  assert.equal((await api.outcomes('paper')).items[0].net_pnl,0)
  await assert.rejects(api.outcomes('live'),/不匹配/)
  for(const rows of [[row,row],[{...row,net_pnl:null}],[{...row,fees:null}],[{...row,end_at:1}]]){
    data.items=rows;await assert.rejects(api.outcomes('paper'),/不完整/)
  }
  assert(calls.every(c=>c.method==='GET'&&c.path.startsWith('/api/committee/outcomes?account=')))
})

test('批准后决策按决策去重，不接受负数、虚假回执数量或缺少观望编号',async()=>{
  const trace={decisions:2,holds:0,unscoped_holds:1,last_hold:384,requests:1,denied:1,reviewing:0,incomplete:0}
  const row={id:7,symbol:'sz000001',finished_at:100,end_at:101,has_session:true,
    buys:0,window:'expired',outcome:'unlinked',trace}
  const {api}=fixture(()=>reply({account:'paper',hours:30,items:[row]}))
  for(const x of [trace,null,undefined]){
    row.trace=x;assert.equal((await api.outcomes('paper')).items[0].id,7)
  }
  for(const x of [{holds:2},{denied:2},{last_hold:null},{incomplete:-1},{requests:3},{reviewing:2}]){
    row.trace={...trace,...x};await assert.rejects(api.outcomes('paper'),/不完整/)
  }
})

test('收盘历史仅 GET，跨盘、重复批次、分项不符、未完成代码重复不予展示',async()=>{
  const totals={planned:3,completed:1,approved:0,wait:1,rejected:0,pending:2}
  const r={...totals,day:'20261211',screen_id:27,stopped:true,causes:[],system_402:['probe'],pending_symbols:['sh600036','sz000001']}
  let data={items:[r],account:'paper',totals,usage:'read',skipped:0}
  const {api,calls}=fixture(()=>reply(data))
  assert.equal((await api.closeHistory('paper')).totals.wait,1)
  await assert.rejects(api.closeHistory('live'),/统计不完整/)
  for(const items of [[{...r,pending_kinds:{sz000001:'PRIVATE'}}],[{...r,pending_kinds:{sz000002:'market'}}],[r,r],[{...r,completed:2}],[{...r,pending_symbols:['sz000001','sz000001']}],[{...r,approved:1,wait:0}]]){
    data.items=items;await assert.rejects(api.closeHistory('paper'),/统计不完整/)
  }
  assert(calls.every(c=>c.method==='GET'&&c.path.startsWith('/api/recovery/history?account=')))
})

test('按账户、原批时间、代码和会议号关联，漏项及冲突不推断为未成交',()=>{
  const ref={symbol:'sh600001',run_id:123}
  const r={screen_id:27,day:'20261211',started_at:1796972830,approved:1,pending_symbols:[],approval_refs:[ref]}
  const item={id:123,symbol:ref.symbol,finished_at:1796975064,window:'expired',has_session:false,buys:0}
  const h={account:'paper',items:[r]},o={account:'paper',items:[item]}
  assert.deepEqual(linkBatchApprovals(h,o).get(27),[item])
  for(const bad of [null,{...o,account:'live'},{...o,items:[]},...[{symbol:'sz000001'},{id:124},
    {finished_at:r.started_at-1},{finished_at:item.finished_at+86400}].map(x=>({...o,items:[{...item,...x}]}))])
    assert.equal(linkBatchApprovals(h,bad).size,0)
  for(const patch of [{started_at:null},{approval_refs:undefined},{approval_refs:[null,null]},
      {pending_symbols:[ref.symbol]},{approval_refs:[ref,ref],approved:2}])
    assert.equal(linkBatchApprovals({...h,items:[{...r,...patch}]},o).size,0)
  assert.equal(linkBatchApprovals({...h,items:[r,{...r,screen_id:28}]},o).size,0)
})

test('待审核只关联本批本账户自动会议；缺失、来源冲突和后来出现新结论不凭空归因',()=>{
  const r={day:'20261211',started_at:1796972830,pending_symbols:['sz000001','sz000002','sz000003','sz000004'],
    pending_kinds:{sz000002:'deferred',sz000003:'market',sz000004:'balance'}}
  const a={id:123,ts:r.started_at+20,account:'paper',intent:'open',mode:'builtin',trigger:'每日收盘自动',
    symbol:'sz000001',status:'error',error:'PRIVATE 402'}
  const entries=pendingDetails(r,[a],'paper')
  assert.deepEqual(entries.map(x=>x.kind),['failed','deferred','market','balance'])
  assert.equal(entries[0].run_id,123)
  assert(!JSON.stringify(entries).includes('PRIVATE'))
  for(const patch of [{ts:r.started_at-1},{ts:r.started_at+7200},{trigger:'manual'},{account:'live'},{intent:'add'},
    {mode:'external'},{status:'running'},{id:null}]){
    assert.equal(pendingDetails(r,[{...a,...patch}],'paper')[0].kind,'unknown')
  }
  assert.equal(pendingDetails(r,[a,{...a,id:124,status:'approved'}],'paper')[0].kind,'unknown')
  assert.equal(pendingDetails(r,[{...a,symbol:'sz000002'}],'paper')[1].kind,'unknown')
  assert.equal(pendingDetails({...r,started_at:undefined},[a],'paper')[0].kind,'unknown')
})

test('被拒来源仅接受固定分类、正整数和与被拒条数相符的合计，兼容旧回执',async()=>{
  const trace={decisions:3,holds:0,unscoped_holds:0,last_hold:null,requests:3,denied:3,reviewing:0,incomplete:0}
  const row={id:7,symbol:'sz000001',finished_at:100,end_at:101,has_session:true,
    buys:0,window:'expired',outcome:'unlinked',trace}
  const {api}=fixture(()=>reply({account:'paper',hours:30,items:[row]}))
  for(const parts of [undefined,{risk:1,entry:1,unknown:1},{multiple:3}]){
    trace.denial_sources=parts;assert.equal((await api.outcomes('paper')).items[0].trace.denied,3)
  }
  for(const parts of [null,[],{risk:1},{risk:3,review:0},{entry:1.5,execution:1.5},{other:3},{constructor:3}]){
    trace.denial_sources=parts;await assert.rejects(api.outcomes('paper'),/不完整/)
  }
})

test('转审会议只统计同账户、唯一编号，历史终审报错不当作投资否决或可收费重试',()=>{
  const items=['legacy_error','error','approved','wait','noted','pass'].map((state,i)=>({id:i+1,state,count:i+1}))
  const data={items,account:'paper',scanned:123,partial:false,receipts:22,unmatched:1}
  const r=referralSummary(data,'paper')
  assert.deepEqual([r.denied,r.failed,r.counts.approved,r.counts.wait],[2,2,1,1])
  for(const changed of [{account:'live'},{unmatched:0},{partial:0},{scanned:601},{items:null},
    {items:[{id:1,count:21,state:'toString'}]},{items:[null]},
    {items:[{id:1,count:20,state:'wait'},items[0]]}]){
    assert.equal(referralSummary({...data,...changed},'paper'),null)
  }
  const old={...fail,status:'rejected',decision:'pass',final_error:true}
  assert.equal(reviewState(old),'error')
  assert.equal(reviewState({...old,final_error:undefined,final:{error:true}}),'error')
  assert.equal(canRetry('paper',old),false)
})
