// Daily research is independent of the signed-in account, chart cursor and live quote.
export const strategies=Object.freeze({ma_cross:'均线',macd:'MACD',kdj:'KDJ',resonance:'多指标共振'})
export const windows=Object.freeze([60,120,250])
const count=x=>Number.isSafeInteger(x)&&x>=0
const date=x=>typeof x==='string'&&/^\d{4}-\d\d-\d\d$/.test(x)&&Number.isFinite(Date.parse(x))&&new Date(x).toISOString().slice(0,10)===x

export function readComparison(x,symbol,days){
  const fail=()=>{throw new Error('回测数据不完整或与所选股票不符，请重试。')}
  if(x?.symbol!==symbol||x.requested!==days||x.warmup!==60||!count(x.days)||x.days>days||!Array.isArray(x.rows))fail()
  if(x.state==='insufficient' && x.days<2 && !x.rows.length)return x
  if(x.state!=='ready'||x.days<2||!date(x.start)||!date(x.end)||x.end<=x.start||
     !Number.isFinite(x.buy_hold_pct)||x.rows.length!==Object.keys(strategies).length)fail()
  const inRange=t=>date(t)&&t>=x.start&&t<=x.end
  for(const [i,r] of x.rows.entries()){
    if(r?.strategy!==Object.keys(strategies)[i]||![r.return_pct,r.excess_pct,r.max_drawdown_pct,r.fees].every(Number.isFinite)||
       r.fees<0||r.max_drawdown_pct>0||Math.abs(r.return_pct-x.buy_hold_pct-r.excess_pct)>.016||
       !count(r.trades)||!count(r.blocked_sells)||typeof r.holding_at_end!=='boolean'||
       (r.trades?!(Number.isFinite(r.win_rate_pct)&&r.win_rate_pct>=0&&r.win_rate_pct<=100):r.win_rate_pct!==null))fail()
    const p=r.pending_exit
    if(p!==null&&(!p||!r.holding_at_end||p.side!=='sell'||!inRange(p.signal_date)||typeof p.why!=='string'||
      !count(p.blocked_opens)||p.blocked_opens>r.blocked_sells))fail()
    const log=r.trade_log
    if(!Array.isArray(log)||log.length!==Math.min(20,r.trades*2+Number(r.holding_at_end)))fail()
    if(log.some((t,j)=>!inRange(t?.date)||(j&&t.date<=log[j-1].date)||
      t.side!==((log.length-1-j+Number(r.holding_at_end))%2?'buy':'sell')||
      !Number.isFinite(t.price)||t.price<=0||!count(t.shares)||!t.shares||typeof t.why!=='string'||
      (t.side==='sell'&&(!Number.isFinite(t.pnl)||!count(t.blocked_opens)||!inRange(t.signal_date)||t.signal_date>=t.date))))fail()
  }
  return x
}
