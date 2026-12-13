// Only typed fields on filled paper trades establish a source. Notes are display-only.
const labels={aiBuy:'AI 买入',aiSell:'AI 卖出',plan:'持仓计划',rule:'交易规则',manual:'手动记录',unknown:'来源待核实'}
function origin(t){
  if(t.side!=='buy' && t.side!=='sell')return 'unknown'
  if(t.source==='ai' && Number.isSafeInteger(t.decision_id) && t.decision_id>0)
    return t.side==='buy'?'aiBuy':'aiSell'
  if(t.source==='manual')return 'manual'
  if(t.side==='sell' && (t.source==='plan' || t.source==='rule'))return t.source
  return 'unknown'
}

export function paperFills(input){
  const rows=[], counts=Object.fromEntries(Object.keys(labels).map(k=>[k,0]))
  const seen=new Set()
  for(const t of input){
    if(t?.account!=='paper')continue
    if(!Number.isSafeInteger(t.id)||t.id<=0||seen.has(t.id))return null
    seen.add(t.id)
    const kind=origin(t)
    counts[kind]++
    rows.push({t,kind,label:labels[kind],
      decision:kind==='aiBuy'||kind==='aiSell'?t.decision_id:null,
      realized:t.side==='sell' && Number.isFinite(t.pnl)?t.pnl:null})
  }
  const groups=Object.entries(labels).filter(([k])=>counts[k] || k==='aiBuy' || k==='aiSell')
    .map(([kind,label])=>({kind,label,count:counts[kind]}))
  return {rows,groups}
}
