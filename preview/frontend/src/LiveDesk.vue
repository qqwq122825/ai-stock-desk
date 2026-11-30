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
  <header class="mast"><div class="mast-inner"><div class="brand"><span class="mark" aria-hidden="true">研</span>股票研究台</div><div class="mast-badges"><span class="mode">服务器工作区</span><a class="legacy" href="/" @click="oldPage">打开原版 ↗</a></div></div></header>
  <main class="live-desk">
    <div class="live-top"><div><p class="eyebrow">股票研究台 <span>/</span> {{here.page==='usage'?'整套服务':here.account==='paper'?'模拟账户':'实盘账户'}}</p><h1>{{meta[1]}}</h1><p class="intro">{{meta[2]}}</p></div>
    <nav v-if="here.page!=='usage'" class="account-switch" aria-label="选择账户"><a v-for="[k,label] of [['paper','模拟盘'],['live','实盘 · 只读']]" :key="k" :href="'#'+k+'/'+here.page" :aria-current="here.account===k?'true':null">{{label}}</a></nav></div>
    <nav class="live-nav" aria-label="研究台导航"><a v-for="[id,label] of pages" :key="id" :href="'#'+here.account+'/'+id" :aria-current="here.page===id?'page':null">{{label}}</a></nav>
    <LiveUsage v-if="here.page==='usage'"/>
    <LiveWorkspace v-else :key="here.account+'/'+here.page" :page="here.page" :account="here.account"/>
    <footer><span>数据来自当前服务器 · {{here.page==='usage'?'仅查用量，不调用模型':here.account==='paper'?'虚拟资金，不执行下单操作':'仅展示实盘记录，本页不能下单或发起审核'}}</span><a class="link" href="/" @click="oldPage">原版工具与设置 ↗</a></footer>
  </main>
</template>
