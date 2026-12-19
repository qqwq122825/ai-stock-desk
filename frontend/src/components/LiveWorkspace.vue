<script setup>
import {ref, computed, watch, onMounted, onBeforeUnmount} from 'vue'
import {liveApi,canRetry,createRetryGate,mergedReviews,newestBySymbol,reviewState,isActive} from '../live-api.js'
import {createReadResource} from '../resource.js'
import ReviewStatus from './ReviewStatus.vue'
import {isSymbol} from '../market.js'
import LiveDetails from './LiveDetails.vue'
import PaperFills from './PaperFills.vue'
import CockpitHero from './CockpitHero.vue'
import BatchHistory from './BatchHistory.vue'
import ApprovalOutcomes from './ApprovalOutcomes.vue'
import ReviewRecovery from './ReviewRecovery.vue'
import {startReadRecovery} from '../read-recovery.js'

const props=defineProps({account:{type:String,required:true},page:{type:String,required:true}})
const {value,loading,error,load,cancel}=createReadResource()
const retryGate=createRetryGate(), feesPending=ref(new Set()), acknowledgements=ref([]), note=ref(''), uncertain=ref(new Set())
const expanded=ref(''), historyId=ref(null), noticeBad=ref(false)
const reviewPage=computed(()=>['screen','reviews'].includes(props.page))
const all=computed(()=>mergedReviews(value.value?.reviews || [],acknowledgements.value))
const latest=computed(()=>newestBySymbol(all.value))
const rows=computed(()=>props.page==='screen'?(value.value?.latest?.candidates || []):[...latest.value.values()])
const filterFailed=ref(false),keptSymbols=ref(new Set())
function toggleFailed(){filterFailed.value=!filterFailed.value;keptSymbols.value=new Set()}
function bucket(symbol){
  const r=latest.value.get(symbol)
  if(!r) return 'unseen'
  if(isActive(r)) return 'active'
  const s=reviewState(r)
  return ['approved','rejected','wait','error'].includes(s)?s:'other'
}
const counts=computed(()=>{
  const n={error:0,active:0,approved:0,wait:0,rejected:0,unseen:0,other:0}
  rows.value.forEach(row=>n[bucket(row.symbol)]++)
  return n
})
const shown=computed(()=>!filterFailed.value?rows.value:rows.value.filter(r=>bucket(r.symbol)==='error' || keptSymbols.value.has(r.symbol)))
function queuedForBatch(symbol){
  const plan=value.value?.recovery, screen=value.value?.latest, run=latest.value.get(symbol)
  return props.page==='screen' && props.account==='paper' && !error.value &&
    plan?.state==='waiting' && plan.monitor_running===true && plan.account===props.account &&
    typeof plan.next_check_at==='number' && plan.next_check_at>Date.now()/1000 &&
    screen?.account===props.account && Number.isSafeInteger(screen.screen_id) && screen.screen_id>0 && plan.screen_id===screen.screen_id &&
    run?.status==='error' && Number.isFinite(screen.ts_epoch) && Number.isFinite(run.ts) && run.ts>=screen.ts_epoch &&
    Array.isArray(plan.pending_symbols) && plan.pending_symbols.includes(symbol)
}
const keptCount=computed(()=>filterFailed.value?shown.value.filter(r=>bucket(r.symbol)!=='error').length:0)
const originalRank=computed(()=>new Map(rows.value.map((r,i)=>[r.symbol,r.rank ?? i+1])))
const detailRow=computed(()=>all.value.find(r=>r.id===historyId.value && r.symbol===expanded.value) || latest.value.get(expanded.value))
const title={home:'运行流程',screen:'AI 候选池',reviews:'最近的审核',holdings:'持仓与成交'}
const states={done:'已完成',run:'运行中',off:'未运行',wait:'待命',retry:'等待恢复',error:'出错'}
const money=v=>v==null || !Number.isFinite(Number(v))?'—':Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})
function toggle(symbol){expanded.value=expanded.value===symbol?'':symbol;historyId.value=null}
const systemHint=computed(()=>value.value?.system?.now || '')
let alive=true,timer,stopRead
const postAbort=new AbortController()
function refresh(){
  return load(s=>liveApi.read(props.page,props.account,s)).then(()=>{if(alive && !error.value && !loading.value) uncertain.value=new Set()})
}
function refreshReviews(){
  if(!alive || !reviewPage.value || !value.value || loading.value) return
  const previous=value.value
  return load(async s=>({...previous,reviews:await liveApi.reviews(props.account,s)}))
}
watch(value,v=>{
  const ids=new Set((v?.reviews || []).map(x=>x.id))
  if(acknowledgements.value.some(x=>ids.has(x.id))) acknowledgements.value=acknowledgements.value.filter(x=>!ids.has(x.id))
})
async function retry(run) {
  if(!run || latest.value.get(run.symbol)?.id!==run.id || !canRetry(props.account,run) || feesPending.value.has(run.id) || uncertain.value.has(run.id)) return
  feesPending.value.add(run.id)
  try{
    const ack=await retryGate(props.account,run,m=>window.confirm(m),postAbort.signal)
    if(!alive || !ack) return
    if(filterFailed.value) keptSymbols.value.add(run.symbol)
    acknowledgements.value=[...acknowledgements.value.filter(x=>x.id!==ack.row.id),ack.row]
    noticeBad.value=false
    note.value=run.name+'：'+(ack.started?'已提交重新审核':'已有关联审核，未重复提交')+'（#'+ack.row.id+'）。'
    if(expanded.value===run.symbol) historyId.value=null
    await refreshReviews() // only GET after the manually confirmed action
  }catch(e){
    if(alive){uncertain.value.add(run.id);noticeBad.value=true;note.value=(e.message || '请求未完成')+' 未确认重试结果，请刷新后核实，系统不会重复提交。'}
  }finally{if(alive) feesPending.value.delete(run.id)}
}
onMounted(()=>{
  const refreshSnapshot=props.page==='home' || (props.page==='holdings' && props.account==='paper')
  refresh()
  stopRead=startReadRecovery({refresh,eligible:()=>!loading.value && !feesPending.value.size && (!!error.value || reviewPage.value)})
  timer=setInterval(()=>{
    if(!document.hidden && refreshSnapshot && !error.value && !loading.value) refresh()
    if(!document.hidden && reviewPage.value && !error.value && !feesPending.value.size && [...latest.value.values()].some(isActive)) refreshReviews()
  },refreshSnapshot?30000:5000)
})
onBeforeUnmount(()=>{alive=false;stopRead?.();clearInterval(timer);cancel();postAbort.abort()})
</script>
<template>
  <CockpitHero v-if="value && page==='home'" :data="value" :account="account" :stale="!!error"/>
  <ApprovalOutcomes v-if="page==='reviews' && value" :account="account" :snapshot="value">
    <template #before="{outcomes}">
      <BatchHistory :account="account" :snapshot="value" :outcomes="error ? null : outcomes"/>
    </template>
  </ApprovalOutcomes>
  <section class="panel" aria-labelledby="workspace-title">
    <div class="panel-head"><div><h2 id="workspace-title">{{title[page]}}</h2><small v-if="page==='screen'">选股时间：{{value?.latest?.ts || (value?'暂无记录':'—')}} · 查看记录不触发选股</small><small v-else-if="page==='reviews'">最近 50 条记录按股票分组 · 展开查看每次会议</small><small v-else>{{page==='home'?'服务器时间：'+(systemHint || '—') : account==='paper'?'最近 200 条模拟成交 · 页面可见时每 30 秒刷新':'当前账户最近 200 条成交'}}</small></div><button type="button" class="reload" :disabled="loading" @click="refresh">{{loading?'读取中…':'刷新'}}</button></div>
    <p v-if="error" class="notice error" role="alert">{{error}} {{value?'以下保留前次读取的结果。':''}} 页面可见时每 10 分钟重新读取，不会重新提交审核。 <a v-if="error.includes('登录已过期')" href="/login?next=v2">重新登录</a></p>
    <p v-if="!value && loading" class="notice" role="status">正在读取服务器记录…</p>
    <p v-if="note" class="notice" :class="{error:noticeBad}" role="status">{{note}}</p>
    <template v-if="value && page==='home'">
      <ul class="ops"><li v-for="x in value.auto.steps" :key="x.name"><div><b>{{x.name}}</b><small>{{x.when}} · {{x.note}}</small></div><span class="op-state">{{states[x.state] || x.state}}</span></li></ul>
    </template>
    <template v-if="value && reviewPage">
      <ReviewRecovery :account="account" :screen="page==='screen' ? value.latest : null" :counts="counts" :total="rows.length" :page="page" :filter-failed="filterFailed" :kept="keptCount" :recovery="value.recovery" :stale="!!error" @toggle="toggleFailed"/>
      <p v-if="!rows.length" class="notice">{{page==='screen'?'这个账户尚无候选记录。':'这个账户尚无会议记录。'}}</p>
      <p v-else-if="!shown.length" class="notice">当前列表没有审核失败的股票。 <button type="button" class="link" @click="toggleFailed">查看全部股票</button></p>
      <div v-else class="table-wrap"><table class="live-table">
        <thead><tr><th>{{page==='screen'?'排名':'会议'}}</th><th>股票</th><th>{{page==='screen'?'得分':'最近时间'}}</th><th>审核状态</th><th class="action">操作</th></tr></thead>
        <tbody><template v-for="item in shown" :key="item.symbol"><tr :class="{selected:expanded===item.symbol}">
          <td class="rank">{{page==='screen'?originalRank.get(item.symbol):'#'+item.id}}</td>
          <td><strong>{{item.name || item.symbol}}</strong> <a v-if="isSymbol(item.symbol)" class="link quote-link" :href="'#'+account+'/market/'+item.symbol" :aria-label="'查看 '+(item.name || item.symbol)+' 行情'">行情</a><small class="symbol">{{item.symbol}} {{item.industry}}</small><div v-if="page==='screen'" class="stock-reasons">{{item.reasons?.slice(0,3).join(' · ')}}</div></td>
          <td class="small-cut">{{page==='screen'?(item.score ?? '—'):(item.ts_str || '刚刚提交')}}</td>
          <td><ReviewStatus v-if="latest.has(item.symbol)" :status="reviewState(latest.get(item.symbol))"/><span v-else class="pill muted">未见近期审核</span><small v-if="queuedForBatch(item.symbol)" class="symbol" title="该账户、该批次的检查点尚未完成这只股票；探测成功才会继续。">本批待恢复</small><small v-if="latest.get(item.symbol)?.watch?.status==='active' && latest.get(item.symbol).watch.entry!=null" class="symbol">观察价 {{latest.get(item.symbol).watch.entry}}</small></td>
          <td class="action"><div class="live-actions"><button v-if="canRetry(account,latest.get(item.symbol))" type="button" class="reload" :disabled="!!error || loading || feesPending.has(latest.get(item.symbol).id) || uncertain.has(latest.get(item.symbol).id)" @click.stop="retry(latest.get(item.symbol))">{{feesPending.has(latest.get(item.symbol).id)?'提交中…':'重试审核'}}</button>
          <button v-if="latest.has(item.symbol)" type="button" class="link" :aria-expanded="expanded===item.symbol" @click.stop="toggle(item.symbol)">{{expanded===item.symbol?'收起':'查看详情'}}</button><span v-else>—</span></div></td>
        </tr>
        <tr v-if="expanded===item.symbol && detailRow" class="subrow"><td colspan="5"><div v-if="page==='reviews'" class="sublinks"><span>会议记录</span><button v-for="r in all.filter(x=>x.symbol===item.symbol)" :key="r.id" type="button" class="link" :aria-pressed="detailRow.id===r.id" @click="historyId=r.id">#{{r.id}}</button></div><LiveDetails :account="account" :run="detailRow"/></td></tr>
        </template></tbody></table></div>
    </template>
    <template v-if="value && page==='holdings'">
      <div class="metrics"><div><span>总资产</span><b>{{money(value.snapshot.equity)}}</b></div><div><span>持仓市值</span><b>{{money(value.snapshot.market_value)}}</b></div><div><span>累计盈亏</span><b>{{money(value.snapshot.total_pnl)}}</b></div></div>
      <h3 class="table-title">当前持仓</h3><div v-if="value.snapshot.positions.length" class="table-wrap"><table><thead><tr><th>股票</th><th>持股 / 可卖</th><th>现价 / 成本</th><th>浮动盈亏</th></tr></thead><tbody><tr v-for="p in value.snapshot.positions" :key="p.symbol"><td>{{p.name}} <a v-if="isSymbol(p.symbol)" class="link quote-link" :href="'#'+account+'/market/'+p.symbol" :aria-label="'查看 '+(p.name || p.symbol)+' 行情'">行情</a><small class="symbol">{{p.symbol}}</small></td><td>{{p.shares}} / {{p.sellable}}</td><td>{{money(p.price)}} / {{money(p.avg_cost)}}</td><td>{{money(p.pnl)}}</td></tr></tbody></table></div><p v-else class="notice">当前账户为空仓。</p>
      <PaperFills v-if="account==='paper'" :trades="value.trades"/>
      <template v-else>
        <h3 class="table-title">最近成交</h3><div v-if="value.trades.length" class="table-wrap"><table><thead><tr><th>日期时间</th><th>股票</th><th>方向</th><th>股数</th><th>成交价</th><th>费用</th></tr></thead><tbody><tr v-for="t in value.trades" :key="t.id"><td>{{t.ts_str}}</td><td>{{t.name}} <a v-if="isSymbol(t.symbol)" class="link quote-link" :href="'#'+account+'/market/'+t.symbol" :aria-label="'查看 '+(t.name || t.symbol)+' 行情'">行情</a><small class="symbol">{{t.symbol}}</small></td><td>{{({buy:'买入',sell:'卖出'})[t.side] || t.side}}</td><td>{{t.shares}}</td><td>{{money(t.price)}}</td><td>{{money(t.fee)}}</td></tr></tbody></table></div><p v-else class="notice">当前账户没有成交记录。</p>
      </template>
    </template>
  </section>
</template>
