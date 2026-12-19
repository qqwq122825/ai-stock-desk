import {denialLabels} from './live-api.js'
import {paperFills} from './paper-fills.js'
import {isSymbol} from './market.js'
const id=n=>Number.isSafeInteger(n)&&n>0
const text=t=>typeof t==='string'?t.trim().slice(0,161):''
const ts=t=>Number.isFinite(t)&&t>0&&t<8640000000000-28800
const when=t=>ts(t)?new Date(t*1000+28800000).toISOString().slice(5,16).replace('T',' '):''
const denied=key=>Object.hasOwn(denialLabels,key)?denialLabels[key]:denialLabels.unknown

function action(a){
  if(!id(a?.id)||!ts(a.at))return null
  const symbol=isSymbol(a.symbol)?a.symbol:''
  const stock=symbol?(text(a.name)||symbol)+' · ':''
  const side=a.side==='buy'?'买入':a.side==='sell'?'卖出':''
  let title='回执待核实', tone='', link='/?tools=paper#feed'
  if(a.state==='general')title='未发出买卖指令（未指定账户）'
  if(a.state==='hold')title=stock+'观望'
  if(side && a.state==='rejected'){
    title=stock+side+'被拒 · '+denied(a.denial)
    tone='warn'
  }
  if(a.side==='buy' && a.state==='referred' && id(a.run)){
    title=stock+'已送审 #'+a.run+' · 不代表成交'
    link='#paper/reviews'
  }
  if(side && symbol && a.state==='filled' && id(a.trade_id)){
    title=stock+side+'已成交'
    tone='good'
    link='#paper/holdings'
  }
  return {id:a.id,title,tone,link,at:when(a.at),reason:text(a.reason),symbol}
}
function fill(t){
  if(!ts(t?.ts)||!isSymbol(t.symbol)||!id(t.shares)||!Number.isFinite(t.price)||t.price<=0)return null
  const row=paperFills([t])?.rows[0]
  if(!row||['manual','unknown'].includes(row.kind))return null
  return {at:when(t.ts),source:row.label,side:t.side==='sell'?'卖出':'买入',symbol:t.symbol,
    name:text(t.name)||t.symbol,quantity:t.shares+' 股 × '+t.price.toFixed(3)+' 元',note:text(t.note)}
}

function channel(item,source,stale){
  const name=source==='decision'?'AI 巡检':'委员会'
  const base={name,label:'暂无记录',tone:'',at:''}
  if(!ts(item?.at))return base
  const prior=ts(item.balance_at)&&item.balance_at<item.at
  const result={...base,at:when(item.at),label:'状态待核实'}
  if(item.state==='balance')Object.assign(result,{label:'余额或额度不足 (402)',tone:'warn'})
  if(item.state==='failed')Object.assign(result,{label:'调用失败',tone:'warn'})
  if(item.state==='after_balance'&&prior)Object.assign(result,{label:'402 后有成功调用',tone:'good'})
  if(item.state==='ok'&&!item.balance_at)Object.assign(result,{label:'调用成功',tone:'good'})
  if(prior)result.previous=when(item.balance_at)
  if(stale)result.tone=''
  return result
}

export function paperBrief(auto,system,stale=false){
  const b=auto?.paper_brief
  if(b?.account!=='paper')return null
  const items=Array.isArray(b.items)?b.items.slice(0,3).map(action).filter(Boolean):[]
  const channels=['decision','committee'].map(k=>channel(b.channels?.[k],k,stale))
  const now=Date.parse(String(system?.now).replace(' ','T')+'+08:00')/1000
  const p=auto.recovery, next=p?.next_check_at
  const check=!stale&&p?.account==='paper'&&p.state==='waiting'&&p.monitor_running===true&&ts(next)&&next>now &&
    next>Date.now()/1000 && /^\d{8}$/.test(p.day) && p.day===String(system.now).slice(0,10).replaceAll('-','') &&
    new Date(next*1000+28800000).toISOString().slice(0,10).replaceAll('-','')===p.day
  return {balanceReview:b.balance_review_unavailable?null:balanceReview(b.balance_review,now,stale),
    balanceUnavailable:!stale&&b.balance_review_unavailable===true,
    recheck:recheck(b.recheck,now,stale),items,empty:Array.isArray(b.items)&&!b.items.length?'近 30 条记录中未见相关决策':'决策回执暂不可用',
    trade:fill(b.trade),tradeEmpty:b.trade_unavailable||b.trade!=null?'成交信息待核实':'暂无自动成交记录',
    channels,usage:!b.channels?'用量记录不可用':b.partial?'仅部分记录':'近 7 天',
    check:check?when(next):'',balance:b.channels?.decision?.state==='balance'}
}

// 今日的复核链与普通最新决策分开。缺少必要关联或快照已失效时，不声称已执行。
function recheck(r,now,stale){
  if(stale || !Number.isFinite(now) || r?.account!=='paper' || !isSymbol(r.symbol) ||
     !id(r.prior) || !ts(r.expired_at) || r.expired_at>now+60) return null
  const base={symbol:r.symbol,prior:r.prior,expired:when(r.expired_at),link:'#paper/reviews',tone:''}
  if(r.state==='expired' && r.id==null && r.run==null)return {...base,title:'今日暂无复核回执',
    detail:'旧批准未覆盖常规交易时段。盘中符合条件才会提醒 AI，买入仍须重新审核。'}
  const day=t=>Math.floor((t+28800)/86400)
  if(!id(r.id) || !ts(r.at) || r.at<=r.expired_at || r.at>now+60 || day(r.at)!==day(now))return null
  const decision=when(r.at).slice(-5)+' 巡检 #'+r.id
  const run=id(r.run)&&r.run>r.prior
  const view={...base,decision,title:'已提醒 AI',detail:'未核实该股的模拟盘决定，不视为观望或买入。'}
  if(r.run!=null && !run)return null
  if(r.state==='hold' && !run)return {...view,title:'AI 选择观望',detail:text(r.reason)||'本轮未提出模拟买入。'}
  if(run)view.review='新审核 #'+r.run
  if(r.state==='rejected')return {...view,title:'买入被拒',tone:'warn',
    detail:r.denial==='authorization'?'账户或复核授权条件不符':denied(r.denial)}
  if(!run)return r.state==='prompted'?view:null
  if(r.state==='referred')return {...view,title:'已送审',detail:'尚未核实最终审核结论。'}
  if(r.state==='error')return {...view,title:'新审核出错',tone:'warn',detail:'未形成有效结论，不代表否决。'}
  if(r.state==='declined')return {...view,title:'新审核未通过',detail:'本次审核没有买入授权。'}
  if(r.state==='approved')return {...view,title:'新审核通过',detail:'尚未核实对应的模拟成交。'}
  if(r.state==='filled' && id(r.trade_id))return {...view,title:'模拟买入已成交',tone:'good',
    detail:'已核对模拟成交 #'+r.trade_id,link:'#paper/holdings'}
  return null
}

// 只展示本日最新一场有明确 402 的开仓审核。渠道成功和其他同股决策不能代替复审回执。
function balanceReview(r,now,stale){
  const today=t=>ts(t)&&t<=now+60&&Math.floor((t+28800)/86400)===Math.floor((now+28800)/86400)
  if(stale||!Number.isFinite(now)||r?.account!=='paper'||!isSymbol(r.symbol)||!id(r.prior)||!today(r.failed_at))return null
  const watch=r.source==='entry_watch'
  const base={prior:r.prior,failed:when(r.failed_at).slice(-5),symbol:r.symbol,link:'#paper/reviews',tone:'',
    origin:watch?'到价复审':'原审核'}
  if(r.state!=='filled'&&(r.follow!=null||r.trade_id!=null))return null
  if(r.state==='interrupted'&&r.id==null&&r.at==null&&r.run==null)
    return {...base,title:'原审核因额度中断',tone:'warn',detail:watch
      ?'只在当日盯盘仍有效、行情仍满足条件且 AI 再次提出模拟买入时，才可能复审一次。不会补发旧单。'
      :'尚未核实复审提示。盘中须重新判断，只有新的模拟买入意向才可能触发一次复审。'}
  if(!id(r.id)||!today(r.at)||r.at<r.failed_at)return null
  base.decision=when(r.at).slice(-5)+' 巡检 #'+r.id
  if(r.run==null){
    if(r.state==='prompted')return {...base,title:'已提醒 AI',detail:'暂无可核实的同股复审申请，不视为已复审。'}
    if(r.state==='hold')return {...base,title:'本轮观望，未送复审',detail:text(r.reason)||'AI 没有提出新的模拟买入。'}
    if(r.state==='denied')return {...base,title:'本轮申请被拒',tone:'warn',detail:denied(r.denial)+'，未核实重新送审。'}
    return null
  }
  if(!id(r.run)||r.run<=r.prior)return null
  base.review='复审 #'+r.run
  if(r.state==='filled'&&id(r.follow)&&r.follow>r.id&&id(r.trade_id))
    return {...base,title:'后续模拟买入已成交',tone:'good',link:'#paper/holdings',detail:'新决策 #'+r.follow+' 对应模拟成交 #'+r.trade_id+'，不是补发旧单。'}
  const states={
    reviewing:['复审进行中','本轮只做审核，不执行买入。'],
    balance_again:['复审再次遇到 402','本次自动复审已用完，不会循环重试或补单。','warn'],
    error:['复审出错','未形成有效结论，不代表否决。','warn'],
    unverified:['已重新送审','复审结论暂未核实。'],
    wait:['复审建议等待','未获得买入授权。'],
    declined:['复审未通过','未获得买入授权。'],
    approved:['复审曾通过','通过不自动补单，仍须新决策。尚未核实对应的模拟买入。']
  }
  if(!Object.hasOwn(states,r.state))return null
  const [title,detail,tone='']=states[r.state]
  return {...base,title,detail,tone}
}
