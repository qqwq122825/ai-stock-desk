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
  return {items,empty:Array.isArray(b.items)&&!b.items.length?'近 30 条记录中未见相关决策':'决策回执暂不可用',
    trade:fill(b.trade),tradeEmpty:b.trade_unavailable||b.trade!=null?'成交信息待核实':'暂无自动成交记录',
    channels,usage:!b.channels?'用量记录不可用':b.partial?'仅部分记录':'近 7 天',
    check:check?when(next):'',balance:b.channels?.decision?.state==='balance'}
}
