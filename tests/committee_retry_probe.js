// Offline browser-entry regression: real page functions, no network, model or database.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync(process.argv[2], 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1]
  .replace("window.addEventListener('hashchange',route);route();status();setInterval(status,5000);", '');

function harness() {
  const elements = new Map(), posts = [], timers = new Map(), errors = [], toasts = [];
  let timerId = 0, rows = [], rootWrites = 0;
  const gets = [];
  // Build only the row boundaries used by the real page; tests read the real rendered
  // attributes/handlers instead of supplying the result the page is expected to paint.
  function mountRows(markup) {
    rows.forEach(row => {row.isConnected = false;});
    rows = [...markup.matchAll(/<tr\b([^>]*)>([\s\S]*?)<\/tr>/g)].filter(m => /data-candidate=/.test(m[1])).map(m => {
      const dataset = Object.fromEntries([...m[1].matchAll(/data-([a-z-]+)="([^"]*)"/g)].map(x =>
        [x[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase()), x[2]]));
      const part = (area, initial) => {
        const item = {innerHTML: initial || ''};
        return [area, item];
      };
      const cells = Object.fromEntries([
        part('[data-review-status]', m[2].match(/<td data-review-status[^>]*>([\s\S]*?)<\/td>/)?.[1]),
        part('[data-review-action]', m[2].match(/<span data-review-action[^>]*>([\s\S]*?)<\/span>/)?.[1]),
      ]);
      return {dataset, isConnected: true, querySelector: k => cells[k] || null};
    });
  }
  function element(selector) {
    if (elements.has(selector)) return elements.get(selector);
    let markup = '';
    const item = {disabled: false, className: '', dataset: {}, style: {},
      classList: {toggle() {}, add() {}, remove() {}}, matches: () => false,
      get innerHTML() {return markup;}, set innerHTML(value) {
        markup = String(value);
        if (selector === '#app') {rootWrites++; mountRows(markup);}
      },
      get textContent() {return markup.replace(/<[^>]*>/g, '');},
      set textContent(value) {markup = String(value);},
    };
    elements.set(selector, item); return item;
  }
  const failed = {id: 64, ts: 1796022499, ts_str: '11-30 15:08:19', symbol: 'sh603109', name: '测试股票',
    account: 'paper', intent: 'open', mode: 'builtin', status: 'error', error: 'fixture 402', opinions: [], final: {}};
  const base = {
    '/api/screen?account=paper': {running: false, account: 'paper', latest: {ts: '11-30 15:08',
      stats: {style: 'momentum', universe: 100, passed: 10, seconds: 1, dropped: {}},
      candidates: [{symbol: failed.symbol, name: failed.name, rank: 1, industry: '测试行业', score: 8,
        price: 16, pct: 2, reasons: ['fixture candidate']}] }},
    '/api/committee?account=paper': [failed],
    '/api/committee/64': failed,
    '/api/committee/74': {...failed, id: 74, status: 'running', error: null,
      progress: {step: 1, total: 8, elapsed: 2, stage: 'fixture 新审核准备档案'}},
    '/api/overview': {accounts: {paper: {positions: []}, live: {positions: []}}},
    '/api/regime': {error: 'fixture unavailable'},
    '/api/emotion': {error: 'fixture unavailable'},
  };
  const response = (data, status = 200) => ({status, ok: status >= 200 && status < 300, json: async () => data});
  const context = vm.createContext({
    AbortController, DOMException, URLSearchParams, Date, Promise,
    document: {querySelector: element, querySelectorAll: selector => selector === 'tr[data-candidate]' ? rows : [], hidden: false,
      body: {dataset: {}, classList: {toggle() {}}}, activeElement: element('active'), addEventListener() {}},
    window: {addEventListener() {}}, location: {hash: '#screen', search: '', replace(value) {this.hash = value;}},
    localStorage: {getItem: () => null, setItem() {}},
    console: {error(error) {errors.push(String(error));}}, fixtureToasts: toasts,
    setTimeout(fn, delay) {const id = ++timerId; timers.set(id, {fn, delay}); return id;},
    clearTimeout(id) {timers.delete(id);}, setInterval() {return ++timerId;}, clearInterval() {},
    fetch(path, options = {}) {
      if ((options.method || 'GET') === 'GET') {
        gets.push(path);
        if (!Object.hasOwn(base, path)) throw new Error('Unexpected offline GET: ' + path);
        return Promise.resolve(response(base[path]));
      }
      return new Promise((resolve, reject) => {posts.push({path, options, resolve, reject});});
    },
  });
  vm.runInContext(script, context);
  const run = source => vm.runInContext(source, context);
  run("page='screen';ACCT='paper';viewEpoch=1;viewAbort=new AbortController();toast=(message)=>fixtureToasts.push(String(message));");
  const flush = async () => {for (let n = 0; n < 40; n++) await Promise.resolve();};
  const prepareButton = (label = '重试审核') => {const button = element('#fixtureButton'); button.textContent = label; button.closest = selector => selector === 'tr[data-candidate]' ? rows[0] || null : null; return button;};
  const click = (retry = true) => run("toCommittee('sh603109',$('#fixtureButton')" + (retry ? ',64' : '') + ')');
  return {run, flush, posts, gets, element, errors, toasts, prepareButton, click, failed, base,
    row: () => rows[0], rootWrites: () => rootWrites,
    list: run => {base['/api/committee?account=paper'] = [run];},
    poll: async () => {await run('pageScreen(false)'); await flush();},
    respond(request, data, status = 200) {request.resolve(response(data, status));},
    async candidateMarkup() {await run('pageScreen(true)'); await flush(); return element('#app').innerHTML;},
    async errorMarkup() {run("page='committee';RUN_SIG='';"); await run('showRun(64)'); await flush(); return element('#cdetail').innerHTML;},
  };
}

async function observe() {
  const h = harness();
  console.log('EXPLICIT_RETRY_BUTTON=' + (await h.candidateMarkup()).includes('重试审核'));
  console.log('ERROR_DETAIL_RETRY=' + (await h.errorMarkup()).includes('重试审核'));
  h.run("page='screen';location.hash='#screen';CUR_RUN=null;"); await h.candidateMarkup(); h.prepareButton();
  const writes = h.rootWrites();
  const operations = [h.click(), h.click()]; await h.flush();
  console.log('DUPLICATE_POSTS=' + h.posts.length);
  console.log('REQUEST_PATH=' + (h.posts[0]?.path || 'none'));
  for (const request of h.posts) h.respond(request, {started: true, run_id: 74, status: 'running'});
  await Promise.all(operations); await h.flush();
  console.log('AFTER_RETRY_ROUTE=' + String(h.run('location.hash')).replace(/^#/, ''));
  console.log('AFTER_RETRY_ROOT_REWRITES=' + (h.rootWrites() - writes));
  console.log('INLINE_PROGRESS_LINK=' + !!h.row()?.querySelector('[data-review-action]')?.innerHTML.includes('viewCommittee(74)'));
}

async function suite() {
  {
    const h = harness();
    const candidates = await h.candidateMarkup();
    assert.match(candidates, /重试审核/);
    assert.match(candidates, /toCommittee\('sh603109',this,\s*64\)/);
    const detail = await h.errorMarkup();
    assert.match(detail, /重试审核/);
    assert.match(detail, /toCommittee\('sh603109',this,\s*64\)/);
    const running = h.run("committeeAction('sh603109',{id:74,status:'running'})");
    assert.match(running, /查看进度/); assert.match(running, /viewCommittee\(74\)/);
    assert.doesNotMatch(running, /重试审核/);
    console.log('ERROR_ROW_AND_DETAIL_RETRY_BUTTONS=true');
  }
  {
    const h = harness(); await h.candidateMarkup(); h.prepareButton();
    const writes = h.rootWrites(), row = h.row();
    const first = h.click(), second = h.click(); await h.flush();
    assert.equal(h.posts.length, 1, 'double clicking same row must not submit two requests');
    assert.equal(h.posts[0].path, '/api/committee/retry');
    assert.deepEqual(JSON.parse(h.posts[0].options.body), {run_id: 64, account: 'paper'});
    h.respond(h.posts[0], {started: true, run_id: 74, status: 'running'});
    await Promise.all([first, second]); await h.flush();
    assert.equal(h.run('CUR_RUN'), null); assert.equal(h.run('location.hash'), '#screen');
    assert.equal(h.rootWrites(), writes, 'do not replace table or reset its scroll on retry');
    assert.equal(h.row(), row); assert.equal(row.dataset.runId, '74');
    assert.match(row.querySelector('[data-review-status]').innerHTML, /开会中/);
    const action = row.querySelector('[data-review-action]').innerHTML;
    assert.match(action, /查看进度/); assert.doesNotMatch(action, /重试审核/);
    // Execute the actual action rendered into this row.
    h.run(action.match(/onclick="([^"]+)"/)[1]);
    assert.equal(h.run('CUR_RUN'), 74); assert.match(h.run('location.hash'), /committee$/);
    assert.equal(h.posts.length, 1, 'opening progress must not submit another review');
    console.log('RETRY_STAYS_INLINE_UNTIL_EXPLICIT_DETAILS=true');
  }
  {
    const h = harness(); await h.errorMarkup(); h.prepareButton();
    const operation = h.click(); await h.flush();
    h.respond(h.posts[0], {started: true, run_id: 74, status: 'running'});
    await operation; await h.flush();
    assert.equal(h.run('CUR_RUN'), 74);
    assert.match(h.element('#cdetail').innerHTML, /#74/);
    assert.match(h.element('#cdetail').innerHTML, /fixture 新审核准备档案/);
    assert.equal(h.posts.length, 1);
    console.log('DETAIL_RETRY_DISPLAYS_NEW_PROGRESS=true');
  }
  {
    const h = harness(); await h.candidateMarkup(); const button = h.prepareButton();
    const operation = h.click(); await h.flush();
    h.posts[0].reject(new Error('fixture failed <img src=x>'));
    await operation; await h.flush();
    assert.equal(button.disabled, false); assert.equal(button.textContent, '重试审核');
    assert.ok(h.toasts.some(message => message.includes('fixture failed')));
    assert.ok(h.toasts.every(message => !message.includes('<img src=x>')), 'error text escaped');
    const retry = h.click(); await h.flush(); assert.equal(h.posts.length, 2, 'failed request permits retry');
    h.respond(h.posts[1], {started: true, run_id: 75, status: 'running'});
    await retry; assert.equal(h.run('CUR_RUN'), null); assert.equal(h.row().dataset.runId, '75');
    console.log('FAILURE_RESTORES_LABEL_AND_ALLOWS_RETRY=true');
  }
  {
    const h = harness(); await h.candidateMarkup(); h.prepareButton();
    const operation = h.click(); await h.flush();
    h.respond(h.posts[0], {started: false, run_id: 74, status: 'approved'});
    await operation; await h.flush();
    assert.equal(h.run('CUR_RUN'), null); assert.equal(h.run('location.hash'), '#screen');
    assert.match(h.row().querySelector('[data-review-status]').innerHTML, /通过/);
    assert.ok(h.toasts.length > 0);
    assert.ok(h.toasts.every(message => !/正在开会|已开会/.test(message)), 'completed existing retry is not running');
    console.log('COMPLETED_RETRY_HAS_ACCURATE_STATUS=true');
  }
  for (const change of ['navigation', 'account']) {
    const h = harness(); await h.candidateMarkup(); h.prepareButton();
    const operation = h.click(); await h.flush();
    h.run(change === 'navigation'
      ? "page='feed';viewEpoch++;CUR_RUN=900;location.hash='#feed';"
      : "ACCT='live';viewEpoch++;CUR_RUN=900;location.hash='#screen';");
    const beforeHash = h.run('location.hash'), beforeToasts = h.toasts.length;
    h.respond(h.posts[0], {started: true, run_id: 74, status: 'running'});
    await operation; await h.flush();
    assert.equal(h.run('CUR_RUN'), 900, change + ' late response cannot overwrite current meeting');
    assert.equal(h.run('location.hash'), beforeHash, change + ' late response cannot force navigation');
    assert.equal(h.toasts.length, beforeToasts, change + ' stale response must not render into new view');
  }
  console.log('STALE_NAVIGATION_AND_ACCOUNT_RESPONSES_IGNORED=true');
  {
    const h = harness(); await h.candidateMarkup(); h.prepareButton('加急审核');
    const operation = h.click(false); await h.flush();
    assert.equal(h.posts[0].path, '/api/committee/run');
    assert.deepEqual(JSON.parse(h.posts[0].options.body), {symbol: 'sh603109', account: 'paper'});
    h.respond(h.posts[0], {started: true, run_id: 74}); await operation;
    assert.equal(h.run('CUR_RUN'), null); assert.equal(h.run('location.hash'), '#screen');
    assert.match(h.row().querySelector('[data-review-action]').innerHTML, /viewCommittee\(74\)/);
    console.log('ORDINARY_COMMITTEE_ENTRY_PRESERVED=true');
  }
  {
    // The POST receipt immediately followed by a stale list response must not resurrect
    // the original failed meeting. A newer terminal record settles only this row.
    const h = harness(); await h.candidateMarkup(); h.prepareButton();
    const writes = h.rootWrites(), startGets = h.gets.length;
    const send = h.click(); await h.flush();
    h.respond(h.posts[0], {started: true, run_id: 74, status: 'running'}); await send;
    await h.poll(); // list still contains old failed #64
    const row = h.row(); assert.equal(row.dataset.runId, '74'); assert.equal(row.dataset.runStatus, 'running');
    h.list({...h.failed, id:74, status:'error'}); await h.poll();
    assert.equal(row.dataset.runStatus, 'error');
    assert.match(row.querySelector('[data-review-action]').innerHTML, /toCommittee\('sh603109',this,74\)/);
    assert.equal(h.rootWrites(), writes); assert.equal(h.run('location.hash'), '#screen');
    assert.deepEqual(h.gets.slice(startGets), ['/api/committee?account=paper','/api/committee?account=paper']);
    await h.poll(); assert.equal(h.gets.length, startGets + 2, 'idle rows need no polling requests');
    console.log('POLL_UPDATES_ONLY_RUNNING_ROW_AND_RETRIES_NEW_ID=true');
  }
  {
    const h = harness(); await h.candidateMarkup(); h.prepareButton();
    const send = h.click(); await h.flush();
    h.respond(h.posts[0], {started:false, run_id:74, status:'rejected'}); await send;
    h.list({...h.failed, id:74, status:'running'}); await h.poll();
    assert.equal(h.row().dataset.runStatus, 'rejected', 'older read cannot undo final receipt');
    h.list({...h.failed, id:74, status:'rejected', watch:{kind:'pullback',status:'active',entry:15.65}});
    await h.poll(); assert.match(h.row().querySelector('[data-review-status]').innerHTML, /等回踩 15\.650/);
    console.log('EXISTING_TERMINAL_RECEIPT_RECONCILES_WITH_WATCH=true');
  }
  console.log('ALL_COMMITTEE_RETRY_UI_ASSERTIONS_PASSED=true');
}

(process.argv.includes('--observe') ? observe() : suite()).catch(error => {
  console.error(error.stack || error); process.exitCode = 1;
});
