<script setup>
import {computed} from 'vue'
import {paperBrief} from '../paper-brief.js'
const props=defineProps({auto:Object,system:Object,stale:Boolean})
const brief=computed(()=>paperBrief(props.auto,props.system,props.stale))
const first=computed(()=>brief.value?.items[0])
const recovery=computed(()=>brief.value?.balanceReview)
const review=computed(()=>brief.value?.recheck)
const trade=computed(()=>brief.value?.trade)
</script>
<template>
  <section class="paper-brief" aria-label="决策速览" v-if="brief">
    <div class="brief-cell">
      <div class="brief-head"><h2>决策速览</h2><a href="/?tools=paper#feed">全部记录 →</a></div>
      <template v-if="first">
        <strong :class="first.tone">{{first.title}}</strong>
        <span class="meta">{{first.at}} · 决策 #{{first.id}}</span>
        <p v-if="first.reason" class="brief-reason">判断：{{first.reason}}</p>
        <details><summary>查看最近 {{brief.items.length}} 条回执</summary>
          <article v-for="(a,i) in brief.items" :key="i">
            <span class="meta">{{a.at}} · #{{a.id}}</span>
            <a :href="a.link">{{a.title}} →</a>
            <p v-if="a.reason">{{a.reason}}</p>
            <a v-if="a.symbol" :href="'#paper/market/'+a.symbol">{{a.symbol}} 行情</a>
          </article>
        </details>
      </template>
      <p v-else>{{brief.empty}}</p>
    </div>
    <div class="brief-cell">
      <div class="brief-head"><h2>上次自动成交</h2><a href="#paper/holdings">核对成交 →</a></div>
      <template v-if="trade">
        <strong>{{trade.name}} · {{trade.side}}</strong>
        <span class="meta">{{trade.at}} · {{trade.source}}</span>
        <p>{{trade.quantity}}</p>
        <p v-if="trade.note" class="brief-reason">{{trade.note}}</p>
      </template>
      <p v-else>{{brief.tradeEmpty}}</p>
    </div>
    <div class="brief-cell">
      <div class="brief-head"><h2>模型调用 <span class="meta">全系统 · {{brief.usage}}</span></h2><a href="#paper/usage">用量 →</a></div>
      <div class="channel" v-for="c in brief.channels" :key="c.name">
        <span>{{c.name}}</span><b :class="c.tone">{{c.label}}</b><span class="meta">{{c.at}}</span>
        <small v-if="c.previous">上次 402：{{c.previous}}</small>
      </div>
      <p v-if="stale" class="warn">上次快照，暂不能确认恢复进度。</p>
      <p v-else-if="brief.balance" class="warn">请检查模型额度。后续巡检按新行情判断，不补发旧指令。</p>
      <p v-else class="meta">接口成功不等于审核通过或成交。</p>
      <p v-if="brief.balanceUnavailable" class="warn">额度复审记录暂不可用，请稍后核对。</p>
      <a v-if="brief.check" href="#paper/screen">收盘任务计划复查：{{brief.check}} →</a>
    </div>
    <div class="review-strip" v-if="review">
      <div>
        <h3>到期复核 · <a :href="'#paper/market/'+review.symbol">{{review.symbol}}</a></h3>
        <span class="meta">原批准 #{{review.prior}} · {{review.expired}} 到期</span>
      </div>
      <div>
        <strong :class="review.tone">{{review.title}}</strong>
        <span class="meta" v-if="review.decision">{{review.decision}}<template v-if="review.review"> → {{review.review}}</template></span>
        <p>{{review.detail}}</p>
      </div>
      <a :href="review.link">{{review.link==='#paper/holdings'?'查看成交':'查看审核'}} →</a>
    </div>
    <div class="review-strip balance-review" v-if="recovery">
      <div>
        <h3>额度复审 · <a :href="'#paper/market/'+recovery.symbol">{{recovery.symbol}}</a></h3>
        <span class="meta">今日最近一次 · {{recovery.origin}} #{{recovery.prior}} · {{recovery.failed}} 报 402</span>
      </div>
      <div>
        <strong :class="recovery.tone">{{recovery.title}}</strong>
        <span class="meta" v-if="recovery.decision">{{recovery.decision}}<template v-if="recovery.review"> → {{recovery.review}}</template></span>
        <p>{{recovery.detail}}</p>
      </div>
      <a :href="recovery.link">{{recovery.link==='#paper/holdings'?'查看成交':'查看审核'}} →</a>
    </div>
  </section>
  <p v-else class="brief-missing">决策速览暂不可用，<a href="/?tools=paper#feed">查看决策记录 →</a></p>
</template>
<style scoped>
.paper-brief{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr) minmax(320px,1.1fr);border:1px solid var(--desk-edge);background:var(--desk-panel);border-radius:14px;overflow:hidden;font-size:13px}
.brief-cell{padding:16px 19px;min-width:0;overflow-wrap:anywhere}
.brief-cell+.brief-cell{border-left:1px solid var(--desk-edge)}
.brief-head,.channel{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 10px}
.brief-head{justify-content:space-between;margin-bottom:9px}
.brief-head h2{font-size:15px;margin:0}
.brief-head h2 span{margin-left:4px;font-weight:400}
.paper-brief a,.paper-brief summary,.brief-missing a{color:var(--desk-accent);font-size:12px;cursor:pointer;text-decoration:none}
.paper-brief a:hover,.paper-brief summary:hover{text-decoration:underline}
.paper-brief strong{display:block;font-size:15px;font-weight:600;margin-bottom:2px}
.paper-brief p,.brief-missing{margin:5px 0 0;line-height:1.6;color:#c1d1e4}
.brief-reason{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.channel{margin:6px 0}.channel .meta{margin-left:auto}.channel small{width:100%;color:var(--desk-muted)}
.paper-brief .meta,.brief-missing{color:var(--desk-muted);font-size:12px}
.paper-brief .good{color:#72e2c1}.paper-brief .warn{color:#ffd28a}
.paper-brief details{margin-top:7px}
.paper-brief article{border-top:1px solid var(--desk-edge);margin-top:9px;padding-top:8px}
.paper-brief article .meta{display:block;margin-bottom:3px}
@media(max-width:980px){.paper-brief{grid-template-columns:repeat(2,minmax(0,1fr))}.paper-brief .brief-cell:nth-child(3){grid-column:1/-1;border-left:none;border-top:1px solid var(--desk-edge)}}
@media(max-width:620px){.paper-brief{grid-template-columns:minmax(0,1fr)}.brief-cell{padding:12px 14px}.brief-cell+.brief-cell{border-left:none;border-top:1px solid var(--desk-edge)}.brief-head{margin-bottom:6px}}
.review-strip{grid-column:1/-1;display:grid;grid-template-columns:minmax(215px,1fr) 2.4fr auto;align-items:center;gap:8px 18px;padding:14px 19px;border-top:1px solid var(--desk-edge);background:rgba(111,185,248,.045);overflow-wrap:anywhere}
.review-strip h3{margin:0 0 3px;font-size:14px}
.review-strip h3 a{font-size:14px;font-variant-numeric:tabular-nums}
.review-strip p{margin:0}
.review-strip strong{display:inline;margin-right:9px;font-size:14px}
@media(max-width:720px){.review-strip{grid-template-columns:minmax(0,1fr);padding:14px}.review-strip .meta{display:block}}
</style>
