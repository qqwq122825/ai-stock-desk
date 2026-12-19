<script setup>
import {computed,watch,onBeforeUnmount} from 'vue'
import {liveApi} from '../live-api.js'
import {createReadResource} from '../resource.js'
import {screenBatch} from '../screen-batch.js'
const props=defineProps({screen:Object,account:String,counts:{type:Object,required:true},total:{type:Number,required:true},filterFailed:Boolean,kept:{type:Number,default:0},recovery:{type:Object,default:null},page:String,stale:Boolean})
defineEmits(['toggle'])
// 收盘记录单独读取，慢响应或失败不阻塞候选表。仅刷新会议时复用当前选股快照。
const {value:history,loading:checking,load,cancel}=createReadResource()
const current=computed(()=>!props.stale && props.page==='screen' && props.total ? props.screen : null)
watch(current,s=>{
  if(!s){cancel();return}
  load(signal=>liveApi.closeHistory(props.account,signal),{clear:true})
},{immediate:true})
onBeforeUnmount(cancel)
const batch=computed(()=>screenBatch(props.account,current.value,history.value))
const observation=computed(()=>!checking.value && batch.value?.observation)
const stages=computed(()=>[
  ['error','审核出错','#ff7687'],['active','进行中','#59d4ef'],['approved','已通过','#4fd9a7'],['wait','等条件','#f3c57e'],['rejected','未通过','#96a8cb'],
  ...(props.page==='screen'?[['unseen','未见审核','#6c83a6']]:[]),...(props.counts.other?[['other','其他状态','#bca4f4']]:[]),
])
const nextCheck=computed(()=>{
  const ts=props.recovery?.next_check_at
  if(props.stale || typeof ts!=='number' || !Number.isFinite(ts) || ts<=0) return ''
  const d=new Date(ts*1000)
  if(!Number.isFinite(+d) || +d<=Date.now()) return ''
  return new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23',timeZone:'Asia/Shanghai'}).format(d)
})
</script>
<template>
  <section class="rv-summary" aria-label="审核进度与故障恢复">
    <p v-if="current && checking" class="rv-note" role="status">正在核对收盘批次…</p>
    <p v-else-if="batch" class="rv-batch" :class="{warn:batch.warn}" role="status">
      <strong>{{batch.title}}</strong><span>{{batch.detail}}</span>
    </p>
    <section v-if="observation" class="rv-pool" aria-label="研究观察池">
      <header><h3>研究观察池</h3><span :class="{warn:observation.status==='error'}">{{observation.label}}</span></header>
      <p v-if="observation.reason">{{observation.reason}}</p>
      <ul v-if="observation.items.length">
        <li v-for="item in observation.items" :key="item.symbol">
          <header><b>#{{item.rank}} {{item.name}} <small>{{item.symbol}}</small></b>
            <span :class="{watch:item.view==='watch'}">{{item.view==='watch'?'列入观察':'不列入'}}</span>
          </header>
          <p><b>亮点</b> {{item.strength}}</p><p><b>风险</b> {{item.risk}}</p>
        </li>
      </ul>
      <p>仅供观察，不是买入授权。下一工作日盘中条件恢复时，巡检可提示 AI 重新判断，仍须正式过会和风控；持续禁开仓则本批到期。</p>
    </section>
    <header class="rv-heading"><div><span class="rv-rail" aria-hidden="true"></span><h3>{{page==='screen'?'个股最近审核':'审核进度'}}</h3><span class="rv-scope">{{page==='screen'?'本批候选':'近期股票'}} · {{total}} 只</span></div>
      <button v-if="total || filterFailed" class="rv-filter" type="button" :aria-pressed="filterFailed" @click="$emit('toggle')">{{filterFailed?'显示全部':'只看失败'}}</button>
    </header>
    <div v-if="total" class="rv-bar" aria-hidden="true"><i v-for="[id,,color] in stages.filter(([s])=>counts[s]>0)" :key="id" :style="{flexGrow:counts[id],backgroundColor:color}"></i></div>
    <ul class="rv-metrics"><li v-for="[id,label] in stages" :key="id" :class="{'rv-errors':id==='error' && counts.error}">
      {{label}} <b>{{counts[id]}}</b></li></ul>
    <p class="rv-status"><b>收盘故障恢复</b><span>{{recovery?.label || '暂未取得服务器恢复状态'}}</span>
      <span v-if="nextCheck">服务器计划检查 {{nextCheck}}（北京时间）</span>
    </p>
    <p class="rv-note">恢复计划仅针对当天收盘任务，不代表重跑所有历史错误。{{stale?'当前为上次读取的统计。':''}}{{page==='screen'?'下表按个股匹配当前账户最近 50 场，可能包含旧批次；未见记录不等于从未审核。':'按每只股票最近一次会议计数；正常否决和等待条件不是故障。'}}<span v-if="filterFailed && kept"> · 本次重试的 {{kept}} 行保留在此，方便查看进度。</span></p>
  </section>
</template>
<style scoped>
.rv-batch{display:flex;align-items:baseline;gap:3px 14px;flex-wrap:wrap;margin:0 0 12px;padding-bottom:10px;border-bottom:1px solid #294866;font-size:13px;line-height:1.55}
.rv-batch strong{font-size:15px;color:#72e4ee}.rv-batch.warn strong{color:#ffc681}
.rv-pool{border-bottom:1px solid #294866;margin-bottom:12px;padding-bottom:10px;color:#aec2da;font-size:12px;line-height:1.6;overflow-wrap:anywhere}
.rv-pool header{display:flex;align-items:baseline;flex-wrap:wrap;gap:2px 12px}.rv-pool h3{margin:0;font-size:15px;color:#dbf7fc}
.rv-pool ul{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr));gap:8px;margin:8px 0;padding:0;list-style:none}
.rv-pool li{padding:10px 12px;border:1px solid #2b4867;border-radius:8px;background:#0d1a30}
.rv-pool li header{justify-content:space-between}.rv-pool b{color:#dae9ff}.rv-pool small{color:#99b4d6;font-weight:400}
.rv-pool p{margin:5px 0 0}.rv-pool .watch{color:#72e4ee}.rv-pool .warn{color:#ffc681}
.rv-summary{margin:12px clamp(12px,2.1vw,22px) 18px;padding:13px 15px 11px;border:1px solid #294866;border-radius:10px;background:linear-gradient(100deg,#102239,#101b33);color:#d5e3f7}
.rv-heading,.rv-heading>div,.rv-metrics,.rv-status{display:flex;align-items:center;flex-wrap:wrap}.rv-heading{justify-content:space-between;gap:8px}.rv-heading>div{gap:8px}.rv-heading h3{margin:0;font-size:15px;letter-spacing:.06em;color:#dbf7fc}.rv-rail{width:3px;height:14px;background:#49d4e6;border-radius:2px}
.rv-scope,.rv-note{color:#a6b9d3;font-size:12px}.rv-filter{cursor:pointer;padding:4px 9px;border:1px solid #46617e;border-radius:6px;background:#152a43;color:#cddff2;font-size:12px;font-weight:600;line-height:1.4}.rv-filter[aria-pressed=true]{border-color:#bd7682;color:#ffd5db;background:#3b2635}.rv-filter:focus-visible{outline:2px solid #73eaff;outline-offset:2px}
.rv-bar{display:flex;gap:2px;height:3px;margin-top:12px;overflow:hidden;border-radius:2px}.rv-bar i{min-width:1px}.rv-metrics{gap:6px 14px;margin:9px 0 0;padding:0;list-style:none}.rv-metrics li{color:#adbfda;font-size:12px;white-space:nowrap}.rv-metrics b{margin-left:2px;font:650 14px ui-monospace,Menlo,monospace;color:#e0edff}.rv-metrics .rv-errors,.rv-metrics .rv-errors b{color:#ff94a3}
.rv-status{gap:3px 9px;margin:10px 0 0;padding-top:9px;border-top:1px solid #263c55;color:#c4d6ee;font-size:12px;line-height:1.55}.rv-status b{color:#8dd5df;white-space:nowrap}.rv-note{margin:4px 0 0;font-size:11px;line-height:1.6}
@media(max-width:480px){.rv-summary{padding:10px}.rv-metrics{gap:5px 10px}.rv-note{font-size:11px}}
</style>
