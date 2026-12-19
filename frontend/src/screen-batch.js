import {isSymbol} from './market.js'

// 只投影观察所需的短文本，绝不把模型原文、交易字段或错误对象当作面板内容。
const shortText=s=>typeof s==='string' && s.trim() && [...s.trim()].length<=64 &&
  !/[<>{}:\/\p{Cc}\p{Cf}]|[a-z0-9_-]{16,}|bearer\s|api[_ -]?key|买入|下单|建仓|授权|批准|审核通过/iu.test(s)

function observationView(record,candidates){
  const {status,planned,items,reason}=record ?? {}
  if(!['running','done','error','skipped'].includes(status) ||
     !Number.isInteger(planned) || planned<0 || planned>3 || !Array.isArray(items)) return null
  if(status!=='done'){
    if(items.length || (status==='running' && !planned)) return null
    const label={running:'研究中',skipped:'本批跳过研究',error:'研究未完成'}[status]
    return {status,label,items:[],reason:shortText(reason)?reason.trim():''}
  }
  if(!planned || items.length!==planned) return null
  const rows=[]
  for(const item of items){
    if(!isSymbol(item?.symbol) || !Number.isSafeInteger(item.rank) || item.rank<1 ||
       !['watch','skip'].includes(item.view) || !shortText(item.strength) || !shortText(item.risk) ||
       rows.some(r=>r.rank===item.rank || r.symbol===item.symbol)) return null
    const matches=candidates.filter(c=>c?.symbol===item.symbol || c?.rank===item.rank)
    const c=matches[0]
    if(matches.length!==1 || c.symbol!==item.symbol || c.rank!==item.rank) return null
    rows.push({symbol:c.symbol,name:shortText(c.name)?c.name.trim():'',rank:c.rank,view:item.view,
      strength:item.strength.trim(),risk:item.risk.trim()})
  }
  return {status,label:'已研究 '+planned+' 只 · 观察 '+rows.filter(r=>r.view==='watch').length+' 只',
    items:rows.sort((a,b)=>a.rank-b.rank)}
}

// 收盘任务与同股最近一次会议是两种口径。只关联 closeHistory 已校验的同账户、同日、同编号批次。
export function screenBatch(account,screen,history) {
  if(!['paper','live'].includes(account) || screen?.account!==account ||
     !Array.isArray(screen.candidates) || !screen.candidates.length) return null
  const {screen_id:id,ts_epoch:ts,regime:r}=screen
  const day=Number.isFinite(ts) && ts>0 && ts<8640000000000-28800
    ? new Date((ts+28800)*1000).toISOString().slice(0,10).replaceAll('-','') : ''
  const batch=Number.isSafeInteger(id) && id>0 && day && history?.account===account && Array.isArray(history.items) &&
    history.items.find(b=>b?.screen_id===id && b.day===day)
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
    if(account==='paper' && batch.observation!=null){
      const observation=observationView(batch.observation,screen.candidates)
      return {title:count+' · 正式开仓未送审',detail:market+' · 新开仓仓位上限 0%。'+
        (observation?'':'观察记录未核实，暂不展示。'),observation,warn:!observation}
    }
    return {title:count+' · 按规则未送审',detail:market+' · 新开仓仓位上限 0%。本批跳过收盘委员会，不是模型审核失败。'}
  }
  return {title:count,detail:'本批计划审核 0 只，具体原因待核实。'}
}
