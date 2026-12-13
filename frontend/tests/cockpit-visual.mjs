// Offline smoke & screenshots of the *shipped* Vue entry. No production session, data, or model.
// Run: node tests/cockpit-visual.mjs [static-dir] [artifacts-dir] [before|after]
// Chrome is a new headless subprocess with a temporary profile and a private debugging pipe.
// Requires Node 20+ and local Chrome/Chromium (CHROME_BIN may override the executable).
import assert from 'node:assert/strict'
import http from 'node:http'
import {spawn} from 'node:child_process'
import {readFile,writeFile,mkdir,mkdtemp,rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import path from 'node:path'
import {fileURLToPath} from 'node:url'
const [dir=fileURLToPath(new URL('../../web/v2/',import.meta.url)),output,mode='after']=process.argv.slice(2)
assert(['before','after'].includes(mode))
const dest=output || await mkdtemp(path.join(tmpdir(),'cockpit-visual-results-'))
await mkdir(dest,{recursive:true})
const bin=process.env.CHROME_BIN || (process.platform==='darwin'?'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome':'chromium')
const mime={'index.html':'text/html','v2-app.js':'text/javascript','v2-app.css':'text/css'}
const assets=new Map(await Promise.all(Object.keys(mime).map(async n=>[n,await readFile(path.join(dir,n))])))
const paper={account:'paper',equity:102345.67,cash:92345.67,market_value:10000,positions:[{name:'演示持仓',symbol:'FIX',shares:500,pnl:115.26,pnl_pct:1.17}],today_trades:0,total_pnl:2345.67,total_pnl_pct:2.35,day_pnl:-56.50,day_pnl_pct:-0.06}
const live={account:'live',equity:6543.21,cash:6543.21,market_value:0,positions:[],today_trades:0,total_pnl:0,total_pnl_pct:0,day_pnl:null,day_pnl_pct:null}
const quotes=[['样例指数甲',3421.19,1.13],['样例指数乙',8765.43,-1.82],['样例指数丙',2345.61,0],['样例指数丁',4321.54,null]].map(([name,price,pct],i)=>({symbol:'FIX'+i,name,price,pct}))
const steps=[['盘前简报','09:00'],['AI 巡检决策','交易时段每 10 分钟'],['盯盘 · 止损止盈','交易时段每 3 秒'],['收盘选股 + 委员会','15:05']].map(([name,when])=>({name,when,state:'wait',note:'等待交易时段'}))
const stocks=[
  ['星河样本','智能制造',9.1],['远航样本','通用设备',8.8],['云帆样本','通信设备',8.3],['晨光样本','半导体',8.0],['澄海样本','新能源',7.7],['云杉样本','软件服务',7.4]
].map(([name,industry,score],i)=>({name,industry,score,rank:i+1,symbol:i===0?'sh600694':'FIX-'+(i+1),reasons:['行业相对强度','成交量变化']}))
const reviewRows=['approved','error','error','rejected','rejected'].map((status,i)=>({...stocks[i],status,account:'paper',id:20-i,decision:i===3?'wait':null}))
const recovery={account:'paper',state:'waiting',monitor_running:true,day:'20261201',
  next_check_at:Date.parse('2026-12-01T16:31:00+08:00')/1000,probe_code:402,
  batch:{planned:10,completed:5,approved:1,wait:2,rejected:2,causes:['market']}}
const library=await readFile(new URL('../../web/echarts.min.js',import.meta.url))
const ticker={name:'星河样本',symbol:'sh600694',price:15.36,prev_close:14.7,open:14.82,high:15.45,low:14.63,pct:4.49,time:'20261211161445',
  bids:Array.from({length:5},(_,i)=>[15.36-i/100,127+i]),asks:Array.from({length:5},(_,i)=>[15.37+i/100,73+i])}
const bars=Array.from({length:120},(_,i)=>{
  const t=new Date(Date.UTC(2026,11,11-119+i)).toISOString().slice(0,10),o=12+i/40+Math.sin(i/7),c=o+Math.sin(i*2)/3
  return {t,o,c,h:Math.max(o,c)+.13,l:Math.min(o,c)-.1,v:140000+80000*Math.sin(i/3)}
}).filter(b=>new Date(b.t).getUTCDay()%6!==0)
const averages=n=>bars.map((_,i)=>i<n-1?null:bars.slice(i+1-n,i+1).reduce((t,b)=>t+b.c,0)/n)
const curve=fn=>bars.map((_,i)=>fn(i-bars.length+1))
const macd={dif:curve(i=>.042+.021*i),dea:curve(()=>.01),hist:curve(i=>.064+.042*i)}
const kdj={k:curve(i=>50-13*Math.cos(i*.4)),d:curve(()=>50),j:curve(i=>50-39*Math.cos(i*.4))}
let scenario='data';const requests=[], errors=[]
const srv=http.createServer((req,res)=>{
  const url=new URL(req.url,'http://127.0.0.1'), n=url.pathname==='/v2/'?'index.html':url.pathname.startsWith('/v2/')?url.pathname.substring(4):''
  if(assets.has(n)){res.writeHead(200,{'Content-Type':mime[n]+'; charset=utf-8','Cache-Control':'no-store'});res.end(assets.get(n));return}
  if(url.pathname==='/echarts.min.js'){res.writeHead(200,{'Content-Type':'text/javascript'});res.end(library);return}
  if(url.pathname==='/favicon.ico'){res.writeHead(204);res.end();return}
  requests.push([req.method,req.url]);const a=url.searchParams.get('account')
  let data
  if(req.method!=='GET'){res.writeHead(405);res.end();return}
  if(url.pathname==='/api/status')data={now:scenario==='recovery'?'2026-12-01 16:15:00':'2026-12-01 08:45:00',session:scenario==='recovery'?'收盘':'盘前',
    last_loop:Date.parse(scenario==='recovery'?'2026-12-01T16:15:00+08:00':'2026-12-01T08:45:00+08:00')/1000,started_at:1780000000,monitor:scenario==='offline'?'未运行':'运行中'}
  else if(url.pathname==='/api/autopilot'&&['live','paper'].includes(a))data={ai_accounts:['paper'],llm_enabled:true,market_open:false,trading_day:true,phase_note:scenario==='recovery'?'今天已收盘':'9:30 开盘后开始',
    today:scenario==='recovery'?{committee:6,approved:1,decisions:0}:{committee:0,approved:0,decisions:0},steps,
    paper_brief:scenario==='offline'?null:{account:'paper',
      balance_review:scenario==='recovery'?{account:'paper',prior:49,symbol:'sh600694',
        failed_at:Date.parse('2026-12-01T10:00:00+08:00')/1000,state:'filled',id:62,
        at:Date.parse('2026-12-01T10:12:00+08:00')/1000,run:51,follow:64,trade_id:12}:null,
      recheck:{account:'paper',prior:44,symbol:'sz000001',expired_at:Date.parse('2026-12-01T06:00:00+08:00')/1000,state:'expired'},
      items:[{id:57,at:1796000400,symbol:'sz000001',name:'远航样本',state:'rejected',side:'buy',denial:'entry',reason:'走势转强，等待回踩确认。'},
        {id:56,at:1796000340,side:'buy',symbol:'sz000001',state:'referred',run:48}],
      trade:{id:4,account:'paper',side:'sell',source:'plan',name:'演示持仓',symbol:'sh600694',price:12.325,shares:100,ts:1796000000,note:'跌破持仓计划的止损价'},
      channels:{decision:{state:'after_balance',balance_at:1796000000,at:1796000600},committee:{state:'balance',at:1796000450,balance_at:1796000450}}},
    recovery:scenario==='recovery'&&a==='paper'?recovery:null}
  else if(url.pathname==='/api/overview')data={accounts:{paper,live},indexes:['data','recovery'].includes(scenario)?quotes:[]}
  else if(url.pathname==='/api/equity')data=a==='paper'?[100000,99800,100200,100150,100600,100450,101200,101400,101290,101750,101680,101090,100150,100415,100714,100200,101000,100900,101200,101450,101300,101610,102020,102400,102345.67].map((equity,i)=>({ts:Date.parse('2026-11-30T15:00:00+08:00')/1000-(24-i)*1800,equity})):[]
  else if(url.pathname==='/api/trades')data=a==='live'?[]:[
    {id:7,account:'live',name:'跨账户样本',source:'ai',side:'sell',decision_id:91},
    ...[['plan','sell',null,-8.12],['ai','buy',37,null],['rule','sell',null,0],['ai','sell',36,8.82],
        ['manual','buy',null,null],['legacy','sell',null,null]].map(([source,side,decision_id,pnl],i)=>({
      account:'paper',id:6-i,ts_str:'12-0'+(8-i)+' 10:21:04',name:'星河样本',symbol:'sh600694',shares:100,
      source,side,price:12.325,amount:1232.50,fee:5.02,decision_id,pnl,note:i===0?'计划#12 测试触发，模拟退出':'仅用于隔离测试'}))]
  else if(url.pathname==='/api/watchlist')data=[{symbol:ticker.symbol,name:ticker.name,quote:ticker},{symbol:'sz000001',name:'远航样本'}]
  else if(url.pathname==='/api/backtest/compare'){
    const requested=Number(url.searchParams.get('days')),days=Math.min(requested,bars.length)
    const buy={date:bars.at(-6).t,side:'buy',shares:500,price:14.36,why:'均线上穿'}
    const sell={date:bars.at(-2).t,side:'sell',price:14.77,shares:500,pnl:190.02,why:'均线下穿',signal_date:bars.at(-4).t,blocked_opens:1}
    data={symbol:ticker.symbol,state:'ready',days,requested,warmup:60,start:bars.at(-days).t,end:bars.at(-1).t,buy_hold_pct:4.27,
      rows:['ma_cross','macd','kdj','resonance'].map((strategy,i)=>({
        strategy,return_pct:[1.9,-2,0,3.8][i],excess_pct:[-2.37,-6.27,-4.27,-.47][i],max_drawdown_pct:[-5,-4,0,-3][i],
        fees:[14.98,5,0,5][i],trades:i===0?1:0,win_rate_pct:i===0?100:null,blocked_sells:i<2?1:0,
        holding_at_end:i===1||i===3,trade_log:i===0?[buy,sell]:i===2?[]:[{...buy,why:'样本入场'}],
        pending_exit:i===1?{signal_date:bars.at(-2).t,why:'MACD 死叉',blocked_opens:1,side:'sell'}:null
      }))}
  }
  else if(url.pathname==='/api/stock/sh600694')data={symbol:ticker.symbol,quote:ticker,kline:bars,ma5:averages(5),ma10:averages(10),ma20:averages(20),macd,kdj}
  else if(url.pathname==='/api/stock/sz000001')data={symbol:'sz000001',quote:null,kline:[]}
  else if(url.pathname==='/api/screen')data={latest:{account:a,ts:'12-01 15:08',candidates:stocks}}
  else if(url.pathname==='/api/recovery/history'){
    const totals={planned:30,completed:5,approved:1,wait:2,rejected:2,pending:25}
    const items=[11,10,9,8,7].map(d=>{
      const sent=[11,10,8].includes(d),done=d===11,pending=done?5:sent?10:0
      return {day:'202612'+String(d).padStart(2,'0'),screen_id:16+d,planned:sent?10:0,completed:done?5:0,approved:done?1:0,wait:done?2:0,rejected:done?2:0,pending,
        started_at:sent?1796972830-(11-d)*86400:undefined,
        pending_kinds:Object.fromEntries(Array.from({length:done?4:sent?7:0},(_,i)=>['sz00000'+(i+(done?1:3)),'deferred'])),
        approval_refs:done?[{symbol:'sh600001',run_id:21}]:[],
        system_402:sent?['probe']:[],causes:[],stopped:sent,no_position:!sent,pending_symbols:Array.from({length:pending},(_,i)=>'sz00000'+i)}
    })
    data={account:a,totals,items,usage:'read',skipped:0}
  }
  else if(url.pathname==='/api/committee/outcomes')data={account:a,hours:30,
    referrals:{account:a,scanned:557,partial:false,receipts:a==='live'?0:18,unmatched:0,items:a==='live'?[]:
      ['approved','wait','wait','error','legacy_error','legacy_error','noted',...Array(8).fill('pass')]
      .map((state,i)=>({id:100+i,count:i<3?2:1,state}))},items:a==='live'?[]:[
      {id:21,symbol:'sh600001',name:'未成交样本',finished_at:1796975100,end_at:1797083100,window:'expired',has_session:false,buys:0,outcome:'unlinked'},
      {id:17,symbol:'FIX-C',name:'观望样本',finished_at:1795400000,end_at:1795508000,window:'expired',has_session:true,buys:0,outcome:'unlinked',
        trace:{decisions:23,holds:0,unscoped_holds:1,last_hold:384,requests:0,denied:0,reviewing:0,incomplete:0}},
      {id:12,symbol:'FIX-B',name:'平仓样本',finished_at:1795400000,end_at:1795508000,window:'expired',has_session:true,buys:1,outcome:'closed',net_pnl:89,fees:11,
        trace:{decisions:5,holds:0,unscoped_holds:0,last_hold:null,requests:5,denied:4,reviewing:0,incomplete:0,
          denial_sources:{review:1,entry:1,risk:1,unknown:1}}}]}
  else if(url.pathname==='/api/committee'){
    data=[...reviewRows,...[8,10,11].flatMap(d=>Array.from({length:d===11?1:3},(_,i)=>({
      account:'paper',intent:'open',mode:'builtin',trigger:'每日收盘自动',status:'error',id:d*10+i,
      ts:1796972830-(11-d)*86400+10,symbol:'sz00000'+i})))]
  }
  else if(url.pathname==='/api/recovery/status')data={account:a,state:'outside_window',day:'20261201',label:'当日自动恢复窗口已结束',next_check_at:null,interval_sec:600,pending_symbols:[],monitor_running:true}
  else {res.writeHead(404);res.end();return}
  res.writeHead(200,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(data))
})
await new Promise(ok=>srv.listen(0,'127.0.0.1',ok))
const profile=await mkdtemp(path.join(tmpdir(),'cockpit-qa-chrome-'))
const child=spawn(bin,['--headless','--disable-gpu','--disable-background-networking','--disable-sync','--disable-extensions','--no-first-run','--remote-debugging-pipe','--user-data-dir='+profile,'about:blank'],{stdio:['ignore','ignore','ignore','pipe','pipe']})
let seq=0, carry=Buffer.alloc(0),session,ended=false
const pending=new Map()
function send(method,params={},sessionId){
  return new Promise((ok,no)=>{
    const id=++seq
    if(ended){no(Error('Chrome stopped'));return}
    const timer=setTimeout(()=>{pending.delete(id);no(Error('Chrome timeout: '+method))},10000)
    pending.set(id,{ok,no,timer});child.stdio[3].write(JSON.stringify({id,method,params,sessionId})+'\0')
  })
}
child.stdio[4].on('data',chunk=>{
  carry=Buffer.concat([carry,chunk]);let i
  while((i=carry.indexOf(0))>=0){
    const data=JSON.parse(carry.subarray(0,i).toString());carry=carry.subarray(i+1)
    const job=pending.get(data.id)
    if(job){clearTimeout(job.timer);pending.delete(data.id);data.error?job.no(Error(data.error.message)):job.ok(data.result)}
    else if(data.method==='Runtime.exceptionThrown')errors.push(data.params.exceptionDetails.text+': '+(data.params.exceptionDetails.exception?.description||''))
  }
})
function stopPending(reason){ended=true;for(const j of pending.values()){clearTimeout(j.timer);j.no(Error(reason))}pending.clear()}
child.once('error',e=>stopPending('Chrome failed: '+e.message));child.once('exit',()=>stopPending('Chrome exited'))
const call=(m,p)=>send(m,p,session)
async function js(expression){const r=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});assert(!r.exceptionDetails,r.exceptionDetails?.exception?.description||r.exceptionDetails?.text);return r.result.value}
async function until(expr){for(let i=0;i<80;i++){if(await js(expr))return;await new Promise(ok=>setTimeout(ok,50))}throw Error('render timeout: '+expr)}
async function layout(w,h){await call('Emulation.setDeviceMetricsOverride',{width:w,height:h,deviceScaleFactor:1,mobile:false})}
async function snap(label){const png=Buffer.from((await call('Page.captureScreenshot',{format:'png'})).data,'base64');const name=mode+'-'+label+'.png';await writeFile(path.join(dest,name),png);console.log(name,png.readUInt32BE(16)+'x'+png.readUInt32BE(20))}
async function bounds(){const b=await js('({view:innerWidth,page:document.documentElement.scrollWidth})');assert(b.page<=b.view+1,JSON.stringify(b))}
try{
  const target=await send('Target.createTarget',{url:'about:blank'})
  session=(await send('Target.attachToTarget',{targetId:target.targetId,flatten:true})).sessionId
  await call('Page.enable');await call('Runtime.enable')
  await call('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'reduce'}]})
  await layout(1440,900)
  await call('Page.navigate',{url:'http://127.0.0.1:'+srv.address().port+'/v2/#paper/home'})
  await until("document.body?.innerText.includes('102,345.67')")
  await js('document.fonts.ready.then(()=>true)');await bounds();await snap('desktop-paper')
  if(mode==='after'){
    const brief=await js("document.querySelector('.paper-brief').innerText")
    for(const word of ['决策速览','到期复核','原批准 #44','今日暂无复核回执','超过入场价上限','走势转强','持仓计划','100 股 × 12.325','402 后有成功调用','余额或额度不足'])assert(brief.includes(word),word)
    assert.equal(await js("document.querySelector('.review-strip h3 a').getAttribute('href')"),'#paper/market/sz000001')
    await js("document.querySelector('.review-strip').scrollIntoView({block:'center'})")
    await snap('review-desktop');await js("scrollTo(0,0)")
    const prior= requests.length
    await js("document.querySelector('.paper-brief summary').click()")
    await until("document.querySelector('.paper-brief').innerText.includes('已送审 #48')")
    await js("document.querySelector('.paper-brief summary').click()")
    assert.equal(requests.length,prior)
    const result=await js(`(()=>{
      const t=s=>document.querySelector(s)?.textContent.trim(), up=document.querySelector('.ck-quote .ck-up'),down=document.querySelector('.ck-quote .ck-down')
      const color=el=>(getComputedStyle(el).color.match(/\\d+/g)||[]).map(Number)
      return {badge:t('.ck-flag'),eq:t('.ck-equity'),pnl:t('.ck-pnl'),up:color(up),down:color(down),
        zero:document.querySelector('.indices').innerText.includes('0.00%'),unknown:document.querySelector('.indices').innerText.includes('—'),
        animated:document.querySelector('.ck-flight').getAnimations({subtree:true}).length}
    })()`)
    assert.equal(result.badge,'9:30 开盘后开始');await until("document.body.innerText.includes('-1.57%')")
    assert(await js("document.body.innerText.includes('+2.35%')"))
    assert.equal(result.eq,'102,345.67')
    assert.match(result.pnl,/\+2,345.67/);assert.match(result.pnl,/-56.50/);assert(result.up[0]>result.up[1]&&result.down[1]>result.down[0],'A-share colours');assert(result.zero && result.unknown,'quote null ≠ 0');assert.equal(result.animated,0,'reduced motion')
  }
  await layout(390,844);await bounds();await snap('mobile-paper')
  if(mode==='after'){
    await js("document.querySelector('.review-strip').scrollIntoView({block:'center'})")
    await snap('review-mobile');await js("scrollTo(0,0)")
    await layout(802,820);await bounds();assert(await js("document.querySelector('.activity').getBoundingClientRect().top>=document.querySelector('.equity-panel').getBoundingClientRect().bottom"));await snap('tablet-paper')
    await js("document.querySelector('.equity-panel .switches button').click()")
    await until("document.querySelector('.equity-panel .switches button')?.getAttribute('aria-pressed')==='true' && document.querySelector('.equity-panel svg')")
    assert(requests.some(([,u])=>u==='/api/equity?account=paper&days=7'))
    await js("document.querySelector('.equity-panel .row:nth-of-type(3) button:last-child').click()")
    await until("document.querySelector('.equity-panel .row:nth-of-type(3) button:last-child')?.getAttribute('aria-pressed')==='true'")
    await layout(390,844);scenario='empty'
    await js("document.querySelector('a[href=\"#live/home\"]').click()")
    await until("document.querySelector('.ck-equity')?.textContent==='6,543.21'");await bounds()
    const text=await js('document.body.innerText')
    assert.match(text,/暂无可用指数行情/);assert.match(text,/只读/);assert(!text.includes('102,345.67'));assert.match(await js("document.querySelector('.ck-pnl').innerText"),/0\.00/);assert.match(await js("document.querySelector('.ck-pnl').innerText"),/—/);assert.equal(await js("document.querySelectorAll('.ck-quote').length"),0)
    assert(!await js("document.querySelector('.paper-brief')!==null"))
    await snap('mobile-live');scenario='offline'
    await js("document.querySelector('a[href=\"#paper/home\"]').click()");await until("document.querySelector('.ck-flag')?.textContent==='监控未启动'")
    assert(!await js("document.querySelector('.ck-flag').textContent.includes('自动驾驶 · 开')"))
    assert(await js("document.body.innerText.includes('决策速览暂不可用')"))
    scenario='recovery';await call('Emulation.setEmulatedMedia',{features:[{name:'prefers-reduced-motion',value:'no-preference'}]});await call('Page.reload')
    await until("document.querySelector('.indices')")
    assert.equal(await js("document.querySelectorAll('.ck-quote').length"),4)
    await until("document.querySelector('.batch')?.innerText.includes('16:31')")
    const batch=await js("document.querySelector('.batch').innerText")
    for(const piece of ['已完成 5 / 10','通过 1','等待 2','未通过 2','未完成 5','402','日 K']) assert(batch.includes(piece))
    await bounds();await snap('recovery-mobile')
    const receipt=await js("document.querySelector('.balance-review').innerText")
    for(const word of ['额度复审','原审核 #49','巡检 #62','复审 #51','后续模拟买入已成交','新决策 #64','模拟成交 #12'])assert(receipt.includes(word),word)
    assert.equal(await js("document.querySelector('.balance-review>a').getAttribute('href')"),'#paper/holdings')
    await js("document.querySelector('.balance-review').scrollIntoView({block:'center'})")
    await bounds();await snap('balance-review-mobile')
    await layout(1440,900);await js('scrollTo(0,0)');await bounds();await snap('recovery-desktop')
    await js("document.querySelector('.balance-review').scrollIntoView({block:'center'})")
    await snap('balance-review-desktop')
  }
  if(mode==='after'){
    await layout(1440,900);await js("document.querySelector('a[href=\"#paper/screen\"]').click()")
    await until("document.body.innerText.includes('星河样本') && document.body.innerText.includes('当日自动恢复窗口已结束')");await bounds()
    await snap('candidates-desktop')
    await layout(390,844);await bounds();await snap('candidates-mobile')
    await js("document.querySelector('.rv-filter').click()");await until("document.querySelector('.rv-filter')?.getAttribute('aria-pressed')==='true'")
    const shown=await js("Array.from(document.querySelectorAll('.live-table .rank'),n=>n.innerText)")
    assert.deepEqual(shown,['2','3']);assert(!await js("document.querySelector('.rv-status').innerText.includes('计划检查')"))
    await bounds();await snap('candidates-failures-mobile')
    await js("document.querySelector('a[href=\"#paper/reviews\"]').click()")
    await until("document.querySelector('.follow')?.innerText.includes('+89.00 元')")
    const trace=await js("document.querySelector('.follow .trace')?.innerText")
    assert.match(trace,/全系统 23 条决策.*观望 1 次.*#384.*1 次未指定账户.*未见本账户对该股发起买入/)
    assert.match(await js("document.querySelector('.follow').innerText"),/被拒 4 条（审核门槛 1、超过入场价上限 1、风控或定仓 1、来源未记录或不明 1）/)
    const funnel=await js("document.querySelector('.referrals').innerText")
    assert.match(funnel,/18 次转审 → 15 场会议[\s\S]*未通过 9[\s\S]*出错 3/)
    await js("document.querySelector('.referrals summary').click()")
    assert.match(await js("document.querySelector('.referrals').innerText"),/旧记录终审出错 2 场[\s\S]*#104、#105/)
    await js("document.querySelector('.referrals').scrollIntoView()")
    await bounds();await snap('referrals-mobile')
    await js("document.querySelector('.referrals summary').click();window.scrollTo(0,0)")
    await bounds();await snap('outcomes-mobile')
    await until("document.querySelector('.batches')?.innerText.includes('20.0%')")
    assert.match(await js("document.querySelector('.batches').innerText"),/25 项未完成/)
    assert.match(await js("document.querySelector('.batches').innerText"),/3 个收盘时段出现 402/)
    await js("document.querySelector('.batches .toggle').click()")
    await until("document.querySelector('.batches')?.innerText.includes('仓位上限为零')")
    await until("document.querySelector('.batches .linked')?.innerText.includes('1 项未覆盖常规交易时段')")
    const receipt=await js("document.querySelector('.batches .receipt').innerText")
    assert.match(receipt,/#21 未成交样本[\s\S]*12-11 周五 15:45 通过[\s\S]*12-12 周六 21:45 到期[\s\S]*未覆盖常规交易时段[\s\S]*未见关联买入/)
    assert.equal(requests.filter(([,u])=>u.startsWith('/api/committee/outcomes?')).length,1)
    await js("document.querySelector('.batches summary').click()")
    await until("document.querySelector('.batches').innerText.includes('sz000004')")
    const split=await js("document.querySelector('.batches .split').innerText")
    assert.match(split,/前组出错未启动 18 项/)
    assert.match(split,/会议失败 7 项/)
    assert.match(await js("document.querySelector('.batches details[open]').innerText"),/sz000000 #110/)
    await bounds();await snap('batch-mobile')
    await layout(1440,900);await bounds();await snap('batch-desktop')
    await js("document.querySelector('.batches .toggle').click()")
    await snap('outcomes-desktop')
    assert(!requests.some(([,p])=>p.startsWith('/api/stock/')||p==='/api/watchlist'))
    await js("document.querySelector('a[href=\"#paper/screen\"]').click()")
    await until("document.querySelector('.quote-link')")
    await js("document.querySelector('.quote-link').click()")
    await until("document.querySelector('.plot canvas') && document.querySelectorAll('.level').length===11")
    assert.match(await js("document.querySelector('.chart-card').innerText"),/2026-12-11 16:14:45/)
    await bounds();await snap('market-desktop')
    assert.equal(await js("document.querySelector('.evidence time').textContent"),bars.at(-1).t)
    assert.equal(await js("document.querySelectorAll('.indicators article').length"),3)
    assert.match(await js("document.querySelector('.evidence').innerText"),/指标方向不一致/)
    await js("document.querySelector('.evidence').scrollIntoView({block:'center'})")
    await snap('readout-desktop')
    const point=await js("(()=>{const r=document.querySelector('.plot canvas').getBoundingClientRect();return {x:r.left+r.width*.62,y:r.top+r.height*.3}})()")
    for(const type of ['mouseMoved','mousePressed','mouseReleased'])
      await call('Input.dispatchMouseEvent',{type,...point,button:'left',clickCount:1})
    await until("document.querySelector('.comparison').innerText.includes('历史回看')")
    assert.notEqual(await js("document.querySelector('.evidence time').textContent"),bars.at(-1).t)
    await js("document.querySelector('.replay button:last-child').click()")
    await until("document.querySelector('.comparison').innerText.includes('最新一根')")
    await js("document.querySelector('.indicators article:nth-child(2) .event').click()")
    await until("document.querySelector('.indicators article:nth-child(2)').innerText.includes('本根金叉')")
    assert.equal(await js("document.querySelector('.evidence time').textContent"),bars.at(-2).t)
    assert.equal(await js("document.querySelector('.periods:last-of-type button[aria-pressed=true]').textContent"),'MACD')
    await js("document.querySelector('.replay button').click()")
    await until("document.querySelector('.comparison').innerText.includes('历史回看')")
    assert.equal(await js("document.querySelector('.evidence time').textContent"),bars.at(-3).t)
    await js("document.querySelector('.replay button:last-child').click()")
    await until("document.querySelector('.comparison').innerText.includes('最新一根')")
    assert(requests.some(([,u])=>u.endsWith('period=day&count=150')))
    for(const i of [2,3,1]){
      await js("document.querySelector('.periods:last-of-type button:nth-child("+i+")').click()")
      await until("document.querySelector('.plot canvas') && document.querySelector('.periods:last-of-type button:nth-child("+i+")').ariaPressed==='true'")
    }
    assert.equal(requests.filter(([,p])=>p.startsWith('/api/stock/')).length,1)
    const comparisons=()=>requests.filter(([,url])=>url.startsWith('/api/backtest/compare'))
    assert.equal(comparisons().length,0)
    await js("document.querySelector('.compare .toggle').click()")
    await until("document.querySelectorAll('.compare .result').length===4")
    await js("document.querySelector('.compare').scrollIntoView({block:'center'})")
    assert.match(await js("document.querySelector('.compare').innerText"),/受阻 1 次后成交/)
    assert.match(await js("document.querySelector('.compare .explanation').innerText"),/只平仓 1 次/)
    await bounds();await snap('compare-desktop')
    await js("document.querySelectorAll('.compare .result')[1].click()")
    await until("document.querySelector('.compare .pending')?.innerText.includes('期末待卖')")
    await layout(390,844);await js("document.querySelector('.compare').scrollIntoView({block:'center'})")
    assert.match(await js("document.querySelector('.compare .explanation').innerText"),/持仓浮动/)
    await bounds();await snap('compare-mobile')
    await js("document.querySelectorAll('.compare .result')[2].click()")
    await until("document.querySelector('.compare').innerText.includes('区间内没有成交')")
    assert.deepEqual(comparisons(),[['GET','/api/backtest/compare?symbol=sh600694&days=120']])
    await js("document.querySelector('.windows button').click()")
    await until("document.querySelector('.compare .interval')?.innerText.includes('60 根')")
    await js("document.querySelector('.compare .result').click()")
    await until("document.querySelector('.compare .locate')")
    await js("document.querySelector('.compare .locate').click()")
    await until("document.querySelector('.comparison').innerText.includes('历史回看')")
    assert.equal(await js("document.querySelector('.evidence time').textContent"),bars.at(-2).t)
    assert.equal(comparisons().length,2)
    await js("document.querySelector('.replay button:last-child').click();scrollTo(0,0)")
    await layout(390,844);await bounds();await snap('market-mobile')
    await js("document.querySelector('.evidence').scrollIntoView({block:'center'});document.querySelector('.replay button').click()")
    await until("document.querySelector('.comparison').innerText.includes('历史回看')")
    await snap('readout-mobile')
    assert.equal(requests.filter(([,p])=>p.startsWith('/api/stock/')).length,1)
    await js("document.querySelector('.periods button:nth-child(2)').click()")
    await until("document.querySelector('.plot canvas') && document.querySelector('.periods button:nth-child(2)').ariaPressed==='true'")
    assert.equal(requests.filter(([,p])=>p.includes('period=week')).length,1)
    assert(await js("document.querySelector('.comparison').innerText.includes('最新一根')"))
    assert.match(await js("document.querySelector('.evidence h3').innerText"),/周线/)
    assert.equal(await js("document.querySelectorAll('.compare').length"),0)
    await js("document.querySelector('.ticker-list a:last-child').click()")
    await until("document.querySelector('.chart-card')?.innerText.includes('暂时没有可用')")
    assert.equal(await js("document.querySelectorAll('.plot canvas,.level,.evidence').length"),0)
    await bounds()
  }
  if(mode==='after'){
    await layout(1440,900)
    await js("location.hash='#paper/holdings'")
    await until("document.querySelectorAll('.paper-fill').length===6")
    await js("window.scrollTo(0,0)")
    const fills=await js("document.querySelector('.paper-fills').innerText")
    for(const text of ['AI 买入','AI 卖出','决策 #37','持仓计划','交易规则','手动记录','来源待核实','12.325','-8.12'])
      assert(fills.includes(text),text)
    assert(!fills.includes('跨账户样本'))
    await bounds();await snap('fills-desktop')
    await layout(390,844)
    await js("document.querySelector('.paper-fills').scrollIntoView()")
    await bounds();await snap('fills-mobile')
    const beforeFilter=requests.length
    await js("[...document.querySelectorAll('.choices button')].find(b=>b.textContent.includes('持仓计划')).click()")
    await until("document.querySelectorAll('.paper-fill').length===1")
    await js("document.querySelector('.paper-fill summary').click()")
    await until("document.body.innerText.includes('计划#12 测试触发')")
    assert(!await js("document.querySelector('.paper-fill').innerText.includes('决策 #')"))
    assert.equal(requests.length,beforeFilter)
    await js("location.hash='#live/holdings'")
    await until("document.body.innerText.includes('当前账户没有成交记录')")
    assert(!await js("document.querySelector('.paper-fills')!==null"))
    assert.equal(requests.filter(([,u])=>u==='/api/trades?account=paper').length,1)
  }
  assert.deepEqual(errors,[]);assert(requests.every(([method,u])=>method==='GET' && ['/api/status','/api/autopilot','/api/overview','/api/trades','/api/equity','/api/committee','/api/committee/outcomes','/api/screen','/api/recovery/history','/api/recovery/status','/api/watchlist','/api/backtest/compare','/api/stock/sh600694','/api/stock/sz000001'].includes(u.split('?')[0])))
  // Resizing and reading quote chips must not add API traffic.
  const reads=mode==='before'?1:4
  for(const endpoint of ['/api/status','/api/autopilot','/api/overview'])assert.equal(requests.filter(([,u])=>u.split('?')[0]===endpoint).length,reads+(endpoint==='/api/overview'&&mode==='after'?2:0),endpoint)
  const summary={mode, fixtureOnly:true, viewports:['1440x900','390x844',...(mode==='after'?['802x820']:[])],requests,errors,writes:0}
  await writeFile(path.join(dest,mode+'-visual-checks.json'),JSON.stringify(summary,null,2)+'\n')
  console.log('PASS '+mode+': '+summary.viewports.join(', ')+'; local fixture GETs='+requests.length+', writes=0, browser errors=0.')
}finally{
  try{await send('Browser.close')}catch{}
  if(child.pid&&!ended)child.kill('SIGTERM')
  srv.closeAllConnections();srv.close()
  await rm(profile,{recursive:true,force:true,maxRetries:5,retryDelay:150})
}
