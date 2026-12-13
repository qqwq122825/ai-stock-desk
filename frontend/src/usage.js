// The backend reports only counters observed since metering was enabled, never a bill.
const count = n => Number.isSafeInteger(n) && n >= 0
const obj = x => x !== null && typeof x === 'object' && !Array.isArray(x)
const invalid = ()=>{throw new Error('用量统计格式不完整，请刷新后再试。')}
export const tokenFields = [['prompt_tokens','输入'],['completion_tokens','输出'],['total_tokens','合计']]
function bucket(x) {
  if(!obj(x) || !['calls','successes','failures','unknown_usage_calls'].every(k=>count(x[k])) ||
     x.successes+x.failures!==x.calls || x.unknown_usage_calls>x.calls || !obj(x.token_totals) || !obj(x.known_token_calls)) invalid()
  const fields={}
  for(const [k] of tokenFields){
    const value=x.token_totals[k], known=x.known_token_calls[k]
    if(!count(known) || known>x.calls || (known===0 ? value!==null : !count(value))) invalid()
    fields[k]={value,known}
  }
  return {calls:x.calls,successes:x.successes,failures:x.failures,unknown:x.unknown_usage_calls,fields}
}
function groups(x) {
  if(!obj(x)) invalid()
  return Object.entries(x).map(([label,r])=>({label,...bucket(r)})).sort((a,b)=>b.calls-a.calls || a.label.localeCompare(b.label))
}
export function readUsageSummary(x) {
  if(!obj(x) || typeof x.metering_available!=='boolean') invalid()
  if(x.error) throw new Error('服务器未能读取用量账本，请稍后重试。')
  if(!x.metering_available) return {available:false}
  if(!count(x.malformed_lines) || typeof x.truncated!=='boolean') invalid()
  return {available:true,...bucket(x),sources:groups(x.by_source),models:groups(x.by_model),truncated:x.truncated,malformed:x.malformed_lines}
}
