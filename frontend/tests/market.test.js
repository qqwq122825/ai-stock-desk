import test from 'node:test'
import assert from 'node:assert/strict'
import {parseSymbol,stockData,chartOptions,indicatorReadout} from '../src/market.js'
import {createLiveApi} from '../src/live-api.js'
const symbol='sh600694',bar={t:'2026-12-11',o:15,h:16,l:14,c:15.36,v:258830}
const raw={symbol,quote:{symbol},kline:[bar]}
test('行情只读：规范沪深北代码、同源路径与周期白名单',async()=>{
  assert.deepEqual(['600694','000001','920001',' bj830000 ','sz123','../x'].map(parseSymbol),
    [symbol,'sz000001','bj920001','bj830000','',''])
  const calls=[]
  const api=createLiveApi(async(path,init)=>{
    calls.push([path,init.method])
    return {ok:true,json:async()=>path==='/api/watchlist'?[{symbol,quote:{symbol:'sz000001'}}]:raw}
  },()=>'')
  assert.equal((await api.watchlist())[0].quote,null)
  assert.equal((await api.market(symbol,'day')).bars.length,1)
  for(const pair of [[symbol,'constructor'],[symbol,'hour'],['../api','day']])await assert.rejects(api.market(...pair))
  assert.deepEqual(calls,[['/api/watchlist','GET'],['/api/stock/sh600694?period=day&count=150','GET']])
})
test('不展示错股、乱序或不完整价格，不用零填补缺失报价和均线',()=>{
  for(const patch of [{symbol:'sz000001'},{quote:{symbol:'sz000001'}},{kline:[]},{kline:[bar,bar]},
    {kline:[{...bar,c:null}]},{kline:[{...bar,h:12}]},{kline:[{...bar,v:-1}]}])
    assert.throws(()=>stockData({...raw,...patch},symbol,'day'))
  const x=stockData({...raw,quote:null,ma5:[0,1]},symbol,'day')
  assert.equal(x.quote,null);assert.deepEqual(x.averages[0],[])
  assert.deepEqual(chartOptions(x,'成交量').series[0].data[0],[15,15.36,14,16])
  assert.equal(chartOptions(x,'成交量').series.at(-1).data[0].value,258830)
  assert.equal(chartOptions(x,'MACD').series.at(-1).name,'DEA')
  assert.equal(chartOptions(x,'KDJ').series.at(-1).name,'J')
})

const series=(size=40)=>{
  const raw={symbol,kline:Array.from({length:size},(_,i)=>({...bar,t:new Date(Date.UTC(2026,8,i+1)).toISOString().slice(0,10)}))}
  const seq=n=>Array(size).fill(n)
  return stockData({...raw,ma5:seq(15),ma10:seq(15),ma20:seq(15),macd:{dif:seq(0),dea:seq(0),hist:seq(0)},
    kdj:{k:seq(50),d:seq(50),j:seq(50)}},symbol,'day')
}
test('均线、MACD、KDJ 分别满足 20、35、11 根再对照，零值不算缺失',()=>{
  for(const [n,flags] of [[10,[false,false,false]],[11,[false,false,true]],[20,[true,false,true]],[34,[true,false,true]],[35,[true,true,true]]]){
    const card=indicatorReadout(series(n))
    assert.deepEqual(card.rows.map(r=>r.ready),flags)
    assert(card.rows.every(r=>!r.last))
  }
  assert.equal(indicatorReadout(series()).rows[1].values[0][1],'0.0000')
  assert.equal(indicatorReadout(null),null)
  for(const i of [-1,40,1.5])assert.equal(indicatorReadout(series(),i),null)
})
test('金叉、死叉区分本根和历史，切回较早日期不得显示未来交叉',()=>{
  const data=series()
  data.averages[0][37]=15.5
  data.macd[1].fill(.003,36)
  data.kdj[0].fill(48,36)
  const now=indicatorReadout(data)
  assert.equal(now.summary,'指标方向不一致')
  assert.deepEqual(now.rows.map(r=>r.last.kind),['金叉','金叉','死叉'])
  assert.deepEqual(now.rows.map(r=>r.last.age),[2,3,3])
  assert.equal(now.rows[1].cross,null)
  assert.deepEqual(indicatorReadout(data,36).rows.map(r=>r.cross),[null,'金叉','死叉'])
  assert(indicatorReadout(data,35).rows.every(r=>!r.last))
  data.macd[1][39]=0
  assert.equal(indicatorReadout(data).rows[1].cross,null)
})
test('缺值不穿过断点找交叉，单项缺失不污染另外两项',()=>{
  const data=series()
  data.macd[1][36]=.1
  data.macd[1][37]=null
  data.kdj[0]=[]
  const view=indicatorReadout(data)
  assert.equal(view.summary,'数据未齐')
  assert.equal(view.rows[1].last,null)
  assert.deepEqual(view.rows.map(r=>r.ready),[true,true,false])
  assert.equal(indicatorReadout(data,37).rows[1].label,'数据缺失')
  data.averages[0][39]+=1e-14
  assert.equal(indicatorReadout(data).rows[0].cross,null)
})
test('历史标线与缩放范围联动，不影响最新图的缩放和指标切换',()=>{
  const data=series(150)
  const focus=chartOptions(data,'KDJ',4,{start:70,end:100})
  assert.equal(focus.series[0].markLine.data[0].xAxis,data.bars[4].t)
  assert.equal(focus.dataZoom[0].start,0)
  assert.equal(focus.dataZoom[0].end,30)
  const current=chartOptions(data,'MACD',149,{start:0,end:30})
  assert.equal(current.series[0].markLine,undefined)
  assert.equal(current.dataZoom[0].end,100)
  assert.equal(chartOptions(data,'MACD',undefined,{start:15,end:60}).dataZoom[0].start,15)
})
