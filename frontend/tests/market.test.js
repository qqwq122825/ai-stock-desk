import test from 'node:test'
import assert from 'node:assert/strict'
import {parseSymbol,stockData,chartOptions} from '../src/market.js'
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
  assert.deepEqual(calls,[['/api/watchlist','GET'],['/api/stock/sh600694?period=day&count=120','GET']])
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
