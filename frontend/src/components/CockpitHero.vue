<script setup>
import {computed} from 'vue'
import {closeProgress,pilotStatus} from '../performance.js'
import PaperBrief from './PaperBrief.vue'
import EquityChart from './EquityChart.vue'
const props=defineProps({data:{type:Object,required:true},account:{type:String,required:true},stale:Boolean})
const paper=computed(()=>props.account==='paper')
const snap=computed(()=>props.data.snapshot)
const auto=computed(()=>props.data.auto)
const sys=computed(()=>props.data.system)
const review=computed(()=>closeProgress(auto.value.recovery,props.account,props.stale))
const status=computed(()=>pilotStatus(auto.value,sys.value,props.account,props.stale))
const weight=computed(()=>snap.value.equity>0 && Number.isFinite(snap.value.market_value)?100*snap.value.market_value/snap.value.equity:null)
const fmt=(n,d=2,sign=false)=>Number.isFinite(n)?(sign&&n>0?'+':'')+n.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d}):'—'
const pct=n=>Number.isFinite(n)?fmt(n,2,true)+'%':'—'
const direction=n=>n>0?'ck-up':n<0?'ck-down':''
const faults=computed(()=>auto.value.steps.filter(x=>['error','retry'].includes(x.state)||/失败|未完成|中断/.test(x.note||'')))
const issues=computed(()=>Object.values(sys.value.operations||{}).filter(x=>x?.ok===false && x.message))
</script>
<template>
  <div class="ck-flight">
    <section class="indices" aria-label="市场指数快照" tabindex="0">
      <div v-for="q in data.indexes" :key="q.symbol||q.name" class="ck-quote">
        {{q.name}} <b>{{fmt(q.price)}}</b> <span :class="direction(q.pct)">{{pct(q.pct)}}</span>
      </div>
      <span v-if="!data.indexes.length">暂无可用指数行情</span>
    </section>
    <div v-if="stale || faults.length || issues.length || sys.last_error || sys.pending>0" class="alerts" role="status">
      <span v-if="stale">读取失败，以下为上次快照</span>
      <a v-if="sys.pending>0" href="/?tools=live#orders">实盘待确认 {{sys.pending}} 笔 →</a>
      <a v-if="sys.last_error" :href="'/?tools='+account+'#settings'">监控发生错误，检查设置 →</a>
      <span v-for="x in issues" :key="x.message">{{x.message}}</span>
      <a v-for="x in faults" :key="x.name" :href="'#'+account+'/reviews'">{{x.name}} · {{x.note || '请检查运行记录'}} →</a>
    </div>
    <section class="overview" :aria-label="paper?'模拟账户概览':'实盘只读概览'">
      <div class="balance">
        <small>{{paper?'模拟盘总资产':'实盘账面资产'}}（元）</small><strong class="ck-equity">{{fmt(snap.equity)}}</strong>
        <small>{{stale?'上次读取':'快照'}} · {{sys.now}}</small>
      </div>
      <div class="ck-pnl">
        <div v-for="[name,amount,rate] in [['今日盈亏',snap.day_pnl,snap.day_pnl_pct],['累计盈亏',snap.total_pnl,snap.total_pnl_pct]]" :key="name">
          <small>{{name}}</small><b :class="direction(amount)">{{fmt(amount,2,true)}}</b><span :class="direction(rate)">{{pct(rate)}}</span>
        </div>
      </div>
      <div class="allocation">
        <div><small>仓位 · {{snap.positions.length}} 只</small><b>{{weight==null?'—':fmt(weight,1)+'%'}}</b></div>
        <div v-if="weight!=null" class="meter"><i :style="{width:Math.min(100,Math.max(0,weight))+'%'}"></i></div>
        <div><small>持仓市值</small>{{fmt(snap.market_value)}}</div>
        <div><small>可用资金</small>{{fmt(snap.cash)}}</div>
      </div>
    </section>
    <PaperBrief v-if="paper" :auto="auto" :system="sys" :stale="stale"/>
    <section v-if="review" class="batch" aria-label="收盘审核进度">
      <div>
        <strong>{{review.title}}</strong>
        <span>{{review.detail}}</span>
        <small v-if="review.hint">{{review.hint}}</small>
      </div>
      <a :href="'#'+account+'/screen'">查看候选 →</a>
    </section>
    <div class="analysis">
      <EquityChart :key="account" :account="account"/>
      <section class="panel activity">
        <div class="between"><h2>今日运行</h2><span class="ck-flag">{{status}}</span></div>
        <p>{{sys.session||'时段未知'}} · {{auto.steps.find(x=>x.name==='AI 巡检决策')?.when||'无巡检计划信息'}}</p>
        <div class="counts">
          <a :href="'/?tools='+account+'#feed'">全局决策<b>{{fmt(auto.today.decisions,0)}}</b></a>
          <a :href="'#'+account+'/reviews'">会议 / 通过<b>{{fmt(auto.today.committee,0)}} / {{fmt(auto.today.approved,0)}}</b></a>
          <a :href="'#'+account+'/holdings'">本盘成交<b>{{fmt(snap.today_trades,0)}}</b></a>
        </div>
        <div class="between"><h2>当前持仓</h2><a :href="'#'+account+'/holdings'">成交明细 →</a></div>
        <div v-for="p in snap.positions" :key="p.symbol" class="position">
          <b>{{p.name||p.symbol}}</b><small>{{fmt(p.shares,0)}} 股</small><span :class="direction(p.pnl)">{{fmt(p.pnl,2,true)}} · {{pct(p.pnl_pct)}}</span>
        </div>
        <p v-if="!snap.positions.length">当前空仓，暂无持仓盈亏。</p>
        <div class="shortcuts"><a :href="'#'+account+'/screen'">查看候选</a><a :href="'/?tools='+account+'#feed'">决策记录</a><a :href="'/?tools='+account+'#'+(paper?'book':'ledger')">{{paper?'战绩复盘':'持仓对账'}}</a></div>
      </section>
    </div>
  </div>
</template>
<style scoped src="./cockpit-hero.css"></style>
