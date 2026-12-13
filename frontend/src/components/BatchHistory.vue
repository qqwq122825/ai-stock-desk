<script setup>
import {computed,ref,watch,onBeforeUnmount} from 'vue'
import {liveApi} from '../live-api.js'
import {createReadResource} from '../resource.js'

const props=defineProps({account:{type:String,required:true},snapshot:Object})
const {value,loading,error,load,cancel}=createReadResource()
const expanded=ref(false)
const totals=computed(()=>value.value?.totals)
const rows=computed(()=>value.value?.items || [])
const signalDays=computed(()=>rows.value.filter(r=>r.system_402.length||r.probe_402||r.causes.includes('balance')).length)
const categories=[['approved','通过'],['wait','等条件'],['rejected','未通过'],['pending','未完成']]
const percent=(a,b)=>b?(100*a/b).toFixed(1)+'%':'—'
const label=day=>day.slice(4,6)+'/'+day.slice(6)
function hint(row){
  const tags=[]
  if(!row.planned) return row.no_position?'仓位上限为零，未送审':'本批未送审'
  if(row.pending && row.stopped) tags.push('本批已停止重试')
  if(row.causes.includes('market')) tags.push('行情或日线缺失')
  if(row.causes.includes('balance') || row.probe_402) tags.push('本批曾报 402')
  else if(row.system_402.length) tags.push('同期系统报 402')
  if(row.causes.includes('other')) tags.push('其他审核异常')
  return tags.join(' · ') || (row.pending?'尚无完整结论':'已完成')
}
function refresh(){return load(signal=>liveApi.closeHistory(props.account,signal))}
watch(()=>props.snapshot,refresh,{immediate:true})
onBeforeUnmount(cancel)
</script>

<template>
  <section class="panel batches" aria-label="收盘审核回顾">
    <header><h2>收盘审核回顾</h2><small>{{account==='paper'?'模拟盘':'实盘'}} · 过去 30 天{{rows.length?" · "+rows.length+" 个批次":""}}</small></header>
    <p v-if="error" class="warn" role="status">暂时无法读取批次，{{value?'以下为上次记录。':'未按零计算。'}} <button class="reload" :disabled="loading" @click="refresh">重新读取</button></p>
    <p v-else-if="!value && loading">正在核对收盘记录…</p>
    <p v-else-if="!rows.length">{{value?.skipped?'没有可核实的批次。':'近 30 天没有本账户的收盘批次记录。'}}</p>
    <template v-if="rows.length">
      <div class="summary">
        <div class="score"><span>已完成 / 计划审核</span><strong>{{totals.completed}} <small>/ {{totals.planned}}</small></strong></div>
        <div class="dist">
          <div class="rail" aria-hidden="true">
            <i v-for="[k] in categories" :key="k" :class="k" :style="{flexGrow:totals[k]}"></i>
          </div>
          <div class="legend">
            <span v-for="[k,name] in categories" :key="k"><i :class="k"></i>{{name}} <b>{{totals[k]}}</b></span>
          </div>
        </div>
        <div class="score"><span>已完成中的通过率</span><strong>{{percent(totals.approved,totals.completed)}}</strong></div>
      </div>
      <div class="line">
        <span v-if="totals.pending"><b class="warn">{{totals.pending}} 项未完成</b>，不算作未通过。</span>
        <span v-else>{{totals.planned?'本期计划均已出结论。':'本期没有送审候选。'}}</span>
        <button class="toggle" :aria-expanded="expanded" @click="expanded=!expanded">{{expanded?'收起明细':'按日查看'}} {{expanded?'−':'＋'}}</button>
      </div>
      <ul v-if="expanded">
        <li v-for="r in rows" :key="r.screen_id">
          <div class="date">{{label(r.day)}} <small>#{{r.screen_id}}</small></div>
          <div v-if="r.planned" class="counts">完成 {{r.completed}}/{{r.planned}}　通过 {{r.approved}} · 等条件 {{r.wait}} · 未通过 {{r.rejected}}</div>
          <div v-else class="counts">计划 0 项</div>
          <div :class="{warn:r.pending}">{{hint(r)}}</div>
          <details v-if="r.pending">
            <summary>未完成 {{r.pending}} 项 · 查看代码</summary>
            <div class="symbols">{{r.pending_symbols.join('　')}}</div>
          </details>
        </li>
      </ul>
      <p v-if="signalDays">
        {{signalDays}} 个收盘时段出现 402（模型余额或额度不足）。同期系统记录涵盖全站 15:05–17:00 的调用，不能据此判定个股失败原因。
      </p>
      <p v-if="expanded">按收盘时保存的批次统计，同批同股只算一次。等条件计入已完成；通过率不代表交易胜率。</p>
      <p v-if="value.usage==='partial'||value.usage==='unavailable'" class="warn">系统用量记录{{value.usage==='unavailable'?'不可用':'不完整'}}，不能排除其他调用失败。</p>
    </template>
    <p v-if="value?.skipped" class="warn">有 {{value.skipped}} 份记录重复或无法核实，已从统计中排除。</p>
  </section>
</template>
<style scoped>
.batches{padding:16px clamp(12px,2vw,22px);font-variant-numeric:tabular-nums;font-size:13px}
.batches header,.line,.legend{display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap}
.batches small,.batches p,.batches .score span,.legend,.counts{font-size:12px;color:var(--desk-muted)}
.summary{display:grid;grid-template-columns:auto 1fr auto;gap:clamp(20px,4vw,65px);align-items:center;margin:10px 0 12px}
.score strong{display:block;font-size:25px;line-height:1.25;margin-top:3px}
.score small{font-size:16px}
.rail{display:flex;height:9px;border-radius:6px;overflow:hidden;background:var(--desk-field);margin-bottom:10px}
.approved{background:#3ad4bc}.wait{background:#72acff}.rejected{background:#b298f7}.pending{background:#dba75a}
.legend i{display:inline-block;width:7px;height:7px;border-radius:2px;margin-right:5px;vertical-align:1px}
.legend b{color:var(--desk-text)}
.line,.batches li{border-top:1px solid var(--desk-edge);padding-top:9px}
.batches .warn{color:#ffcd83}
.toggle,.batches summary{color:var(--desk-accent);cursor:pointer}
.toggle{background:transparent;padding:5px 0 5px 5px;font-size:13px;border:0}
.batches p{line-height:1.55;margin:5px 0 0}
.batches ul{list-style:none;margin:8px 0;padding:0}
.batches li{display:grid;grid-template-columns:100px minmax(245px,1.1fr) 1fr;gap:6px 12px;padding-bottom:9px}
.batches details{grid-column:2/-1;font-size:12px}
.symbols{overflow-wrap:anywhere;line-height:1.85;margin-top:4px}
@media(max-width:790px){
  .summary{grid-template-columns:1fr auto;gap:13px}
  .dist{grid-row:2;grid-column:1/-1}
  .rail{margin-bottom:7px}
  .score:last-child{text-align:right}
  .batches li{grid-template-columns:1fr;gap:5px}
  .batches details{grid-column:1}
}
</style>
