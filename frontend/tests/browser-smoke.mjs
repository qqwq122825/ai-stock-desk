// Optional end-to-end check: npm run build && CHROME_BIN=/path/to/chrome node tests/browser-smoke.mjs
// Uses only a loopback fixture server, ephemeral Chrome profile and invented stocks. No production access.
import http from 'node:http'
import {spawn} from 'node:child_process'
import {mkdtemp,readFile,rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import path from 'node:path'
import assert from 'node:assert/strict'
import {fileURLToPath} from 'node:url'
const dist=fileURLToPath(new URL('../../web/v2/',import.meta.url))
const index=await readFile(path.join(dist,'index.html'),'utf8')
const who=process.env.CHROME_BIN || (process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':'chromium')
const screenTs=Math.floor(Date.now()/1000)-120
const base={id:4,ts:screenTs+1,account:'paper',symbol:'FIX-A',name:'模拟样本甲',status:'error'}
const second={id:3,account:'paper',symbol:'FIX-B',name:'模拟样本乙',status:'rejected',decision:'wait'}
let requests=[],posted=false,reads=0,usageReads=0
const latest=()=>({...base,id:5,status:reads>=2?'approved':'running'})
const acc=a=>({account:a,positions:[],equity:a==='paper'?12345:6789})
const planned=Math.floor(Date.now()/1000)+600
const plannedLabel=new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',hourCycle:'h23',timeZone:'Asia/Shanghai'}).format(planned*1000)
const recovery=a=>({account:a,screen_id:27,day:'20300104',state:a==='paper'?'waiting':'outside_window',
  label:a==='paper'?'等待下次连接检查':'不在收盘恢复时段',next_check_at:a==='paper'?planned:null,interval_sec:600,window:'15:05–17:00',
  attempts:1,max_attempts:3,probes:1,max_probes:6,pending_symbols:a==='paper'?['FIX-A']:[],monitor_running:true})
const probe=`(async()=>{
  const wait=async fn=>{let x;for(let i=0;i<180;i++){if(x=fn())return x;await new Promise(r=>setTimeout(r,70))}throw Error('超时: '+fn)}
  const text=(sel,s,root=document)=>[...root.querySelectorAll(sel)].find(x=>x.textContent.trim()===s)
  const click=(sel,s)=>{const x=text(sel,s);if(!x)throw Error('找不到 '+s);x.click()}
  const has=s=>document.body.innerText.includes(s)
  const check=(v,s)=>{if(!v)throw Error(s)}
  try{
    await wait(()=>has('12,345.00'));click('a','今日选股')
    await wait(()=>text('button','重试审核'));const old=location.href
    const summary=()=>document.querySelector('[aria-label="审核进度与故障恢复"]')
    const nd=(label,n)=>[...summary().querySelectorAll('li')].some(li=>li.innerText.includes(label) && li.querySelector('b')?.textContent===String(n))
    await wait(()=>summary()?.innerText.includes('等待下次连接检查'))
    check(summary().innerText.includes('计划检查') && summary().innerText.includes('${plannedLabel}') && summary().innerText.includes('北京时间'),'未显示服务端计划检查时间')
    check(nd('审核出错',1) && nd('等条件',1) && nd('未见审核',1),'候选状态统计不正确')
    click('button','只看失败');await wait(()=>text('button','显示全部') && !text('strong','模拟样本乙'))
    const row=text('strong','模拟样本甲').closest('tr')
    check(row.innerText.includes('本批待恢复'),'已计划的同批次失败候选无恢复指示')
    check(!text('strong','模拟样本丙') && row.querySelector('.rank').innerText==='2','失败筛选改变原排名或显示未审核')
    check([...document.querySelectorAll('button')].filter(b=>b.innerText==='重试审核').length===1,'等待/未通过错误地显示了重试')
    text('button','查看详情',row).click();await wait(()=>has('会议 #4') && has('样本意见'))
    check(location.href===old && row.isConnected,'查看详情意外跳转')
    let count=0;window.confirm=m=>{if(!m.includes('消耗额度'))throw Error('未告知模型费用');return ++count>1}
    text('button','重试审核',row).click();await new Promise(r=>setTimeout(r,0));await wait(()=>text('button','重试审核',row) && !text('button','重试审核',row).disabled)
    text('button','重试审核',row).click()
    await wait(()=>has('会议 #5'));await wait(()=>text('span','已通过',row))
    check(location.href===old && row.isConnected && text('strong','模拟样本甲'),'开启失败筛选后的重试意外跳转或丢失进度行')
    await wait(()=>summary().innerText.includes('本次重试的 1 行保留'))
    check(!row.innerText.includes('本批待恢复'),'已成功的新会议冒用旧会议的故障恢复标记')
    check(nd('审核出错',0) && nd('已通过',1),'重试成功后故障计数没有更新')
    click('button','显示全部');await wait(()=>text('strong','模拟样本乙') && text('strong','模拟样本丙'))
    click('a','投研委员会');await wait(()=>text('h1','投研委员会') && text('strong','模拟样本甲'))
    await wait(()=>has('未覆盖常规交易时段') && has('+89.00 元') && has('含费用 11.00 元'))
    check(nd('审核出错',0) && nd('已通过',1) && nd('等条件',1),'委员会按历史失败次数而不是最近结论统计')
    click('button','只看失败');await wait(()=>has('当前列表没有审核失败的股票'))
    click('button','显示全部');await wait(()=>text('strong','模拟样本甲'))
    click('button','查看详情');await wait(()=>has('样本意见'))
    click('button','#4');await wait(()=>has('会议 #4'))
    click('a','实盘 · 只读');await wait(()=>has('这个账户尚无会议记录。'))
    await wait(()=>summary()?.innerText.includes('不在收盘恢复时段'))
    check(!summary().innerText.includes('计划检查') && !summary().innerText.includes('${plannedLabel}'),'恢复窗口已结束仍显示下次计划')
    await wait(()=>has('本账户尚无已完成的批准记录。'))
    check(!has('平仓样本') && !has('模拟样本甲') && !text('button','重试审核'),'跨账户串数据或写操作')
    click('a','持仓成交');await wait(()=>has('6,789.00') && has('当前账户没有成交记录。'))
    click('a','模型用量');await wait(()=>has('尚无用量账本'))
    check(has('整套服务') && !text('a','实盘 · 只读'),'服务总账错标为个人账户')
    click('button','刷新用量');await wait(()=>has('未能读取用量账本'))
    click('button','刷新用量');await wait(()=>has('统计不完整') && has('1,234') && has('盘中决策'))
    check(has('未知') && has('缺失不按零计算'),'缺失用量被表示为零')
    click('button','按模型');await wait(()=>has('model-fixture'))
    await fetch('/fixture/result',{method:'POST',body:'pass'})
  }catch(e){await fetch('/fixture/result',{method:'POST',body:'FAIL '+e.stack})}
})()`
let resolveOutcome
const outcome=new Promise(r=>resolveOutcome=r)
const srv=http.createServer(async(req,res)=>{
  const url=new URL(req.url,'http://127.0.0.1'), a=url.searchParams.get('account')
  const send=(type,data,code=200)=>{res.writeHead(code,{'content-type':type});res.end(data)}
  if(url.pathname==='/fixture/result'){let msg='';for await(const v of req)msg+=v;send('text/plain','ok');resolveOutcome(msg);return}
  if(url.pathname==='/v2/') {send('text/html',index.replace('</body>','<script>'+probe+'</script></body>'));return}
  if(['/v2/v2-app.js','/v2/v2-app.css'].includes(url.pathname)){
    const n=path.basename(url.pathname);try{send(n.endsWith('.js')?'text/javascript':'text/css',await readFile(path.join(dist,n)))}catch{send('text/plain','not found',404)};return
  }
  if(!url.pathname.startsWith('/api/')) {send('text/plain','not found',404);return}
  requests.push([req.method,req.url])
  let data
  switch(url.pathname){
    case '/api/status':data={now:'样例时间',session:'休市'};break
    case '/api/autopilot':data={today:{committee:0},steps:[]};break
    case '/api/overview':data={accounts:{paper:acc('paper'),live:acc('live')}};break
    case '/api/trades':data=[];break
    case '/api/recovery/history':data={account:a,skipped:0,items:[],usage:'unused',
      totals:{planned:0,completed:0,approved:0,wait:0,rejected:0,pending:0}};break
    case '/api/recovery/status': assert(['paper','live'].includes(a)); data=recovery(a);break
    case '/api/llm/usage':{
      const b={calls:2,successes:1,failures:1,unknown_usage_calls:1,
        token_totals:{prompt_tokens:1234,completion_tokens:0,total_tokens:null},known_token_calls:{prompt_tokens:1,completion_tokens:1,total_tokens:0}}
      usageReads++
      data=usageReads===1?{metering_available:false,error:null}:usageReads===2?{metering_available:false,error:'fixture error'}:
        {...b,metering_available:true,error:null,truncated:true,malformed_lines:0,by_source:{decision:b},by_model:{'model-fixture':b}}
      break}
    case '/api/screen':data={latest:{account:a,screen_id:27,ts_epoch:screenTs,ts:'11-30 15:05',candidates:[second,base,{symbol:'FIX-C',name:'模拟样本丙'}].map((r,i)=>({...r,rank:i+1,score:7}))}};break
    case '/api/committee/outcomes':data={account:a,hours:30,items:a==='live'?[]:[
      {id:21,symbol:'FIX-A',name:'未成交样本',finished_at:1796975100,end_at:1797083100,window:'expired',has_session:false,buys:0,outcome:'unlinked'},
      {id:12,symbol:'FIX-B',name:'平仓样本',finished_at:1795400000,end_at:1795508000,window:'expired',has_session:true,buys:1,outcome:'closed',net_pnl:89,fees:11}]};break
    case '/api/committee':
      if(posted) reads++
      data=a==='paper'?[...(posted?[latest()]:[]),base,second]:[];break
    case '/api/committee/retry':{
      let body='';for await(const v of req)body+=v
      if(posted || body!==JSON.stringify({account:'paper',run_id:4}) || req.method!=='POST') {send('application/json','{}',400);return}
      posted=true;data={run_id:5,started:true,status:'running'};break}
    case '/api/committee/5':case '/api/committee/4':
      data={...(url.pathname.endsWith('5')?latest():base),opinions:[{role:'technical',summary:'样本意见'}]};break
    default: send('application/json','{}',404);return
  }
  send('application/json',JSON.stringify(data))
})
await new Promise(resolve=>srv.listen(0,'127.0.0.1',resolve))
const profile=await mkdtemp(path.join(tmpdir(),'stock-vue-qa-'))
const child=spawn(who,['--headless','--no-first-run','--disable-background-networking','--disable-sync','--disable-extensions','--disable-gpu','--user-data-dir='+profile,'http://127.0.0.1:'+srv.address().port+'/v2/'],{stdio:'ignore'})
let timeout
try{
  const result=await Promise.race([outcome,new Promise(r=>{timeout=setTimeout(()=>r('browser timeout'),30000)}),new Promise(r=>child.once('error',e=>r(e.message)))])
  assert.equal(result,'pass')
  assert.deepEqual(requests.filter(([m])=>m!=='GET'),[['POST','/api/committee/retry']])
  assert.equal(usageReads,3)
  for(const a of ['paper','live'])assert(requests.some(([m,p])=>m==='GET' && p==='/api/recovery/status?account='+a))
  console.log('PASS: latest-only failure counts / filtering / retained retry row; recovery window and server-provided time are account-scoped. No automatic POST.')
  console.log('PASS: global metering missing → read error → partial token data → model grouping. 3 read-only GETs.')
  console.log('PASS: dashboard → candidates → cancel/confirm one retry → same row + polled approval → history → live empty state → live account holdings. Writes: 1 fixture POST.')
}finally{
  clearTimeout(timeout);child.kill('SIGTERM');srv.closeAllConnections();srv.close()
  if(child.pid && child.exitCode===null && child.signalCode===null) await new Promise(r=>{child.once('exit',r);setTimeout(()=>{child.kill('SIGKILL');r()},2000).unref()})
  await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:150})
}
