<script setup>
import {ref,watch} from 'vue'
import ReviewStatus from './ReviewStatus.vue'
import ReviewDetail from './ReviewDetail.vue'
const props=defineProps({items:{type:Array,required:true}})
const selected=ref(null)
function select(row){selected.value=selected.value===row.symbol ? null : row.symbol}
watch(()=>props.items,items=>{if(!items.some(row=>row.symbol===selected.value && row.review?.id))selected.value=null})
</script>
<template>
  <div class="table-wrap"><table>
    <caption class="sr-only">模拟盘候选股票与最新委员会审核状态</caption>
    <thead><tr><th scope="col">排名</th><th scope="col">股票</th><th scope="col" class="score">得分</th><th scope="col">审核状态</th><th scope="col" class="action">详情</th></tr></thead>
    <tbody><template v-for="row in items" :key="row.symbol">
      <tr :class="{selected:selected===row.symbol}" :data-symbol="row.symbol">
        <td class="rank">{{row.rank ?? '—'}}</td>
        <td><strong>{{row.name || row.symbol}}</strong><code class="symbol">{{row.symbol}}</code></td>
        <td class="score">{{row.score==null?'—':row.score}}</td>
        <td><ReviewStatus :status="row.review?.status"/></td>
        <td class="action"><button v-if="row.review?.id" type="button" class="link" :aria-label="(selected===row.symbol?'收起详情':'查看详情')+'：'+(row.name||row.symbol)" :aria-expanded="selected===row.symbol" @click="select(row)">{{selected===row.symbol?'收起详情':'查看详情'}}</button><span v-else class="empty-mark">—</span></td>
      </tr>
      <tr v-if="selected===row.symbol && row.review?.id" class="subrow"><td colspan="5"><ReviewDetail :run-id="row.review.id"/></td></tr>
    </template></tbody>
  </table></div>
</template>
