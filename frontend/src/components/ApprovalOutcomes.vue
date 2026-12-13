<script setup>
import {computed,ref,watch,onBeforeUnmount} from 'vue'
import {liveApi,denialLabels} from '../live-api.js'
import {createReadResource} from '../resource.js'
const props=defineProps({account:{type:String,required:true},snapshot:Object})
const {value,loading,error,load,cancel}=createReadResource()
const expanded=ref(false)
const paper=computed(()=>props.account==='paper')
const items=computed(()=>value.value?.items || [])
const closed=computed(()=>items.value.filter(r=>r.outcome==='closed'))
const net=computed(()=>closed.value.reduce((n,r)=>n+Math.round(r.net_pnl*100),0)/100)
const money=x=>x.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})
const signed=x=>(x>0?'+':'')+money(x)
const stamp=t=>new Date(t*1000+28800000).toISOString().slice(5,16).replace('T',' ')
const labels={closed:'已平仓',open:'尚未平仓',mixed:'无法单独核算',recorded:'已回填买入',order_only:'有委托记录，未匹配成交',rejected:'买入请求被拒',unlinked:'未见关联买入'}
const windows={expired:'已到期',superseded:'被新会议替代',current:'未到期'}
function detail(r){
  const t=r.trace
  if(!t) return t===null?'记录过多，未汇总决策':''
  if(!t.decisions) return r.has_session?'这段时间没有已保存的决策':''
  const lines=['全系统 '+t.decisions+' 条决策']
  if(t.holds+t.unscoped_holds){
    lines.push('同股观望 '+(t.holds+t.unscoped_holds)+' 次（最近 #'+t.last_hold+'）')
    if(t.unscoped_holds) lines.push(t.unscoped_holds+' 次未指定账户')
  }
  if(t.requests){
    lines.push('同股买入请求 '+t.requests+' 条')
    if(t.denied){
      const sources=t.denial_sources || {unknown:t.denied}
      const reasons=Object.entries(denialLabels).filter(([k])=>sources[k])
        .map(([k,label])=>label+' '+sources[k]).join('、')
      lines.push('被拒 '+t.denied+' 条（'+reasons+'）')
    }
    if(t.reviewing) lines.push('转交审核 '+t.reviewing+' 条')
  }else if(!t.incomplete && !r.buys && !r.rejections && r.outcome==='unlinked'){
    lines.push('未见本账户对该股发起买入')
  }
  if(t.incomplete) lines.push(t.incomplete+' 条记录不完整')
  return lines.join(' · ')
}
function refresh(){return load(s=>liveApi.outcomes(props.account,s))}
watch(()=>props.snapshot,refresh,{immediate:true})
onBeforeUnmount(cancel)
</script>
<template>
  <slot name="before" :outcomes="error || loading ? null : value"/>
  <section class="panel follow" aria-label="批准后复盘">
    <header><h2>批准后复盘</h2><small>{{paper?'模拟盘':'实盘回填'}} · 最近 20 次批准</small></header>
    <p v-if="error" class="warn" role="status">暂时无法核对成交，{{value?'下方为上次记录。':'未按零计算。'}} <button @click="refresh" :disabled="loading">重新读取</button></p>
    <p v-else-if="!value && loading">正在核对会议和成交…</p>
    <p v-else-if="!items.length">本账户尚无已完成的批准记录。</p>
    <template v-if="items.length">
      <div class="figures">
        <div>批准会议<b>{{items.length}}</b></div>
        <div>有关联买入<b>{{items.filter(r=>r.buys>0).length}}</b></div>
        <div v-if="paper">可核算平仓<b>{{closed.length}}</b></div>
        <div v-if="paper">平仓净盈亏（元）<b :class="{gain:net>0,loss:net<0}">{{closed.length?signed(net):'—'}}</b></div>
      </div>
      <ul>
        <li v-for="r in (expanded?items:items.slice(0,3))" :key="r.id">
          <div><span class="number">#{{r.id}}</span> {{r.name || r.symbol}}</div>
          <div class="period">{{stamp(r.finished_at)}} → {{stamp(r.end_at)}} <span>{{windows[r.window]}}</span></div>
          <div><span v-if="!r.has_session" class="warn">未覆盖常规交易时段 · </span>{{labels[r.outcome]}}
            <template v-if="r.outcome==='closed'"><b :class="{gain:r.net_pnl>0,loss:r.net_pnl<0}">{{signed(r.net_pnl)}} 元</b><small>含费用 {{money(r.fees)}} 元</small></template>
          </div>
          <div v-if="detail(r)" class="trace">{{detail(r)}}</div>
        </li>
      </ul>
      <button v-if="items.length>3" :aria-expanded="expanded" @click="expanded=!expanded">{{expanded?'收起':'展开全部 '+items.length+' 场'}}</button>
      <p>总决策数不代表逐只评估。观望按同股动作、买入按本账户同股回执统计，各项按决策去重。<template v-if="items.some(r=>r.trace?.denied)">被拒来源取自系统回执，不代表委员会否决；同条决策有缺失来源时归为不明。</template></p>
      <p>按当前 {{value.hours}} 小时规则回看（北京时间），新会议可提前终止旧记录。常规时段按工作日估算，未扣节假日，不代表交易许可。</p>
      <p>{{paper?'只统计能明确关联到单次批准且已全部卖出的模拟持仓，扣除买卖费用。未成交、混合持仓不按零盈亏计算。':'仅核对本账户的订单与成交回填，不推算实盘收益。'}}</p>
    </template>
  </section>
</template>
<style scoped>
.follow{padding:18px clamp(12px,2vw,22px);font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.follow header,.figures{display:flex;gap:10px 16px;align-items:baseline;flex-wrap:wrap}
.follow h2{margin:0;font-size:17px}
.follow small,.follow p,.figures,.period{font-size:12px;color:var(--desk-muted)}
.figures{margin:16px 0;display:grid;grid-template-columns:repeat(auto-fit,minmax(136px,1fr))}
.figures b{display:block;color:var(--desk-text);font-size:21px;margin-top:3px}
.follow ul{list-style:none;margin:0 0 12px;padding:0}
.follow li{border-top:1px solid var(--desk-edge);padding:11px 0;display:grid;grid-template-columns:minmax(128px,1fr) 2fr 2fr;align-items:center;gap:6px 14px;font-size:13px}
.trace{grid-column:1/-1;font-size:12px;line-height:1.6;color:var(--desk-muted);padding:5px 9px;background:var(--desk-field);border-radius:5px}
.follow li b,.follow li small,.period span{margin-left:8px}
.follow p{margin:5px 0;line-height:1.55}
.follow .warn{color:#ffd088}.follow .gain{color:#ff8896}.follow .loss{color:#46dfb3}
.number,.follow button{color:var(--desk-accent)}.number{margin-right:5px}
.follow button{cursor:pointer;border:1px solid var(--desk-edge);border-radius:6px;background:var(--desk-field);padding:6px 10px}
@media(max-width:820px){.follow li{grid-template-columns:1fr}.figures{grid-template-columns:repeat(2,minmax(0,1fr))}.figures b{font-size:18px}}
</style>
