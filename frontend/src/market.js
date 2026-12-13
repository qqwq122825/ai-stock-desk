export const periods=Object.freeze({day:'日线',week:'周线',month:'月线',m30:'30 分'})
export const isSymbol=s=>typeof s==='string' && /^(sh|sz|bj)\d{6}$/.test(s)
export function parseSymbol(input){
  const code=input.trim().toLowerCase()
  if(isSymbol(code)) return code
  if(!/^\d{6}$/.test(code)) return ''
  return (/^(92|4|8)/.test(code)?'bj':/^[569]/.test(code)?'sh':'sz')+code
}
export function stockData(data,symbol,period){
  if(data?.symbol!==symbol || (data.quote!=null && data.quote.symbol!==symbol))
    throw new Error('行情与所选股票不匹配，已停止展示。')
  const bars=data.kline
  if(!Array.isArray(bars)||!bars.length) throw new Error('暂时没有可用的 K 线。')
  const format=period==='m30'?/^\d{4}-\d\d-\d\d \d\d:\d\d$/:/^\d{4}-\d\d-\d\d$/
  if(bars.some((b,i)=>!format.test(b?.t) || (i && b.t<=bars[i-1].t) ||
      ![b.o,b.h,b.c,b.l].every(n=>Number.isFinite(n)&&n>0) ||
      b.h<Math.max(b.o,b.c) || b.l>Math.min(b.o,b.c) || !Number.isFinite(b.v) || b.v<0))
    throw new Error('K 线时间、价格或成交量异常，未绘制。')
  const line=values=>Array.isArray(values)&&values.length===bars.length&&values.every(n=>n===null||Number.isFinite(n))?values:[]
  return {symbol,quote:data.quote,bars,averages:[line(data.ma5),line(data.ma10),line(data.ma20)],
    macd:[line(data.macd?.hist),line(data.macd?.dif),line(data.macd?.dea)],
    kdj:[line(data.kdj?.k),line(data.kdj?.d),line(data.kdj?.j)]}
}

let loader
export function loadCharts(){
  if(window.echarts) return Promise.resolve(window.echarts)
  if(!loader) loader=new Promise((resolve,reject)=>{
    const script=document.createElement('script')
    script.src='/echarts.min.js'
    script.onerror=()=>{loader=null;reject(new Error('图表组件暂不可用'))}
    script.onload=()=>window.echarts?resolve(window.echarts):script.onerror()
    document.head.appendChild(script)
  })
  return loader
}

export function chartOptions(data,lower){
  const {bars,averages,macd,kdj}=data
  const dates=bars.map(b=>b.t), positive='#fd7387',negative='#30d2a3',colors=['#ffd173','#4dbfff','#ce9afa']
  const line=(name,values,i,axis=0)=>({name,data:values,type:'line',xAxisIndex:axis,yAxisIndex:axis,
    showSymbol:false,lineStyle:{width:1.3},color:colors[i]})
  const columns=(name,values,up)=>({name,type:'bar',xAxisIndex:1,yAxisIndex:1,
    data:values.map((value,i)=>({value,itemStyle:{color:up(i)?positive:negative,opacity:.76}}))})
  const sub=lower==='MACD'?[columns('MACD',macd[0],i=>macd[0][i]>=0),line('DIF',macd[1],1,1),line('DEA',macd[2],0,1)]:
    lower==='KDJ'?kdj.map((v,i)=>line('KDJ'[i],v,i,1)):
    [columns('成交量',bars.map(b=>b.v),i=>bars[i].c>=bars[i].o)]
  return {animation:false,backgroundColor:'transparent',textStyle:{color:'#bac9df'},
    tooltip:{trigger:'axis',renderMode:'richText',confine:true,axisPointer:{type:'cross'},backgroundColor:'#132943',borderColor:'#425d77',textStyle:{fontSize:12,color:'#e3ecfa'}},
    axisPointer:{link:[{xAxisIndex:'all'}]},
    legend:{top:0,left:4,textStyle:{color:'#cbd6e9',fontSize:11},data:['MA5','MA10','MA20',...sub.map(s=>s.name)]},
    grid:[{left:56,right:14,top:44,height:'47%'},{left:56,right:14,top:'67%',bottom:38}],
    xAxis:[0,1].map(i=>({gridIndex:i,type:'category',data:dates,axisLabel:{show:!!i,color:'#a3b3cc',hideOverlap:true,showMaxLabel:false,formatter:v=>v.slice(5)},axisLine:{lineStyle:{color:'#354963'}},axisTick:{show:false}})),
    yAxis:[0,1].map(i=>({gridIndex:i,scale:true,splitNumber:i?2:5,splitLine:{lineStyle:{color:'#243951'}},
      axisLabel:{color:'#a3b3cc',fontSize:10,formatter:v=>Math.abs(v)>=10000?(v/10000).toFixed(1)+'万':String(v)}})),
    dataZoom:[{type:'inside',xAxisIndex:[0,1],start:Math.max(0,100-6000/bars.length),end:100}],
    series:[{type:'candlestick',name:'价格',data:bars.map(b=>[b.o,b.c,b.l,b.h]),itemStyle:{color:positive,color0:negative,borderColor:positive,borderColor0:negative}},
      ...averages.map((values,i)=>line(['MA5','MA10','MA20'][i],values,i)),...sub]}
}
