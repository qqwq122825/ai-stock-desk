<script setup>
import {watch,onBeforeUnmount} from 'vue'
import {review} from '../read.js'
import {createReadResource} from '../resource.js'
import ReviewStatus from './ReviewStatus.vue'
const props=defineProps({runId:{type:Number,required:true}})
const {value,loading,error,load,cancel}=createReadResource()
function reload(){const id=props.runId;return load(signal=>review(id,signal),{clear:true})}
watch(()=>props.runId,reload,{immediate:true})
onBeforeUnmount(cancel)
</script>
<template>
  <section class="detail" aria-label="委员会审核详情" aria-live="polite">
    <div class="detail-head"><strong>会议 #{{runId}}</strong><small>投研委员会记录</small></div>
    <p v-if="loading">正在读取审核记录…</p>
    <p v-else-if="error" role="alert">{{error}} <button type="button" class="link" @click="reload">重新读取详情</button></p>
    <template v-else-if="value">
      <div class="detail-line"><span>{{value.name || value.symbol}}</span><code>{{value.symbol}}</code><ReviewStatus :status="value.status"/></div>
      <p v-if="value.error" class="fault">错误摘要：{{value.error}}</p>
      <p v-else>{{value.status==='error'?'此记录没有可显示的错误摘要。':'详情来自已保存的审核记录。'}}</p>
    </template>
  </section>
</template>
