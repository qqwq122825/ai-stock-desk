<script setup>
import {computed, onBeforeUnmount, onMounted, ref} from 'vue'
import LiveWorkspace from './components/LiveWorkspace.vue'
import MarketView from './components/MarketView.vue'
import LiveUsage from './components/LiveUsage.vue'
import './base.css'
import './live.css'
const pages=[['home','总览','查看服务器记录的资产和自动流程。'],['screen','今日选股','按原始排名展示当前账户最近一期结果。'],['market','行情','自选列表由两个账户共用。切换股票或周期时读取快照，不下单、不发起审核。'],['reviews','投研委员会','查看各股票最近一次会议及其历史意见。'],['holdings','持仓成交','核对当前账户的持仓、盈亏和最近成交。'],['usage','模型用量','查看整套服务最近 24 小时已记录的模型调用，不按模拟盘或实盘拆分。']]
function route(){
  const [a,p,symbol='']=location.hash.slice(1).split('/')
  return {symbol,account:a==='live'?'live':'paper',page:pages.some(([v])=>p===v)?p:'home'}
}
const here=ref(route())
const meta=computed(()=>pages.find(([id])=>id===here.value.page))
function sync(){here.value=route();closeMenu();document.title=meta.value[1]+' · '+(here.value.page==='usage'?'服务':here.value.account==='live'?'实盘':'模拟盘')+'研究台'}
const tools=computed(()=>[
  ['watch','管理自选与旧版行情'],['feed','AI 动态'],['ai','决策日志'],['screen','手动选股'],['committee','发起审核'],
  ...(here.value.account==='live'?[['orders','实盘订单确认'],['ledger','持仓对账']]:[['book','持仓计划与复盘']]),
  ['rules','规则预警'],['strategies','策略库'],['backtest','历史回测'],['settings','系统设置']
])
const menu=ref(null)
function closeOutside(event){if(menu.value && !menu.value.contains(event.target))menu.value.open=false}
function closeMenu(){if(menu.value)menu.value.open=false}
async function logout(){
  const response=await fetch('/api/logout',{method:'POST'})
  if(response.ok) location.replace('/login')
  else window.alert('退出失败，请重试')
}
onMounted(()=>{sync();window.addEventListener('hashchange',sync);document.addEventListener('click',closeOutside)})
onBeforeUnmount(()=>{window.removeEventListener('hashchange',sync);document.removeEventListener('click',closeOutside)})
</script>
<template>
  <div class="live-shell" :data-page="here.page" :data-surface="here.page==='usage'?'service':here.account">
    <header class="desk-head">
      <div class="desk-bar">
        <div class="desk-brand">
          <span class="desk-mark" aria-hidden="true"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#08243a" stroke-width="2.2"><path d="M3 17l6-7 5 4 7-9M14 5h7v7"/></svg></span>
          <div><b>量化工作台</b><small>{{here.page==='usage'?'服务总览 · 只读':here.account==='paper'?'模拟盘 · 虚拟资金':'实盘记录 · 只读'}}</small></div>
        </div>
        <nav class="live-nav" aria-label="研究台导航">
          <a v-for="[id,label] of pages" :key="id" :href="'#'+here.account+'/'+id" :aria-current="here.page===id?'page':null">{{label}}</a>
        </nav>
        <div class="desk-controls">
          <nav v-if="here.page!=='usage'" class="account-switch" aria-label="选择账户">
            <a v-for="[k,label] of [['paper','模拟盘'],['live','实盘 · 只读']]" :key="k" :href="'#'+k+'/'+here.page" :aria-current="here.account===k?'true':null"><i :class="'account-icon icon-'+k" aria-hidden="true"></i>{{label}}</a>
          </nav>
          <span v-else class="desk-tag">全服务统计</span>
          <details ref="menu" class="tools" @keydown.esc="closeMenu">
            <summary class="desk-tool">工具 ▾</summary>
            <div class="tool-list">
              <a v-for="[id,label] of tools" :key="id" :href="'/?tools='+here.account+'#'+id">{{label}}</a>
              <button type="button" @click="logout">退出登录</button>
            </div>
          </details>
        </div>
      </div>
    </header>
    <main class="live-desk">
      <h1 v-if="here.page==='home'" class="sr-only">驾驶舱</h1>
      <div v-else class="desk-heading">
        <p class="desk-kicker">股票研究台 <span>/</span> {{here.page==='usage'?'整套服务':here.account==='paper'?'模拟账户':'实盘只读'}}</p>
        <h1>{{meta[1]}}</h1><p class="desk-intro">{{meta[2]}}</p>
      </div>
      <LiveUsage v-if="here.page==='usage'"/>
      <MarketView v-else-if="here.page==='market'" :key="here.account" :account="here.account" :symbol="here.symbol"/>
      <LiveWorkspace v-else :key="here.account+'/'+here.page" :page="here.page" :account="here.account"/>
      <footer><span>数据来自当前服务器 · {{here.page==='usage'?'仅查用量，不调用模型':here.account==='paper'?'虚拟资金，本页不执行下单操作':'仅展示实盘记录，本页不能下单或发起审核'}}</span><a class="link" :href="'/?tools='+here.account+'#settings'">系统设置</a></footer>
    </main>
  </div>
</template>
