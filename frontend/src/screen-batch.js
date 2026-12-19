// 收盘任务与同股最近一次会议是两种口径。只关联 closeHistory 已校验的同账户、同日、同编号批次。
export function screenBatch(account,screen,history) {
  if(!['paper','live'].includes(account) || screen?.account!==account ||
     !Array.isArray(screen.candidates) || !screen.candidates.length) return null
  const {screen_id:id,ts_epoch:ts,regime:r}=screen
  const day=Number.isFinite(ts) && ts>0 && ts<8640000000000-28800
    ? new Date((ts+28800)*1000).toISOString().slice(0,10).replaceAll('-','') : ''
  const batch=Number.isSafeInteger(id) && id>0 && day && history?.account===account &&
    history.items.find(b=>b.screen_id===id && b.day===day)
  const count='已选出 '+screen.candidates.length+' 只'
  if(!batch) return {title:count,detail:history?'未匹配到对应收盘批次，送审情况待核实。':'收盘记录读取失败，送审情况待核实。',warn:!history}

  const {planned,completed,pending,causes}=batch
  if(planned>0){
    const notes=[]
    if(causes.includes('market')) notes.push('行情或日线缺失')
    if(causes.includes('balance')) notes.push('模型曾报余额或额度不足（402）')
    else if(pending && batch.probe_402) notes.push('模型探测曾报 402')
    if(causes.includes('other')) notes.push('其他审核异常')
    if(pending && batch.stopped) notes.push('本批已停止重试')
    return {title:'本批收盘审核已完成 '+completed+' / '+planned,
      detail:[count,'通过 '+batch.approved,'等条件 '+batch.wait,'未通过 '+batch.rejected,'未完成 '+pending,...notes].join(' · '),
      warn:notes.length>0}
  }
  // 指数行情缺失也会把上限置零，不能只看 no_position 或把行情错误说成大盘冰点。
  const emo=r?.emotion
  const momentum=r?.style==='momentum' || screen.stats?.style==='momentum'
  const marketOK=['强势','震荡','弱势','冰点'].includes(r?.state) &&
    [r.index?.hs300,r.index?.ma20,r.index?.ma60].every(v=>Number.isFinite(v) && v>0)
  const emotionOK=!momentum || (['冰点','退潮','修复','升温','高潮'].includes(emo?.stage) &&
    Number.isFinite(emo.position_cap) && emo.position_cap>=0 && emo.position_cap<=1)
  if(!marketOK || !emotionOK || r.error || r.risk_error || r.emotion_error || emo?.error || emo?.risk_error)
    return {title:count+' · 行情数据异常或不完整',detail:'请核对指数与情绪数据，不能据此判断正常择时。',warn:true}
  if(batch.no_position===true && r.position_cap===0 && planned===0){
    const market='大盘'+r.state+(momentum?' · 情绪'+emo.stage:'')
    return {title:count+' · 按规则未送审',detail:market+' · 新开仓仓位上限 0%。本批跳过收盘委员会，不是模型审核失败。'}
  }
  return {title:count,detail:'本批计划审核 0 只，具体原因待核实。'}
}
