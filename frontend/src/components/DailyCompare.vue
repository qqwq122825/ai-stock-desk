<script setup>
import {ref,computed,onBeforeUnmount} from 'vue'
import {liveApi} from '../live-api.js'
import {createReadResource} from '../resource.js'
import {strategies,windows} from '../daily-compare.js'

const props=defineProps({symbol:{type:String,required:true},bars:{type:Array,required:true}})
const emit=defineEmits(['locate'])
const {value:report,error,loading,load,cancel}=createReadResource()
const expanded=ref(false),days=ref(120),choice=ref('ma_cross')
const selected=computed(()=>report.value?.rows.find(r=>r.strategy===choice.value))
const fills=computed(()=>selected.value?.trade_log.slice().reverse().map(t=>({
  ...t,index:props.bars.findIndex(b=>b.t===t.date)
}))||[])
const explanation=computed(()=>{
  const r=selected.value
  if(!r)return ''
  if(!r.trades)return r.holding_at_end?'还未卖出，净收益来自持仓浮动和买入费用。':'区间内没有成交。'
  return [r.trades===1?'只平仓 1 次，胜率仅反映这一笔。':'',r.holding_at_end?'净收益含期末持仓的浮动盈亏。':''].join('')
})
function run(n){
  days.value=n
  return load(signal=>liveApi.compareDaily(props.symbol,n,signal),{clear:true})
}
function toggle(){
  expanded.value=!expanded.value
  if(!expanded.value)cancel()
  else if(!report.value)run(days.value)
}
function locate(index){
  expanded.value=false
  emit('locate',index)
}
const pct=v=>(v>0?'+':'')+v.toFixed(2)+'%'
const relative=v=>(v>0?'+':'')+v.toFixed(2)
const tone=v=>v>0?'ck-up':v<0?'ck-down':''
onBeforeUnmount(cancel)
</script>
<template>
  <section class="compare" aria-label="日线策略对比">
    <div class="heading">
      <button class="toggle" :aria-expanded="expanded" @click="toggle">策略对比 <span>{{expanded?'收起 ↑':'展开 ↓'}}</span></button>
      <small v-if="!expanded">均线 · MACD · KDJ · 多指标共振</small>
      <div v-else class="windows">
        <button v-for="n of windows" :key="n" :aria-pressed="days===n" :disabled="days===n" @click="run(n)">{{n}} 日</button>
      </div>
    </div>
    <template v-if="expanded">
      <p v-if="loading" role="status">正在用同一批日线回测四种策略…</p>
      <p v-else-if="error" role="alert">{{error}} <button @click="run(days)">重试</button></p>
      <p v-else-if="report?.state==='insufficient'" role="status">历史日线不足，预热 60 根后至少需要 2 根已收盘日线。</p>
      <template v-else-if="selected">
        <div class="interval" role="status">
          <span>{{report.start}} 至 {{report.end}} · {{report.days<days?'仅有 ':''}}{{report.days}} 根日线</span>
          <span>买入持有 <b :class="tone(report.buy_hold_pct)">{{pct(report.buy_hold_pct)}}</b></span>
        </div>
        <div class="columns" aria-hidden="true"><span>策略</span><span>净收益</span><span>较持有</span><span>最大回撤</span><span>平仓</span></div>
        <button v-for="r in report.rows" :key="r.strategy" class="columns result" :aria-pressed="choice===r.strategy"
          :aria-label="strategies[r.strategy]+'，净收益 '+pct(r.return_pct)+'，较持有 '+relative(r.excess_pct)+' 个百分点，最大回撤 '+pct(r.max_drawdown_pct)+'，平仓 '+r.trades+' 次'"
          @click="choice=r.strategy">
          <strong>{{strategies[r.strategy]}}</strong>
          <b :class="tone(r.return_pct)">{{pct(r.return_pct)}}</b>
          <span :class="tone(r.excess_pct)">{{relative(r.excess_pct)}}</span>
          <span>{{pct(r.max_drawdown_pct)}}</span><span>{{r.trades}}</span>
        </button>
        <div class="detail-line">
          <strong>{{strategies[choice]}}</strong>
          <span>{{selected.holding_at_end?'期末持仓':'期末空仓'}}</span>
          <span>{{selected.trades?'胜率 '+selected.win_rate_pct.toFixed(1)+'%':'无平仓样本'}}</span>
          <span>费用 ¥{{selected.fees.toFixed(2)}}</span>
          <span>卖出受阻 {{selected.blocked_sells}} 次</span>
        </div>
        <p v-if="explanation" class="explanation">{{explanation}}</p>
        <p v-if="selected.pending_exit" class="pending">期末待卖 · {{selected.pending_exit.signal_date}} {{selected.pending_exit.why}} · {{selected.pending_exit.blocked_opens?'已受阻 '+selected.pending_exit.blocked_opens+' 次':'尚未到下一开盘'}}</p>
        <div v-if="fills.length" class="fills" tabindex="0" aria-label="最近回测成交，最多 20 笔">
          <article v-for="t in fills" :key="t.date">
            <div><time>{{t.date}}</time> · {{t.side==='buy'?'买入':'卖出'}} {{t.shares}} 股 × {{t.price}}
              <b v-if="t.side==='sell'" :class="tone(t.pnl)">盈亏 ¥{{t.pnl.toFixed(2)}}</b>
              <small>{{t.why}}<template v-if="t.blocked_opens"> · {{t.signal_date}} 发出，受阻 {{t.blocked_opens}} 次后成交</template></small>
            </div>
            <button v-if="t.index>=0" class="locate" :aria-label="'定位成交日 '+t.date" @click="locate(t.index)">看当日 K 线</button>
          </article>
        </div>
        <small>较持有＝净收益率减买入持有涨跌幅（百分点）。点选策略查看最近 20 笔。按最新已收盘日线独立回测，不随光标变化。默认参数、初始 1 万元、按 95% 资金整手买入，含费用；买入持有为未扣费的价格涨跌。涨跌停为估算，未平仓按收盘计值。仅供回看，不改变 AI 或下单。</small>
      </template>
    </template>
  </section>
</template>
<style scoped>
.compare{margin:0 0 12px;padding:10px 12px;background:var(--desk-bg);border:1px solid var(--desk-edge);border-radius:10px;container-type:inline-size;overflow-wrap:anywhere}
.heading,.interval,.detail-line,article,.windows{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap}
.heading,.interval,article{justify-content:space-between}
.compare button{font:inherit;font-size:12px;color:var(--desk-text);padding:4px 8px;background:none;border:1px solid var(--desk-edge);border-radius:6px}
.compare .toggle{padding:3px 0;font-size:14px;font-weight:650;border:none}
.toggle span,.detail-line strong,.compare .locate,.result[aria-pressed=true] strong{color:var(--desk-accent)}
.toggle span{font-size:12px;margin-left:5px;font-weight:400}
.compare small,.compare p,.columns,.interval{font-size:12px;color:var(--desk-muted)}
.compare .explanation{margin:6px 0;color:var(--desk-text)}
.compare .pending,.compare [role=alert]{color:#ffcf88}
.windows{gap:4px}
.interval,.detail-line{margin:10px 0}
.columns{display:grid;grid-template-columns:1.25fr 1fr 1fr 1fr .52fr;align-items:center;gap:4px;text-align:right;width:100%;padding:5px 9px}
.columns>:first-child{text-align:left}
.compare .result{padding:8px;border-color:transparent;font-size:13px;margin-bottom:2px}
.compare button[aria-pressed=true]{border-color:var(--desk-accent);background:var(--desk-field)}
.detail-line{font-size:12px}
.fills{max-height:147px;overflow:auto;scrollbar-width:thin;margin-bottom:10px}
article{border-top:1px solid var(--desk-edge);font-size:12px;padding:8px 0}
article div{flex:1 1 190px}
article small{display:block;margin-top:3px}
@container(max-width:490px){
  .columns,.compare .result{grid-template-columns:1.05fr 1.12fr 1.12fr 1.12fr .51fr;gap:3px;font-size:11px;padding:7px 3px}
  .columns strong{font-size:12px}
  .compare .toggle{font-size:13px}
  .windows button{padding-inline:6px}
}
</style>
