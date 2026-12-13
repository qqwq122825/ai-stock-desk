<script setup>
import {computed,ref,onMounted,onBeforeUnmount} from 'vue'
import {liveApi} from '../live-api.js'
import {createReadResource} from '../resource.js'
import {performanceOf} from '../performance.js'
const props=defineProps({account:{type:String,required:true}})
const {value,loading,error,load,cancel}=createReadResource()
const days=ref(30), mode=ref('equity'), hover=ref(null)
let timer
function refresh(period=days.value){
  const clear=period!==days.value
  days.value=period
  hover.value=null
  return load(signal=>liveApi.equity(props.account,period,signal),{clear})
}
onMounted(()=>{
  refresh()
  timer=setInterval(()=>{if(!document.hidden && !loading.value) refresh()},300000)
})
onBeforeUnmount(()=>{clearInterval(timer);cancel()})
const stats=computed(()=>performanceOf(value.value))
const fmtScale=n=>n.toLocaleString('zh-CN',{maximumFractionDigits:2})
const pct=n=>(n>0?'+':'')+n.toFixed(2)+'%'
const label=r=>new Date(r.ts*1000+28800000).toISOString().slice(5,16).replace('T',' ')
const amount=r=>mode.value==='equity'?'¥ '+r.equity.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}):pct(r.drawdown)
const graph=computed(()=>{
  const rows=stats.value.values
  let lo=Infinity,hi=-Infinity
  for(const row of rows){const v=row[mode.value];lo=Math.min(lo,v);hi=Math.max(hi,v)}
  const coords=rows.map((row,i)=>({
    x:i*1000/(rows.length-1),
    y:hi===lo?95:172-154*(row[mode.value]-lo)/(hi-lo),row
  }))
  const path=coords.map(({x,y})=>x.toFixed(2)+','+y.toFixed(2)).join(' ')
  return {path,lo,hi,focus:coords[hover.value]||coords.at(-1)}
})
function locate(e){
  const box=e.currentTarget.getBoundingClientRect()
  hover.value=Math.round((e.clientX-box.left)/box.width*(stats.value.values.length-1))
}
</script>
<template>
  <section class="panel equity-panel" aria-label="账户表现">
    <div class="row">
      <h2>账户表现</h2>
      <div class="switches"><button v-for="n in [7,30,60]" :key="n" :aria-pressed="days===n" @click="refresh(n)">{{n}} 天</button></div>
    </div>
    <p v-if="error" role="alert">{{error}} {{value?'保留上次快照。':''}} <button class="link" @click="refresh()">重试</button></p>
    <template v-if="stats">
      <div class="numbers">
        <div v-for="[k,v] in [['区间收益',stats.change],['最大回撤',stats.worst],['当前回撤',stats.current]]" :key="k">
          {{k}}<b :class="v>0?'ck-up':v<0?'ck-down':''">{{pct(v)}}</b>
        </div>
      </div>
      <div class="row">
        <div class="switches"><button v-for="[id,name] in [['equity','资产'],['drawdown','回撤']]" :key="id" :aria-pressed="mode===id" @click="mode=id">{{name}}</button></div>
        <small>{{label(graph.focus.row)}} · {{amount(graph.focus.row)}}</small>
      </div>
      <div class="plot"><div class="scale">
        <small>{{mode==='equity'?fmtScale(graph.hi):pct(graph.hi)}}</small>
        <small v-if="graph.hi!==graph.lo">{{mode==='equity'?fmtScale(graph.lo):pct(graph.lo)}}</small>
      </div>
      <svg viewBox="0 0 1000 190" preserveAspectRatio="none" aria-hidden="true" @pointermove="locate" @pointerdown="locate" @pointerleave="hover=null">
        <defs><linearGradient id="wash" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".24"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>
        <path d="M0 18H1000M0 95H1000M0 172H1000" stroke="var(--desk-edge)" stroke-dasharray="5 6"/>
        <polygon :points="'0,190 '+graph.path+' 1000,190'" fill="url(#wash)"/>
        <polyline :points="graph.path" fill="none" stroke="currentColor" stroke-width="2.2" vector-effect="non-scaling-stroke"/>
        <line :x1="graph.focus.x" :x2="graph.focus.x" y1="0" y2="190" stroke="currentColor" stroke-dasharray="4"/>
      </svg></div>
      <div class="row"><small>{{label(stats.values[0])}}</small><small>{{stats.values.length}} 个快照</small><small>{{label(stats.values.at(-1))}}</small></div>
      <p class="caption">按区间首末快照计算，回撤从区间内此前高点算起。未剔除出入金及手动校准。</p>
    </template>
    <p v-else-if="!error" class="blank">{{loading?'正在读取资产快照…':value?.length>=2?'快照存在异常，无法计算收益。':'该区间不足两条资产快照，暂不计算收益与回撤。'}}</p>
  </section>
</template>
<style scoped>
.equity-panel{padding:18px;min-width:0}
.row,.switches,.numbers{display:flex;align-items:center}
.row{justify-content:space-between;gap:5px;flex-wrap:wrap}
.numbers{margin:18px 0;gap:10px}
.numbers>div{flex:1;min-width:0}
.numbers,b,small,.caption,.blank{font-variant-numeric:tabular-nums}
.numbers,small,.caption,.blank{color:var(--desk-muted);font-size:12px}
b{display:block;font-size:clamp(15px,2vw,23px);color:var(--desk-text);overflow-wrap:anywhere}
.switches{padding:3px;background:var(--desk-bg);border-radius:8px}
button{border:0;background:none;color:var(--desk-muted);padding:6px 10px;font-size:12px;border-radius:5px}
button[aria-pressed=true]{background:var(--desk-field);color:var(--desk-accent)}
.plot{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center}.scale{height:174px;display:flex;flex-direction:column;justify-content:space-between;padding:15px 7px 13px 0;max-width:82px}
.scale small{font-size:11px;overflow-wrap:anywhere}
svg{display:block;width:100%;height:174px;margin:8px 0;color:var(--desk-accent);cursor:crosshair;touch-action:pan-y}
.caption{margin:10px 0 0}
.blank{min-height:156px;display:grid;place-content:center;text-align:center;line-height:2}
@media(max-width:540px){.equity-panel{padding:13px}button{padding:6px 8px}small{font-size:11px}svg,.scale{height:128px}}
</style>
