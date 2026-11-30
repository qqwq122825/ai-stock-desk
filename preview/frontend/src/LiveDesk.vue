<script setup>
import {computed, onBeforeUnmount, onMounted, ref} from 'vue'
import LiveWorkspace from './components/LiveWorkspace.vue'
import LiveUsage from './components/LiveUsage.vue'
import './live.css'
const pages=[['home','驾驶舱','查看服务器记录的资产和自动流程。'],['screen','今日选股','按原始排名展示当前账户最近一期结果。'],['reviews','投研委员会','查看各股票最近一次会议及其历史意见。'],['holdings','持仓成交','核对当前账户的持仓、盈亏和最近成交。'],['usage','模型用量','查看整套服务最近 24 小时已记录的模型调用，不按模拟盘或实盘拆分。']]
function route(){
  const [a,p]=location.hash.slice(1).split('/')
  return {account:a==='live'?'live':'paper',page:pages.some(([v])=>p===v)?p:'home'}
}
const here=ref(route())
const meta=computed(()=>pages.find(([id])=>id===here.value.page))
function sync(){here.value=route();document.title=meta.value[1]+' · '+(here.value.page==='usage'?'服务':here.value.account==='live'?'实盘':'模拟盘')+'研究台'}
function oldPage(){try{localStorage.setItem('acct',here.value.account)}catch{}}
onMounted(()=>{sync();window.addEventListener('hashchange',sync)})
onBeforeUnmount(()=>window.removeEventListener('hashchange',sync))
</script>
<template>
  <div class="live-shell" :data-page="here.page" :data-surface="here.page==='usage'?'service':here.account">
    <header class="desk-head">
      <div class="desk-bar">
        <div class="desk-brand">
          <span class="desk-mark" aria-hidden="true">🛰️</span>
          <div><b>AI 驾驶舱</b><small>{{here.page==='usage'?'服务总览 · 只读':here.account==='paper'?'模拟盘 · 虚拟资金':'实盘记录 · 只读'}}</small></div>
        </div>
        <nav class="live-nav" aria-label="研究台导航">
          <a v-for="[id,label] of pages" :key="id" :href="'#'+here.account+'/'+id" :aria-current="here.page===id?'page':null">{{label}}</a>
        </nav>
        <div class="desk-controls">
          <nav v-if="here.page!=='usage'" class="account-switch" aria-label="选择账户">
            <a v-for="[k,label] of [['paper','模拟盘'],['live','实盘 · 只读']]" :key="k" :href="'#'+k+'/'+here.page" :aria-current="here.account===k?'true':null"><i :class="'account-icon icon-'+k" aria-hidden="true"></i>{{label}}</a>
          </nav>
          <span v-else class="desk-tag">全服务统计</span>
          <a class="desk-tool" href="/" @click="oldPage"><svg aria-hidden="true" viewBox="0 0 20 20"><path d="M3 5h14M3 10h14M3 15h14"/><path d="M7 3v4m6 1v4m-5 1v4"/></svg>原版工具</a>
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
      <LiveWorkspace v-else :key="here.account+'/'+here.page" :page="here.page" :account="here.account"/>
      <footer><span>数据来自当前服务器 · {{here.page==='usage'?'仅查用量，不调用模型':here.account==='paper'?'虚拟资金，本页不执行下单操作':'仅展示实盘记录，本页不能下单或发起审核'}}</span><a class="link" href="/" @click="oldPage">返回原版 ↗</a></footer>
    </main>
  </div>
</template>
