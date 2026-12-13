// 只对所选区间内服务器记录的资产快照计算；不外推盘中净值，不补造零收益。
export function performanceOf(rows) {
  if (!Array.isArray(rows) || rows.length < 2) return null
  const points = [...rows].sort((a,b)=>a?.ts-b?.ts)
  let peak = 0, worst = 0, lastTime = 0
  const values = []
  for (const r of points) {
    if (!Number.isFinite(r?.ts) || r.ts>8640000000000-28800 || r.ts<=lastTime || !Number.isFinite(r.equity) || r.equity<0) return null
    lastTime = r.ts
    peak = Math.max(peak,r.equity)
    if (!peak) return null
    const drawdown = 100*(r.equity/peak-1)
    worst = Math.min(worst,drawdown)
    values.push({...r,drawdown})
  }
  const last = values.at(-1)
  return {values,change:100*(last.equity/values[0].equity-1),worst,current:last.drawdown}
}

export function pilotStatus(auto,system,account,stale) {
  if (stale) return '快照已过期'
  if (account==='live') return '实盘只读'
  if (!Array.isArray(auto.ai_accounts)) return '授权状态未知'
  if (!auto.ai_accounts.includes('paper')) return '模拟盘未授权'
  if (system.monitor==='未运行') return '监控未启动'
  if (system.last_error) return '监控异常'
  if (auto.llm_enabled!==true) return auto.llm_enabled===false?'模型未开启':'模型状态未知'
  const routine = auto.steps.find(x=>x.name==='AI 巡检决策')
  if (routine?.when==='未开启定时') return '定时巡检未开启'
  const time = Date.parse(system.now.replace(' ','T')+'+08:00')/1000
  if (!system.last_loop || !Number.isFinite(time)) return '等待监控心跳'
  if (time-system.last_loop>60) return '监控心跳超时'
  if (!routine) return '巡检状态未知'
  if (routine.state==='run' && auto.market_open===true) return '定时巡检已开启'
  return auto.phase_note || system.session || '等待交易时段'
}
