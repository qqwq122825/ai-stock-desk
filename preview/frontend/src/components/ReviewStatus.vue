<script setup>
import {computed} from 'vue'
const props=defineProps({status:String})
const known = new Map(Object.entries({
  approved:['已通过','good'],rejected:['未通过','muted'],wait:['等待条件','warn'],running:['审核中','blue'],
  error:['审核出错','bad'],external:['外部审核中','blue']
}))
const tag=computed(()=>known.get(props.status) || (props.status ? ['其他状态','muted'] : ['未审核','muted']))
</script>
<template><span class="pill" :class="tag[1]"><i aria-hidden="true"></i>{{tag[0]}}</span></template>
