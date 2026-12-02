<script setup>
import {ref,onBeforeUnmount} from 'vue'
import {liveApi,canRecordReview,independentLabels} from '../live-api.js'
const props=defineProps({run:{type:Object,required:true},account:{type:String,required:true}})
const emit=defineEmits(['saved'])
const status=ref(''),conclusion=ref(''),busy=ref(false),message=ref('')
let pending=null,alive=true
const abort=new AbortController()
onBeforeUnmount(()=>{alive=false;abort.abort()})
async function save(){
  if(busy.value || !canRecordReview(props.account,props.run)) return
  if(!Object.hasOwn(independentLabels,status.value) || !conclusion.value.trim() || conclusion.value.trim().length>500){message.value='请选择状态并填写 1–500 字结论。';return}
  if(!window.confirm('确认保存独立复核？原会议仍为失败；此记录仅供展示，不触发模型、观察盯单或交易。'))return
  const body={account:'paper',run_id:props.run.id,symbol:props.run.symbol,run_ts:props.run.ts,
    status:status.value,conclusion:conclusion.value.trim(),previous_id:props.run.independent_review?.id || 0}
  const signature=JSON.stringify(body)
  if(pending?.signature!==signature)pending={signature,body:{...body,request_id:crypto.randomUUID()}}
  busy.value=true;message.value=''
  try{
    await liveApi.recordReview(props.account,props.run,pending.body,abort.signal)
    if(alive){message.value='独立复核已保存。';pending=null;status.value='';conclusion.value='';emit('saved')}
  }catch(e){if(alive)message.value=(e.message || '未能确认保存结果')+'；可重新读取核实，重复提交相同内容不会重复记录。'}
  finally{if(alive)busy.value=false}
}
</script>
<template>
  <section v-if="canRecordReview(account,run)" aria-label="独立复核">
    <h3>独立复核</h3>
    <p>仅供展示，原委员会状态、错误和意见保留。继续观察不会创建到价盯单，也不提供交易许可。</p>
    <ul v-if="run.independent_reviews?.length"><li v-for="r in run.independent_reviews" :key="r.id">
      <b>{{independentLabels[r.status]}}</b> · {{r.conclusion}}
      <small>记录 #{{r.id}} · {{new Date(r.created_at*1000).toLocaleString()}} · {{r.actor}}</small>
    </li></ul>
    <form @submit.prevent="save">
      <label>复核状态 <select v-model="status" :disabled="busy" required aria-label="复核状态"><option value="" disabled>请选择</option><option value="observe">继续观察</option><option value="not_passed">不通过</option></select></label>
      <label>简短结论 <textarea v-model="conclusion" :disabled="busy" maxlength="500" required aria-label="简短结论"></textarea></label>
      <button type="submit" :disabled="busy">{{busy?'保存中…':'保存独立复核'}}</button>
      <p role="status">{{message}}</p>
    </form>
  </section>
</template>
<style scoped>
form {display:grid;gap:12px;max-width:640px}
label {display:grid;gap:6px}
select,textarea {font:inherit;color:inherit;background:var(--desk-panel,#111c30);border:1px solid #526079;border-radius:6px;padding:8px}
textarea {min-height:85px;resize:vertical}
small {display:block;overflow-wrap:anywhere}
</style>
