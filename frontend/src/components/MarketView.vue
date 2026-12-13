<script setup>
import {ref,computed,watch,onBeforeUnmount,onMounted} from 'vue'
import {liveApi} from '../live-api.js'
import {createReadResource} from '../resource.js'
import {isSymbol,parseSymbol,periods,chartOptions,loadCharts} from '../market.js'
const props=defineProps({symbol:String,account:String})
const watchRows=createReadResource(),stock=createReadResource()
const {value:rows,loading:watchLoading,error:watchError}=watchRows
const {value:data,loading,error}=stock
const period=ref('day'),lower=ref('成交量'),query=ref(''),warning=ref(''),chartError=ref(false),plot=ref(null)
const selected=computed(()=>props.symbol || rows.value?.[0]?.symbol || '')
const quote=computed(()=>data.value?.quote)
const label=computed(()=>quote.value?.name || rows.value?.find(x=>x.symbol===selected.value)?.name || selected.value)
const link=s=>'#'+props.account+'/market/'+s
const price=v=>Number.isFinite(v)&&v>0?v.toFixed(3).replace(/(\.\d\d)0$/,'$1'):'—'
const pct=v=>Number.isFinite(v)?(v>0?'+':'')+v.toFixed(2)+'%':'—'
const tone=v=>!Number.isFinite(v)||!v?'':v>0?'up':'down'
const timestamp=computed(()=>{
  const t=quote.value?.time
  return /^\d{14}$/.test(t)?t.replace(/^(....)(..)(..)(..)(..)(..)$/,'$1-$2-$3 $4:$5:$6'):quote.value?.date||'时间未知'
})
const book=computed(()=>[...[4,3,2,1,0].map(i=>['卖'+(i+1),quote.value?.asks?.[i]]),
  ...[0,1,2,3,4].map(i=>['买'+(i+1),quote.value?.bids?.[i]])])
function go(){
  const s=parseSymbol(query.value)
  if(!s){warning.value='请填六位代码，可带 sh、sz 或 bj 前缀。';return}
  warning.value='';query.value=''
  if(s===selected.value) refresh()
  else location.hash=link(s)
}
function refresh(){
  const symbol=selected.value,p=period.value
  if(!isSymbol(symbol)) return
  return stock.load(signal=>liveApi.market(symbol,p,signal),{clear:true})
}
function list(){return watchRows.load(signal=>liveApi.watchlist(signal))}
watch(()=>props.symbol,()=>window.scrollTo(0,0))
watch([selected,period],()=>{
  stock.cancel();data.value=null;error.value='';warning.value=''
  refresh()
},{immediate:true})
let chart,observer,epoch=0
function clear(){
  epoch++;observer?.disconnect();chart?.dispose();chart=null
}
async function render(){
  clear();chartError.value=false
  if(!plot.value||!data.value) return
  const id=epoch
  try{
    const lib=await loadCharts()
    if(id!==epoch||!plot.value) return
    chart=lib.init(plot.value)
    chart.setOption(chartOptions(data.value,lower.value))
    observer=new ResizeObserver(()=>chart?.resize())
    observer.observe(plot.value)
  }catch{if(id===epoch){clear();chartError.value=true}}
}
watch([data,lower],render,{flush:'post'})
onMounted(()=>{window.scrollTo(0,0);list()})
onBeforeUnmount(()=>{clear();stock.cancel();watchRows.cancel()})
</script>
<template>
  <section class="market" aria-label="行情快照">
    <div class="toolbar panel">
      <form @submit.prevent="go">
        <input v-model="query" aria-label="股票代码" placeholder="六位代码或带前缀" maxlength="8"/>
        <button type="submit">查看行情</button>
      </form>
      <span v-if="warning" role="alert">{{warning}}</span>
      <a class="link" :href="'/?tools='+account+'#watch'">管理自选 ↗</a>
    </div>
    <div class="market-grid">
      <div class="panel chart-card">
        <header><div><h2>{{label || '选择股票'}}</h2> <small v-if="label!==selected">{{selected}}</small></div>
          <button :disabled="!isSymbol(selected)||loading" @click="refresh">刷新行情</button></header>
        <p v-if="selected && !isSymbol(selected)" role="alert">代码无效，请重新输入。</p>
        <p v-else-if="loading || (!selected && watchLoading)" role="status">正在读取行情…</p>
        <p v-else-if="error" role="alert">{{error}} <button @click="refresh">重新读取</button></p>
        <p v-else-if="!data">输入代码或从自选中选择一只股票。</p>
        <div v-else class="quote-strip">
          <template v-if="quote">
            <b :class="tone(quote.pct)">{{price(quote.price)}}</b>
            <strong :class="tone(quote.pct)">{{quote.suspended?'停牌':pct(quote.pct)}}</strong>
            <span v-for="[key,name] of [['open','开盘'],['high','最高'],['low','最低'],['prev_close','昨收']]" :key="key">{{name}} <strong>{{price(quote[key])}}</strong></span>
            <small>报价 {{timestamp}}</small>
          </template>
          <small v-else>报价缺失，仅展示历史 K 线。</small>
        </div>
        <div class="periods" v-if="isSymbol(selected)">
          <button v-for="(name,key) in periods" :key="key" :aria-pressed="key===period" @click="period=key">{{name}}</button>
        </div>
        <template v-if="data">
          <div ref="plot" role="img" :aria-label="label+' '+periods[period]+'，截至 '+data.bars.at(-1).t" class="plot"></div>
          <p v-if="chartError" role="alert">图表未能加载。<button @click="render">重试图表</button></p>
          <div class="periods"><button v-for="k in ['成交量','MACD','KDJ']" :key="k" :aria-pressed="k===lower" @click="lower=k">{{k}}</button><small>K 线截至 {{data.bars.at(-1).t}}</small></div>
          <small>红涨绿跌 · 滑动或缩放查看历史 · 未结束的周期仍可能变化</small>
        </template>
      </div>
      <aside class="panel depth"><h2>五档盘口</h2>
        <p v-if="!quote">暂无盘口</p>
        <template v-else>
          <div class="level"><small>档位</small><small>价格</small><small>数量（手）</small></div>
          <div v-for="[side,item] of book" :key="side" class="level" :class="{split:side==='买1'}">
            <span>{{side}}</span><b :class="tone(item?.[0]>0 && quote.prev_close>0?item[0]-quote.prev_close:null)">{{price(item?.[0])}}</b>
            <span>{{item?.[0]>0 && Number.isFinite(item[1])?item[1].toLocaleString('zh-CN'):'—'}}</span>
          </div>
        </template>
      </aside>
      <aside class="panel stocks">
        <header><h2>自选 <small>{{rows?.length??'—'}}</small></h2><button :disabled="watchLoading" @click="list">刷新列表</button></header>
        <p v-if="watchError" role="alert">{{watchError}} {{rows?'下方为上次快照。':''}}</p>
        <p v-else-if="watchLoading">读取中…</p><p v-else-if="!rows?.length">尚无自选</p>
        <div class="ticker-list">
          <a v-for="r in rows" :key="r.symbol" :href="link(r.symbol)" :aria-current="selected===r.symbol?'true':null">
            <span>{{r.name||r.symbol}}<small>{{r.symbol}}</small></span><b>{{price(r.quote?.price)}}</b>
            <span :class="tone(r.quote?.pct)">{{r.quote?.suspended?'停牌':pct(r.quote?.pct)}}</span>
          </a>
        </div>
      </aside>
    </div>
  </section>
</template>
<style scoped>
.market{display:grid;gap:14px;font-size:14px;font-variant-numeric:tabular-nums}
.market-grid{display:grid;grid-template-columns:275px minmax(0,1fr) 230px;grid-template-areas:"stocks chart depth";gap:14px;align-items:start}
.market .panel{padding:16px;min-width:0}
.market-grid .panel+.panel{margin-top:0}
.market .toolbar,form,header,.periods,.quote-strip{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header,.toolbar{justify-content:space-between}
.market .toolbar{padding:12px 16px}
.market h2{font-size:17px;display:inline;margin:0}
.market small,.market p,.quote-strip span{color:var(--desk-muted);font-size:12px}
.market p[role=alert],.toolbar [role=alert]{color:#ffca72}
.market button,.market input{font:inherit;border-radius:7px;padding:7px 12px;border:1px solid var(--desk-edge);background:var(--desk-bg);color:var(--desk-text);max-width:100%}
.market input{width:245px;min-width:0}
.market button{cursor:pointer;font-size:13px}
.market button:disabled{opacity:.6;cursor:default}
.market button:hover,.market a:hover{border-color:var(--desk-accent)}
.market button[type=submit],.market button[aria-pressed=true]{background:var(--desk-accent);color:var(--desk-ink);font-weight:650}
.stocks{grid-area:stocks}
.chart-card{grid-area:chart}
.depth{grid-area:depth}
.ticker-list{max-height:555px;overflow:auto;scrollbar-width:thin;margin:10px -8px -8px}
.ticker-list a,.level{display:grid;grid-template-columns:minmax(0,1fr) auto 68px;text-align:right;align-items:center;gap:6px;padding:9px 6px;font-size:13px;border-top:1px solid var(--desk-edge);color:var(--desk-text);text-decoration:none}
.ticker-list a>:first-child,.level>:first-child{text-align:left;overflow-wrap:anywhere}
.ticker-list a small{display:block}
.ticker-list a[aria-current],.ticker-list a:hover{background:var(--desk-field);color:var(--desk-accent)}
.level{padding:10px 0;border-top:none}
.level.split{border-top:1px dashed #4c6784}
.quote-strip{margin:12px 0;gap:8px 15px}
.quote-strip b{font-size:26px}
.quote-strip span strong{color:var(--desk-text)}
.quote-strip small{margin-left:auto}
.periods{gap:5px;margin:12px 0}
.periods small{margin-left:auto}
.plot{width:100%;height:392px;overflow:hidden}
.market .up{color:#ff8796}.market .down{color:#49dab2}
@media(max-width:1150px){
  .market-grid{grid-template-columns:minmax(0,1fr) 218px;grid-template-areas:"chart depth" "stocks stocks"}
  .ticker-list{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));column-gap:18px;max-height:330px}
}
@media(max-width:775px){
  .market-grid{grid-template-columns:1fr;grid-template-areas:"chart" "stocks" "depth"}
  .market .panel{padding:12px}
  .market .toolbar{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:7px}
  .market .toolbar .link{grid-area:1/2;font-size:12px}
  .market .toolbar [role=alert]{grid-column:1/-1}
  .market form{display:grid;grid-template-columns:minmax(0,1fr) auto;width:100%;gap:6px}
  .market input{width:100%;font-size:16px;padding-inline:7px}
  .market form button{padding-inline:8px}
  .plot{max-height:42vh}
  .plot{height:335px}
  .periods button{padding:7px 10px}
  .periods small,.quote-strip small{width:100%;margin:0}
  .quote-strip{gap:6px 12px}
  .quote-strip strong:nth-child(2){flex:1 0 45%}
}
</style>
