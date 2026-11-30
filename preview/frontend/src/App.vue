<script setup>
import {onBeforeUnmount,onMounted,computed} from 'vue'
import CandidateTable from './components/CandidateTable.vue'
import {createReadResource} from './resource.js'
import {candidates} from './read.js'
const {value,loading,error,load,cancel}=createReadResource()
const items=computed(()=>value.value?.items || [])
const total=computed(()=>value.value?items.value.length:'—')
const count=status=>value.value?items.value.filter(row=>row.review?.status===status).length:'—'
function reload(){return load(candidates)}
onMounted(reload);onBeforeUnmount(cancel)
</script>
<template>
  <header class="mast"><div class="mast-inner"><div class="brand"><span class="mark" aria-hidden="true">研</span>股票研究台</div><div class="mast-badges"><span class="dataset">隔离演示数据，非实时行情</span><span class="mode">模拟盘 · 只读</span></div></div></header>
  <main>
    <p class="eyebrow">RESEARCH DESK <span>/</span> 研究工作区</p>
    <h1>候选池</h1><p class="intro">查看最近一期选股结果和每只股票的最新审核记录。</p>
    <div class="metrics" aria-label="本期候选统计">
      <div><span>本期候选</span><b>{{total}}</b></div>
      <div><span>审核中</span><b>{{count('running')}}</b></div>
      <div><span>审核出错</span><b>{{count('error')}}</b></div>
    </div>
    <section class="panel" aria-labelledby="records">
      <div class="panel-head"><div><h2 id="records">候选清单</h2><small>选股时间：{{value?.as_of || '暂无记录'}}</small></div><button type="button" class="reload" :disabled="loading" @click="reload">{{loading?'读取中…':'刷新列表'}}</button></div>
      <p v-if="error" class="notice error" role="alert">{{error}}。{{value?'仍显示上一次成功读取的列表。':'请检查预览服务后刷新。'}}</p>
      <p v-if="loading && !value" class="notice" role="status">正在读取模拟盘候选池…</p>
      <CandidateTable v-if="items.length" :items="items"/>
      <p v-else-if="value" class="notice">当前没有候选记录。</p>
    </section>
    <footer><span>Vue 3 · MySQL 预览版</span><span>只读取记录，不重跑会议或下单。</span></footer>
  </main>
</template>
