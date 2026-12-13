<script setup>
import {computed,ref,watch,onBeforeUnmount} from 'vue'
import {liveApi,linkBatchApprovals,pendingDetails} from '../live-api.js'
import {createReadResource} from '../resource.js'

const props=defineProps({account:{type:String,required:true},snapshot:Object,outcomes:Object})
const {value,loading,error,load,cancel}=createReadResource()
const expanded=ref(false)
const totals=computed(()=>value.value?.totals)
const rows=computed(()=>value.value?.items || [])
const reasons={deferred:'前组出错未启动',failed:'会议失败',market:'行情缺失',balance:'本组因 402 暂停',other:'其他异常',unknown:'原因待核实'}
function groups(entries){
  return Object.entries(reasons).map(([kind,label])=>({kind,label,entries:entries.filter(x=>x.kind===kind)}))
    .filter(g=>g.entries.length)
}
const breakdown=computed(()=>{
  const reviews=error.value || loading.value ? [] : props.snapshot?.reviews || []
  const entries=rows.value.map(r=>[r.screen_id,pendingDetails(r,reviews,props.account)])
  return {total:groups(entries.flatMap(([,v])=>v)),byId:new Map(entries.map(([k,v])=>[k,groups(v)]))}
})
const signalDays=computed(()=>rows.value.filter(r=>r.system_402.length||r.probe_402||r.causes.includes('balance')).length)
const links=computed(()=>linkBatchApprovals(error.value || loading.value ? null : value.value,props.outcomes))
const receipts=computed(()=>[...links.value.values()].flat())
const noSession=computed(()=>receipts.value.filter(a=>!a.has_session).length)
function stamp(t){
  const d=new Date(t*1000+28800000),iso=d.toISOString()
  return iso.slice(5,10)+' 周'+'日一二三四五六'[d.getUTCDay()]+' '+iso.slice(11,16)
}
const endLabel={expired:'到期',superseded:'被新会议替代',current:'预计到期'}
function receiptLabel(a){
  if(a.buys>0) return '有关联买入'
  if(a.outcome==='rejected') return '买入请求被拒'
  if(a.outcome==='mixed') return '无法单独核算'
  if(a.outcome==='order_only') return '有委托，未匹配成交'
  return '未见关联买入'
}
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
        <div v-if="totals.pending" class="split">
          <b class="warn">{{totals.pending}} 项未完成</b>
          <span v-for="g in breakdown.total" :key="g.kind">{{g.label}} {{g.entries.length}} 项</span>
        </div>
        <span v-else>{{totals.planned?'本期计划均已出结论。':'本期没有送审候选。'}}</span>
        <button class="toggle" :aria-expanded="expanded" @click="expanded=!expanded">{{expanded?'收起明细':'按日查看'}} {{expanded?'−':'＋'}}</button>
      </div>
      <div v-if="totals.approved && receipts.length" class="linked">
        <b>已核对 {{receipts.length}}/{{totals.approved}} 项批准</b>
        <span>有关联买入 {{receipts.filter(a=>a.buys>0).length}} 项</span>
        <span v-if="noSession" class="warn">{{noSession}} 项未覆盖常规交易时段</span>
      </div>
      <p v-if="totals.approved>receipts.length && !loading">有 {{totals.approved-receipts.length}} 项批准暂未匹配到复盘记录，不计作未成交。</p>
      <ul v-if="expanded">
        <li v-for="r in rows" :key="r.screen_id">
          <div class="date">{{label(r.day)}} <small>#{{r.screen_id}}</small></div>
          <div v-if="r.planned" class="counts">完成 {{r.completed}}/{{r.planned}}　通过 {{r.approved}} · 等条件 {{r.wait}} · 未通过 {{r.rejected}}</div>
          <div v-else class="counts">计划 0 项</div>
          <div :class="{warn:r.pending}">{{hint(r)}}</div>
          <div class="receipt" v-for="a in links.get(r.screen_id)" :key="a.id">
            <b>#{{a.id}} {{a.name || a.symbol}}</b>
            <span>{{stamp(a.finished_at)}} 通过 → {{stamp(a.end_at)}} {{endLabel[a.window]}}</span>
            <span v-if="!a.has_session" class="warn">未覆盖常规交易时段</span>
            <span>{{receiptLabel(a)}}</span>
          </div>
          <details v-if="r.pending">
            <summary>未完成 {{r.pending}} 项 · 查看代码</summary>
            <div class="symbols" v-for="g in breakdown.byId.get(r.screen_id)" :key="g.kind">
              <b>{{g.label}} {{g.entries.length}} 项</b>
              <span v-for="item in g.entries" :key="item.symbol">{{item.symbol}}<small v-if="item.run_id"> #{{item.run_id}}</small></span>
            </div>
          </details>
        </li>
      </ul>
      <p v-if="expanded && totals.pending">未完成不等于未通过。“未启动”指首轮因前一组出错而跳过，失败会议只核对本账户最近 50 条记录中的自动收盘会议。</p>
      <p v-if="signalDays">
        {{signalDays}} 个收盘时段出现 402（模型余额或额度不足）。同期系统记录涵盖全站 15:05–17:00 的调用，不能据此判定个股失败原因。
      </p>
      <p v-if="expanded && receipts.length">按本账户最近 20 次批准核对会议号和代码。时间为北京时间，按当前有效期和工作日估算，未扣节假日。</p>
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
.linked,.receipt{display:flex;align-items:center;flex-wrap:wrap;gap:4px 15px;background:var(--desk-field);padding:8px 10px;border-radius:6px;font-size:12px;line-height:1.55;overflow-wrap:anywhere;color:var(--desk-muted)}
.linked b,.receipt b{color:var(--desk-text)}
.receipt{grid-column:2/-1}
.split,.symbols{display:flex;gap:4px 14px;flex-wrap:wrap;align-items:baseline;line-height:1.55}
.split span{font-size:12px;color:var(--desk-muted)}
.symbols{margin-top:6px;padding:6px 10px;border-left:2px solid var(--desk-edge);background:var(--desk-field);border-radius:4px}
.symbols b{color:var(--desk-muted)}
.symbols span{font-variant-numeric:tabular-nums;white-space:nowrap}
@media(max-width:790px){
  .summary{grid-template-columns:1fr auto;gap:13px}
  .toggle{margin-left:auto}
  .split{gap:4px 10px}
  .dist{grid-row:2;grid-column:1/-1}
  .rail{margin-bottom:7px}
  .score:last-child{text-align:right}
  .batches li{grid-template-columns:1fr;gap:5px}
  .batches details,.receipt{grid-column:1}
  .receipt b{width:100%}
}
</style>
