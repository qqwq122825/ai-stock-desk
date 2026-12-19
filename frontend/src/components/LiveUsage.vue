<script setup>
import {computed,onMounted,onBeforeUnmount,ref} from 'vue'
import {liveApi} from '../live-api.js'
import {startReadRecovery} from '../read-recovery.js'
import {tokenFields} from '../usage.js'
import {createReadResource} from '../resource.js'
const {value,loading,error,load,cancel}=createReadResource(), grouping=ref('sources')
const rows=computed(()=>value.value?.[grouping.value] || [])
const sources={decision:'盘中决策',wechat:'微信机器人',connection_test:'连接测试',committee:'委员会',unclassified:'未分类',
  'observation:technical':'观察初审 · 技术','observation:bear':'观察初审 · 反方'}
const display=s=>grouping.value==='sources'?(sources[s] || (s.startsWith('committee:')?'委员会 · '+s.slice(10):s)):s
const n=x=>x===null?'未知':new Intl.NumberFormat('zh-CN').format(x)
function refresh(){return load(s=>liveApi.usage(s))}
let stopRead
onMounted(()=>{refresh();stopRead=startReadRecovery({refresh,eligible:()=>!loading.value && !!error.value})});onBeforeUnmount(()=>{stopRead?.();cancel()})
</script>
<template>
  <section class="panel" aria-labelledby="usage-title">
    <div class="panel-head"><div><h2 id="usage-title">近 24 小时调用</h2><small>仅统计用量功能启用后的记录。金额以供应商账单为准。</small></div>
      <button type="button" class="reload" :disabled="loading" @click="refresh">{{loading?'读取中…':'刷新用量'}}</button></div>
    <p v-if="error" class="notice error" role="alert">{{error}} 页面可见时每 10 分钟重新读取，不调用模型。 {{value?'以下保留上次读取的结果。':''}} <a v-if="error.includes('登录已过期')" href="/login?next=v2">重新登录</a></p>
    <p v-if="loading && !value" class="notice" role="status">正在读取用量账本…</p>
    <p v-if="value && !value.available" class="notice">尚无用量账本。未记录不代表没有发生调用，历史用量和费用未知。</p>
    <template v-if="value?.available">
      <p v-if="value.truncated || value.malformed" role="status" class="notice warn">统计不完整：{{value.truncated?'只读取了最近部分记录。':''}}{{value.malformed?'跳过 '+n(value.malformed)+' 行损坏记录。':''}}</p>
      <div class="metrics"><div><span>已记录调用</span><b>{{n(value.calls)}}</b></div><div><span>接口成功</span><b>{{n(value.successes)}}</b></div><div><span>接口失败</span><b>{{n(value.failures)}}</b></div></div>
      <p v-if="!value.calls" class="notice">这个时间窗口内没有读到调用记录。</p>
      <template v-else>
        <h3 class="table-title">供应商已返回的 token</h3>
        <div class="table-wrap"><table><thead><tr><th>类型</th><th>已知部分</th><th>报告该字段的调用</th></tr></thead><tbody>
          <tr v-for="[k,label] of tokenFields" :key="k"><td>{{label}}</td><td>{{n(value.fields[k].value)}}</td><td>{{n(value.fields[k].known)}} / {{n(value.calls)}}</td></tr>
        </tbody></table></div>
        <p class="notice">有 {{n(value.unknown)}} 次调用未返回任何用量字段。缺失不按零计算；接口成功不等于交易成功。</p>
        <div class="panel-head"><h3>调用分布</h3><div class="account-switch" aria-label="分组方式">
          <button v-for="[k,label] of [['sources','按来源'],['models','按模型']]" :key="k" type="button" class="link" :aria-pressed="grouping===k" @click="grouping=k">{{label}}</button>
        </div></div>
        <div class="table-wrap"><table><thead><tr><th>{{grouping==='sources'?'来源':'模型'}}</th><th>调用 / 失败</th><th>已知合计 token</th><th>覆盖调用</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.label"><td>{{display(r.label)}}</td><td>{{n(r.calls)}} / {{n(r.failures)}}</td><td>{{n(r.fields.total_tokens.value)}}</td><td>{{n(r.fields.total_tokens.known)}} / {{n(r.calls)}}</td></tr></tbody></table></div>
      </template>
    </template>
  </section>
</template>
<style scoped>.account-switch .link{padding:5px 9px}.account-switch button[aria-pressed=true]{background:#174e54;color:white;border-radius:5px;text-decoration:none}.panel-head h3{margin:0;font-size:17px}td{overflow-wrap:anywhere}</style>
