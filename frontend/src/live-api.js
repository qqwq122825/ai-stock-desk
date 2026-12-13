/** Adapter for the existing authenticated Python app. */
import {windows,readComparison} from './daily-compare.js'
import {isSymbol,stockData,periods} from './market.js'
import {readUsageSummary} from './usage.js'
export const denialLabels = Object.freeze({
  authorization:'账户未授权', confidence:'置信度不足', review:'审核门槛', entry:'超过入场价上限',
  risk:'风控或定仓', execution:'订单执行', multiple:'多种原因', unknown:'来源未记录或不明'
})
function validDenials(t,count){
  const sources=t.denial_sources
  if(sources===undefined) return true // 兼容旧版，不反推分类
  if(!sources || typeof sources!=='object' || Array.isArray(sources)) return false
  return Object.entries(sources).every(([k,n])=>Object.hasOwn(denialLabels,k)&&count(n)&&n>0) &&
    Object.values(sources).reduce((sum,n)=>sum+n,0)===t.denied
}
const active = new Set(['running', 'external'])
export const isActive = r => active.has(r?.status)
const validId = id => Number.isSafeInteger(id) && id > 0
const accountOf = x => x?.account || 'paper' // legacy committee records used NULL
const checkAccount = a => {if (!['paper','live'].includes(a)) throw new Error('无效的账户')}
const list = x => { if (!Array.isArray(x)) throw new Error('服务器返回了不完整的列表'); return x }

// 只联接同一账户、同日原批次内、会议号和股票代码均匹配的批准；不补查也不猜测。
export function linkBatchApprovals(history,outcomes) {
  const links=new Map()
  if(!history || !outcomes || history.account!==outcomes.account) return links
  const day=t=>new Date(t*1000+28800000).toISOString().slice(0,10).replaceAll('-','')
  const ids=new Set(), duplicates=new Set()
  for(const r of history.items) {
    if(!Array.isArray(r.approval_refs)) continue
    for(const ref of r.approval_refs) {
      if(!validId(ref?.run_id)) continue
      if(ids.has(ref.run_id)) duplicates.add(ref.run_id)
      ids.add(ref.run_id)
    }
  }
  for(const r of history.items) {
    const refs=r.approval_refs
    if(!Array.isArray(refs) || refs.length>r.approved || !Number.isFinite(r.started_at) ||
       r.started_at<=0 || r.started_at>=8640000000000-28800 || day(r.started_at)!==r.day ||
       new Set(refs.map(x=>x?.symbol)).size!==refs.length) continue
    const matches=[]
    for(const ref of refs) {
      if(!validId(ref?.run_id) || duplicates.has(ref.run_id) || typeof ref.symbol!=='string' ||
         !/^(sh|sz|bj)\d{6}$/.test(ref.symbol) || r.pending_symbols.includes(ref.symbol)) continue
      const a=outcomes.items.find(x=>x.id===ref.run_id && x.symbol===ref.symbol)
      if(a && a.finished_at>=r.started_at && day(a.finished_at)===r.day) matches.push(a)
    }
    if(matches.length) links.set(r.screen_id,matches)
  }
  return links
}

// 把旧批次与页面已有的自动收盘会议交叉核对。不解析模型错误文本，不从缺记录反推未启动。
export function pendingDetails(row,reviews,account) {
  const start=row.started_at
  const midnight=Date.parse(row.day.slice(0,4)+'-'+row.day.slice(4,6)+'-'+row.day.slice(6)+'T00:00:00+08:00')/1000
  const end=midnight+17*3600
  const timed=Number.isFinite(start)&&start>=midnight+15*3600+300&&start<end
  const meetings=timed ? reviews.filter(r=>validId(r?.id) && accountOf(r)===account &&
    r.intent==='open' && r.mode==='builtin' && r.trigger==='每日收盘自动' &&
    Number.isFinite(r.ts) && r.ts>=start && r.ts<end) : []
  return row.pending_symbols.map(symbol=>{
    const events=meetings.filter(r=>r.symbol===symbol)
    const last=events.reduce((a,b)=>(!a || b.id>a.id) ? b : a,null)
    const reason=row.pending_kinds?.[symbol]
    const result={symbol,kind:'unknown'}
    if(last && last.status!=='error') return result
    if(reason==='deferred') {
      if(!last) result.kind='deferred'
      return result
    }
    if(last) result.run_id=last.id
    if(reason==='market' || reason==='balance') result.kind=reason
    else if(last) result.kind='failed'
    else if(reason==='other') result.kind='other'
    return result
  })
}

const referralStates=['approved','wait','pass','noted','error','legacy_error','active','unknown']
export function referralSummary(data,account){
  const n=v=>Number.isSafeInteger(v)&&v>=0
  if(!data || data.account!==account || !n(data.scanned) || data.scanned>600 ||
    typeof data.partial!=='boolean' || !n(data.receipts) || !n(data.unmatched) ||
    (!data.scanned && data.receipts) || !Array.isArray(data.items) || data.items.length>600) return null
  const ids=new Set(), counts=Object.fromEntries(referralStates.map(k=>[k,0]))
  let total=data.unmatched
  for(const r of data.items){
    if(!validId(r?.id)||ids.has(r.id)||!validId(r.count)||!referralStates.includes(r.state)) return null
    ids.add(r.id)
    counts[r.state]++
    total+=r.count
  }
  if(total!==data.receipts) return null
  return {...data,counts,denied:counts.pass+counts.noted,failed:counts.error+counts.legacy_error}
}
export function reviewState(r) {
  if (!r) return ''
  if (r.status === 'error' || isActive(r)) return r.status
  if (r.final_error===true || r.final?.error===true) return 'error'
  return r.watch?.status === 'active' || r.decision === 'wait' ? 'wait' : r.status
}
export const canRetry = (account, r) => account === 'paper' && accountOf(r) === 'paper' &&
  r?.status === 'error' && r.watch?.status !== 'active' && r.decision !== 'wait' && validId(r.id)
export function explainFailure(raw) {
  const s=String(raw || '')
  if (/402|余额|insufficient|billing|payment/i.test(s)) return '模型服务提示额度或余额不足，请检查账户后再试。'
  if (/401|403|认证|鉴权|unauthori|invalid.*key/i.test(s)) return '模型认证未通过，请在设置中检查密钥。'
  if (/429|rate.limit|限流/i.test(s)) return '模型请求过于频繁，请稍后再试。'
  if (/timeout|超时|connection|网络/i.test(s)) return '连接或请求超时，请检查网络和代理。'
  return '未形成有效结论，请检查模型连接和服务器运行记录。'
}
function checkResponse(obj, account, id, symbol) {
  if (!obj || obj.id !== id || accountOf(obj) !== account || (symbol && obj.symbol !== symbol)) {
    throw new Error('服务器返回了不匹配的会议，未展示。')
  }
  return obj
}
export function createLiveApi(fetchFn=(...a)=>fetch(...a), token=()=>{try{return localStorage.getItem('tk')}catch{return ''}}) {
  async function request(path, signal, body) {
    const control=new AbortController()
    const stop=()=>control.abort()
    if (signal?.aborted) control.abort()
    else signal?.addEventListener('abort',stop,{once:true})
    const timer=setTimeout(stop,20000)
    try {
      const headers={Accept:'application/json'}
      const t=token(); if(t) headers['X-Token']=t
      if(body) headers['Content-Type']='application/json'
      const res=await fetchFn(path,{method:body?'POST':'GET',credentials:'same-origin',cache:'no-store',headers,signal:control.signal,...(body?{body:JSON.stringify(body)}:{})})
      const data=await res.json().catch(()=>null)
      if(!res.ok){
        if(res.status===401) throw new Error(data?.login?'登录已过期，请重新登录。':'接口认证失败，请确认 API 访问配置。')
        if(res.status===403) throw new Error('没有访问权限。')
        if(res.status===429) throw new Error('请求过于频繁，请稍后再试。')
        throw new Error('服务器未完成请求（HTTP '+res.status+'）。')
      }
      if(data==null) throw new Error('服务器没有返回有效数据。')
      return data
    }catch(e){
      if(control.signal.aborted) throw new Error(signal?.aborted?'已取消读取':'服务器响应超时。')
      if(e instanceof TypeError) throw new Error('网络未接通，请稍后刷新。')
      throw e
    }finally{clearTimeout(timer);signal?.removeEventListener('abort',stop)}
  }
  const q=(account)=>{checkAccount(account); return '?account='+account}
  const reviews=async(a,s)=>list(await request('/api/committee'+q(a),s))
    .filter(x=>x && accountOf(x)===a && validId(x.id) && x.symbol)
    .sort((l,r)=>r.id-l.id)
  const recovery=async(a,s)=>{
    // A missing optional status must not hide candidates, and must never imply a scheduled retry.
    const fallback={state:'unavailable',label:'未能取得服务器恢复计划，无法确认是否已安排自动重试。',next_check_at:null,interval_sec:600,pending_symbols:[]}
    try {
      const x=await request('/api/recovery/status'+q(a),s)
      return x && x.account===a && typeof x.label==='string' && typeof x.state==='string' ? x : fallback
    } catch(e) {if(s?.aborted) throw e; return fallback}
  }
  const overview=async(a,s)=>{
    checkAccount(a)
    const result=await request('/api/overview',s)
    const x=result.accounts?.[a]
    if(!x || x.account!==a) throw new Error('账户快照不匹配，未展示。')
    const indexes=Array.isArray(result.indexes) ? result.indexes.filter(i=>i && typeof i.name==='string' && i.name.trim()) : []
    return {snapshot:{...x,positions:list(x.positions)}, indexes}
  }
  return {
    reviews,
    async closeHistory(a,s){
      const x=await request('/api/recovery/history'+q(a),s)
      const fields=['planned','completed','approved','wait','rejected','pending']
      const count=n=>Number.isSafeInteger(n)&&n>=0
      const counts=v=>v && fields.every(k=>count(v[k])) && v.completed+v.pending===v.planned &&
        v.completed===v.approved+v.wait+v.rejected
      if(x?.account!==a || !counts(x.totals) || !count(x.skipped) || !['unused','read','partial','unavailable'].includes(x.usage) ||
         !Array.isArray(x.items) || x.items.length>5 || x.items.some(r=>
          !counts(r) || !validId(r.screen_id) || !/^\d{8}$/.test(r.day) || typeof r.day!=='string' ||
          !Array.isArray(r.causes) || r.causes.some(v=>!['balance','market','other'].includes(v)) ||
          !Array.isArray(r.system_402) || r.system_402.some(v=>!['probe','committee'].includes(v)) ||
          typeof r.stopped!=='boolean' || [r.no_position,r.probe_402].some(v=>v!==undefined && typeof v!=='boolean') ||
          !Array.isArray(r.pending_symbols) || new Set(r.pending_symbols).size!==r.pending ||
          (r.pending_kinds!==undefined && (!r.pending_kinds || typeof r.pending_kinds!=='object' ||
            Array.isArray(r.pending_kinds) || Object.entries(r.pending_kinds).some(([s,k])=>
              !r.pending_symbols.includes(s) || !['market','balance','other','deferred'].includes(k)))) ||
          r.pending_symbols.length!==r.pending || r.pending_symbols.some(v=>typeof v!=='string'||!/^(sh|sz|bj)\d{6}$/.test(v))) ||
         new Set(x.items.map(r=>r.screen_id)).size!==x.items.length ||
         x.items.some((r,i)=>i>0&&r.day>=x.items[i-1].day) ||
         fields.some(k=>x.items.reduce((n,r)=>n+r[k],0)!==x.totals[k]))
        throw new Error('收盘批次与账户不匹配或统计不完整')
      return x
    },
    async outcomes(a,s){
      const result=await request('/api/committee/outcomes'+q(a),s)
      const ts=n=>Number.isFinite(n)&&n>0&&n<8640000000000-28800
      const count=n=>Number.isSafeInteger(n)&&n>=0
      const validTrace=t=>t==null || (
        [t.decisions,t.requests,t.holds,t.unscoped_holds,t.denied,t.reviewing,t.incomplete].every(count) &&
        t.holds+t.unscoped_holds<=t.decisions && t.requests<=t.decisions && t.incomplete<=t.decisions &&
        t.denied<=t.requests && t.reviewing<=t.requests && validDenials(t,count) &&
        (t.holds+t.unscoped_holds ? validId(t.last_hold) : t.last_hold===null))
      if (result.account!==a || !Number.isFinite(result.hours) || result.hours<=0 ||
          !Array.isArray(result.items) || result.items.length>20 ||
          result.items.some(x=>!validId(x?.id) || !x.symbol || !ts(x.finished_at) || !ts(x.end_at) ||
            x.end_at<x.finished_at || typeof x.has_session!=='boolean' || !count(x.buys) || !validTrace(x.trace) ||
            !['current','expired','superseded'].includes(x.window) ||
            !['recorded','closed','mixed','open','order_only','unlinked','rejected'].includes(x.outcome) ||
            (x.outcome==='closed' && (a!=='paper'||!x.buys||!Number.isFinite(x.net_pnl)||!Number.isFinite(x.fees)||x.fees<0))) ||
          new Set(result.items.map(r=>r.id)).size!==result.items.length)
        throw new Error('批准记录与账户不匹配或不完整')
      return result
    },
    async equity(a,days,s){
      if(![7,30,60].includes(days)) throw new Error('无效区间')
      const rows=list(await request('/api/equity'+q(a)+'&days='+days,s))
      if(rows.some(r=>r?.account!=null && r.account!==a)) throw new Error('资产快照账户不匹配。')
      return rows
    },
    async compareDaily(symbol,days,signal){
      if(!isSymbol(symbol)||!windows.includes(days))throw new Error('股票或回测区间无效。')
      const data=await request('/api/backtest/compare?symbol='+symbol+'&days='+days,signal)
      return readComparison(data,symbol,days)
    },
    async usage(signal){return readUsageSummary(await request('/api/llm/usage',signal))},
    async read(page,a,s){
      checkAccount(a)
      if(page==='home'){
        const [system,auto,{snapshot,indexes}]=await Promise.all([request('/api/status',s),request('/api/autopilot'+q(a),s),overview(a,s)])
        if(!system?.now || !auto?.today || !Array.isArray(auto.steps)) throw new Error('系统状态不完整。')
        return {system,auto,snapshot,indexes}
      }
      if(page==='holdings'){
        const [{snapshot},trades]=await Promise.all([overview(a,s),request('/api/trades'+q(a),s)])
        return {snapshot,trades:list(trades).filter(t=>t?.account===a)}
      }
      if(page==='reviews'){
        const [rs,plan]=await Promise.all([reviews(a,s),recovery(a,s)])
        return {reviews:rs,recovery:plan}
      }
      if(page==='screen'){
        const [screen,rs,plan]=await Promise.all([request('/api/screen'+q(a),s),reviews(a,s),recovery(a,s)])
        if(!Object.hasOwn(screen,'latest') || (screen.latest && (screen.latest.account!==a || !Array.isArray(screen.latest.candidates)))) throw new Error('候选池数据不完整或账户不匹配。')
        return {latest:screen.latest,reviews:rs,recovery:plan}
      }
      throw new Error('未知页面')
    },
    async watchlist(s){
      const rows=list(await request('/api/watchlist',s))
      return rows.filter(r=>isSymbol(r?.symbol)).map(r=>({symbol:r.symbol,name:r.name,
        quote:r.quote?.symbol===r.symbol?r.quote:null}))
    },
    async market(symbol,period,s){
      if(!isSymbol(symbol) || !Object.hasOwn(periods,period)) throw new Error('股票代码或周期不正确')
      const raw=await request('/api/stock/'+symbol+'?period='+period+'&count='+(period==='day'?150:120),s)
      return stockData(raw,symbol,period)
    },
    async detail(a,id,symbol,s){
      checkAccount(a); if(!validId(id)) throw new Error('无效会议编号')
      return checkResponse(await request('/api/committee/'+id,s),a,id,symbol)
    },
    async retry(a,r,s){
      if(!canRetry(a,r)) throw new Error('只允许重新提交模拟盘已出错的会议。')
      const result=await request('/api/committee/retry',s,{account:'paper',run_id:r.id})
      if(!validId(result.run_id) || !result.status || typeof result.started!=='boolean') throw new Error('重试回执不完整。')
      return result
    }
  }
}
export const liveApi=createLiveApi()

// Merge acknowledged runs that are not in a lagging GET yet. New attempts never inherit
// the previous failure, thesis, watch or timestamps. The server remains authoritative.
export function mergedReviews(rows, acknowledgements) {
  const result=[...rows], seen=new Set(rows.map(r=>r.id))
  for(const r of acknowledgements) if(!seen.has(r.id)) {result.push(r);seen.add(r.id)}
  return result.sort((a,b)=>b.id-a.id)
}
export function newestBySymbol(rows) {
  const by=new Map()
  for(const row of rows) if(!by.has(row.symbol) || by.get(row.symbol).id<row.id) by.set(row.symbol,row)
  return by
}
export function createRetryGate(api=liveApi) {
  const pending=new Set()
  return async (account,run,confirm,signal)=>{
    if(!canRetry(account,run) || pending.has(run.id) || !confirm('重新审核将调用模型、消耗额度；仅重新开会，不直接下单。确认重试吗？')) return null
    pending.add(run.id)
    try{
      const res=await api.retry(account,run,signal)
      return {started:res.started,row:{account,id:res.run_id,name:run.name,symbol:run.symbol,status:res.status}}
    }finally{pending.delete(run.id)}
  }
}
