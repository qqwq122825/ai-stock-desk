<script setup>
import {onMounted,onBeforeUnmount,watch} from 'vue'
import {liveApi,explainFailure,reviewState,isActive} from '../live-api.js'
import {createReadResource} from '../resource.js'
import ReviewStatus from './ReviewStatus.vue'
import IndependentReview from './IndependentReview.vue'
const props=defineProps({run:{type:Object,required:true},account:{type:String,required:true}})
const emit=defineEmits(['review-saved'])
const {value,loading,error,load,cancel}=createReadResource()
const roles={technical:'技术',capital:'资金',news:'消息',fundamental:'基本面',sentiment:'情绪题材',bull:'多头',bear:'空头',research_manager:'研究主管',trader:'交易员',risk:'风控官',pm:'组合经理'}
function refresh(clear=false){return load(s=>liveApi.detail(props.account,props.run.id,props.run.symbol,s),{clear})}
watch(()=>[props.account,props.run.id],()=>refresh(true),{immediate:true})
let timer
onMounted(()=>{timer=setInterval(()=>{if(!document.hidden && !loading.value && !error.value && isActive(value.value) && !value.value?.progress?.stale) refresh()},4500)})
onBeforeUnmount(()=>{clearInterval(timer);cancel()})
</script>
<template>
  <section class="detail" aria-label="会议详情">
    <div class="detail-head"><strong>会议 #{{run.id}}</strong><ReviewStatus v-if="value" :status="reviewState(value)"/></div>
    <p v-if="loading && !value" role="status">正在读取会议详情…</p>
    <p v-if="error" class="fault" role="alert">{{error}} <button type="button" class="link" @click="refresh()">重新读取</button></p>
    <template v-if="value">
      <p v-if="value.status==='error'" class="fault">{{explainFailure(value.error)}}</p>
      <p v-if="value.progress">{{value.progress.stage}} · {{value.progress.stale?'上次进度可能已中断':'第 '+value.progress.step+'/'+value.progress.total+' 步'}}</p>
      <p v-if="value.final?.decision"><b>最终意见：</b>{{value.final.decision}} · {{value.final.thesis || value.final.summary || '暂无说明'}}</p>
      <p v-if="value.watch?.entry!=null">观察价：{{value.watch.entry}}</p>
      <ul v-if="value.opinions?.length" class="opinions"><li v-for="(o,i) in value.opinions" :key="o.id || i"><b>{{roles[o.role] || o.role}}</b> · {{o.stance || '未表态'}} <small v-if="o.round>1">第 {{o.round}} 轮</small><div>{{o.summary || '尚无摘要'}}</div></li></ul>
      <p v-else>还没有成员意见。</p>
      <IndependentReview :key="account+':'+run.id" :account="account" :run="value" @saved="refresh();emit('review-saved')"/>
    </template>
  </section>
</template>
