<script setup>
import {computed,ref} from 'vue'

const props=defineProps({data:{type:Object,required:true},account:{type:String,required:true},stale:Boolean})
const paper=computed(()=>props.account==='paper')
const snap=computed(()=>props.data.snapshot)
const auto=computed(()=>props.data.auto)
const sys=computed(()=>props.data.system)
const num=v=>v==null || typeof v==='boolean' || (typeof v==='string' && !v.trim()) || !Number.isFinite(Number(v)) ? null : Number(v)
const fmt=(v,d=2,sign=false)=>{
  const n=num(v)
  return n===null?'—':(sign && n>0?'+':'')+n.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d})
}
const pct=v=>num(v)===null?'—':fmt(v,2,true)+'%'
const direction=v=>num(v)>0?'ck-up':num(v)<0?'ck-down':''
const quotes=computed(()=>(Array.isArray(props.data.indexes)?props.data.indexes:[]).filter(x=>x && (x.name || x.symbol) && (num(x.price)!==null || num(x.pct)!==null)))
const paused=ref(false)
const pilot=computed(()=>{
  const a=auto.value,s=sys.value
  const session=a.phase_note || s.session || '服务器未返回交易时段'
  const mode=(label,sub,tag,tone='idle')=>({label,sub,tag,tone})
  if(!paper.value) return mode('只读','仅展示实盘记录','实盘 · 不执行交易','readonly')
  if(!Array.isArray(a.ai_accounts)) return mode('待确认','未收到授权状态','自动驾驶 · 未知','unknown')
  if(!a.ai_accounts.includes('paper')) return mode('已暂停','模拟盘未授权','自动驾驶 · 已暂停','off')
  if(a.llm_enabled===false) return mode('未接模型','内置模型未开启','自动决策 · 未启用','off')
  if(a.llm_enabled!==true) return mode('待确认','未收到模型状态','自动驾驶 · 未知','unknown')
  if(s.monitor==='未运行') return mode('未启动','监控进程未运行','监控 · 未运行','off')
  if(s.last_error) return mode('异常','监控最近一轮报错','监控 · 待检查','warn')
  const routine=a.steps?.find(x=>x?.name==='AI 巡检决策')
  const scheduled=routine?.when && routine.when!=='未开启定时'
  const tag=routine?.when==='未开启定时'?'定时巡检 · 关闭':(scheduled && Number(s.started_at)>0?'自动驾驶 · 开':'模拟盘 · 已授权')
  if(typeof a.market_open!=='boolean') return mode('待确认','未收到市场时段',tag,'unknown')
  if(a.market_open) return mode('盘中',s.session || '交易时段',tag,'active')
  return mode('待命',session,tag)
})
</script>

<template>
  <div class="ck-flight" :class="{'ck-live':!paper}">
    <section class="ck-market" aria-label="市场指数快照">
      <span class="ck-market-label"><i aria-hidden="true"></i>市场指数</span>
      <div v-if="quotes.length" class="ck-market-view" tabindex="0" aria-label="指数行情，可横向浏览">
        <div class="ck-track" :class="{'ck-moving':quotes.length>=4,'ck-stilled':paused}">
          <div v-for="k in (quotes.length>=4?2:1)" :key="k" class="ck-market-copy" :aria-hidden="k===2?'true':undefined">
            <span v-for="(q,i) in quotes" :key="q.symbol || i" class="ck-quote">
              <span>{{q.name || q.symbol}}</span><b :class="direction(q.pct)">{{fmt(q.price)}} <span>{{pct(q.pct)}}</span></b>
              <i aria-hidden="true">◆</i>
            </span>
          </div>
        </div>
      </div>
      <span v-else class="ck-noquotes">暂无可用指数行情</span>
      <button v-if="quotes.length>=4" class="ck-pause" type="button" :aria-label="paused?'继续滚动指数':'暂停滚动指数'" :title="paused?'继续滚动指数':'暂停滚动指数'" @click="paused=!paused">{{paused?'▷':'Ⅱ'}}</button>
    </section>

    <section class="ck-hero" :aria-label="paper?'模拟账户驾驶舱':'实盘账户只读概览'">
      <div class="ck-corner" aria-hidden="true"></div>
      <div class="ck-orb" :class="'ck-orb-'+pilot.tone">
        <span class="ck-outer" aria-hidden="true"></span><span class="ck-middle" aria-hidden="true"></span><span class="ck-inner" aria-hidden="true"></span>
        <div class="ck-orb-label"><b>{{pilot.label}}</b><small>{{pilot.sub}}</small></div>
      </div>
      <div class="ck-assets">
        <p class="ck-overline">{{paper?'模拟盘总资产 · 虚拟资金':'实盘账面总资产 · 只读'}}</p>
        <strong class="ck-equity">{{fmt(snap.equity)}}</strong>
        <dl class="ck-pnl">
          <div><dt>累计</dt><dd :class="direction(snap.total_pnl)">{{fmt(snap.total_pnl,2,true)}} <span>({{pct(snap.total_pnl_pct)}})</span></dd></div>
          <div><dt>今日</dt><dd :class="direction(snap.day_pnl)">{{fmt(snap.day_pnl,2,true)}} <span>({{pct(snap.day_pnl_pct)}})</span></dd></div>
        </dl>
        <div class="ck-funds"><span>可用 {{fmt(snap.cash)}}</span><i></i><span>持仓 {{fmt(snap.market_value)}}</span><i></i><span>{{snap.positions.length}} 只股票</span></div>
      </div>
      <div class="ck-telemetry">
        <dl class="ck-stats">
          <div title="全服务今日决策记录，不按账户拆分"><dd>{{fmt(auto.today.decisions,0)}}</dd><dt>全局 AI 巡检</dt></div>
          <div><dd>{{fmt(auto.today.committee,0)}}<small>/{{fmt(auto.today.approved,0)}}</small></dd><dt>委员会 / 通过</dt></div>
          <div><dd>{{fmt(snap.today_trades,0)}}</dd><dt>今日成交</dt></div>
        </dl>
        <div class="ck-flag" :data-tone="pilot.tone"><i aria-hidden="true"></i>{{pilot.tag}}</div>
      </div>
      <p class="ck-foot"><span>▸ {{paper?'模拟账户':'实盘账户'}} / {{sys.session || '时段未知'}}</span><span>{{stale?'上次成功读取':'服务器快照'}} {{sys.now || '—'}}</span></p>
    </section>
  </div>
</template>

<style scoped src="./cockpit-hero.css"></style>
