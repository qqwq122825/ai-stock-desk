<script setup>
import {computed,ref,watch} from 'vue'
import {paperFills} from '../paper-fills.js'
import {isSymbol} from '../market.js'
const props=defineProps({trades:{type:Array,required:true}})
const data=computed(()=>paperFills(props.trades))
const selected=ref('')
const shown=computed(()=>data.value?.rows.filter(r=>!selected.value||r.kind===selected.value)??[])
watch(data,d=>{if(!d?.groups.some(g=>g.kind===selected.value && g.count))selected.value=''})
const fmt=(n,max=2)=>Number.isFinite(n)?n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:max}):'—'
</script>
<template>
  <section aria-label="模拟盘成交来源" class="paper-fills">
    <h3 class="table-title">最近成交 <small>仅统计本页模拟成交，按来源筛选</small></h3>
    <p v-if="!data" class="notice error" role="alert">成交编号缺失或重复，暂不汇总，请刷新核对。</p>
    <p v-else-if="!data.rows.length" class="notice">当前账户没有成交记录。</p>
    <template v-else>
      <div class="choices" role="group" aria-label="成交来源筛选">
        <button type="button" :aria-pressed="!selected" @click="selected=''">全部 <b>{{data.rows.length}}</b></button>
        <button v-for="g in data.groups" :key="g.kind" type="button" :disabled="!g.count"
          :aria-pressed="selected===g.kind" @click="selected=g.kind">{{g.label}} <b>{{g.count}}</b></button>
      </div>
      <ul aria-label="模拟盘成交明细">
        <li v-for="{t,kind,label,decision,realized} in shown" :key="t.id" class="paper-fill">
          <div class="stock"><div><strong>{{t.name||t.symbol}}</strong>
            <a v-if="isSymbol(t.symbol)" class="link quote-link" :href="'#paper/market/'+t.symbol" :aria-label="'查看 '+(t.name||t.symbol)+' 行情'">行情</a></div>
            <small>{{t.symbol}} · {{t.ts_str||'时间未知'}}</small></div>
          <div class="source"><b>{{label}}</b>
            <small v-if="decision">决策 #{{decision}}</small>
            <small v-else-if="kind==='unknown' && t.source==='ai' && (t.side==='buy'||t.side==='sell')">缺少有效决策号</small>
            <small v-else>成交 #{{t.id}}</small></div>
          <div class="quantity"><strong>{{t.side==='buy'?'买入':t.side==='sell'?'卖出':'方向未知'}} {{t.shares}} 股</strong><small>成交价 {{fmt(t.price,3)}}</small></div>
          <div class="cost"><span v-if="t.side==='sell'">已实现盈亏 <b :class="{gain:realized>0,loss:realized<0}">{{realized>0?'+':''}}{{fmt(realized)}}</b></span>
            <span v-else>成交额 {{fmt(t.amount)}}</span><small>费用 {{fmt(t.fee)}}</small></div>
          <details v-if="typeof t.note==='string' && t.note.trim()"><summary>成交说明</summary><p>{{t.note}}</p></details>
        </li>
      </ul>
    </template>
  </section>
</template>
<style scoped>
.paper-fills{font-variant-numeric:tabular-nums}
.paper-fills small{font-weight:400;font-size:12px;color:var(--desk-muted)}
h3 small{margin-left:6px}
.choices{display:flex;gap:7px;flex-wrap:wrap;margin:12px 18px 16px}
.choices button{font-size:13px;min-height:36px;padding:6px 11px;color:var(--desk-text);background:#0b172a;border:1px solid var(--desk-edge);border-radius:8px}
.choices b{padding-left:5px;color:var(--desk-accent)}
.choices [aria-pressed=true]{border-color:var(--desk-accent);background:#123547}
.choices :disabled,.choices :disabled b{cursor:default;color:var(--desk-muted)}
ul{list-style:none;margin:0;padding:0}
.paper-fill{display:grid;grid-template-columns:1.65fr 1fr 1fr 1fr;gap:7px 14px;padding:14px 18px;border-top:1px solid var(--desk-edge);font-size:14px;overflow-wrap:anywhere;align-items:center}
.paper-fill small{display:block;margin-top:3px}
.source b{color:var(--desk-accent)}
.quantity,.cost{text-align:right}
.gain{color:#fd8895}.loss{color:#40dab0}
details{grid-column:1/-1;font-size:13px}
summary{cursor:pointer;width:fit-content;color:#adc6e8;padding:3px 0}
details p{background:#0c192c;padding:10px 12px;margin:5px 0;white-space:pre-wrap}
@media(max-width:740px){
  .choices{margin-inline:12px}
  .paper-fill{grid-template-columns:1.5fr 1fr;padding:12px;gap:10px 5px}
  .source{text-align:right}.quantity{text-align:left}
}
</style>
