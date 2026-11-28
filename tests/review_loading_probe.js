// Deterministic browser-entry regression: no DOM library, sockets, model, or database.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const html = fs.readFileSync(process.argv[2], 'utf8');
const script = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/g)].at(-1)[1]
  .replace("window.addEventListener('hashchange',route);route();status();setInterval(status,5000);", '');

function harness({ignoreAbort = false} = {}) {
  const elements = new Map(), requests = [], errors = [], timers = new Map();
  let sequence = 0;
  function element(selector) {
    if (elements.has(selector)) return elements.get(selector);
    let markup = '';
    const item = {
      className: '', style: {}, dataset: {}, disabled: false,
      classList: {toggle() {}, add() {}, remove() {}}, matches: () => false,
      get innerHTML() {return markup;},
      set innerHTML(value) {
        markup = String(value);
        if (selector === '#app') {
          for (const match of markup.matchAll(/id="([^"]+)"[^>]*>([^<]*)/g)) {
            elements.delete('#' + match[1]);
            element('#' + match[1]).innerHTML = match[2];
          }
        }
      },
      get textContent() {return markup.replace(/<[^>]*>/g, '');},
      set textContent(value) {markup = String(value);},
    };
    elements.set(selector, item);
    return item;
  }
  const response = (data, status = 200) => ({status, ok: status >= 200 && status < 300, json: async () => data});
  const base = {
    '/api/overview': {accounts: {paper: {positions: [], equity: 100000, cash: 100000}}},
    '/api/plans': {active: [], closed: []},
    '/api/trades?account=paper': [],
  };
  const context = vm.createContext({
    AbortController, DOMException, URLSearchParams, Date, Promise,
    document: {querySelector: element, querySelectorAll: () => [], hidden: false,
      body: {dataset: {}, classList: {toggle() {}}}, activeElement: element('active'), addEventListener() {}},
    window: {addEventListener() {}},
    location: {hash: '#book', search: '', replace(value) {this.hash = value;}},
    localStorage: {getItem: () => null, setItem() {}},
    console: {error(error) {errors.push(String(error));}},
    setTimeout(fn, delay) {const id = ++sequence; timers.set(id, {fn, delay, interval: false}); return id;},
    clearTimeout(id) {timers.delete(id);},
    setInterval(fn, delay) {const id = ++sequence; timers.set(id, {fn, delay, interval: true}); return id;},
    clearInterval(id) {timers.delete(id);},
    fetch(path, options = {}) {
      if (Object.hasOwn(base, path)) return Promise.resolve(response(base[path]));
      return new Promise((resolve, reject) => {
        const request = {path, options, resolve, reject}; requests.push(request);
        if (!ignoreAbort && options.signal) {
          const abort = () => reject(new DOMException('fixture cancellation', 'AbortError'));
          if (options.signal.aborted) abort();
          else options.signal.addEventListener('abort', abort, {once: true});
        }
      });
    },
  });
  vm.runInContext(script, context);
  const run = source => vm.runInContext(source, context);
  run("page='book';viewEpoch=1;viewAbort=new AbortController();");
  const flush = async () => {for (let n = 0; n < 40; n++) await Promise.resolve();};
  const refresh = async () => {run('pageBook()'); await flush();};
  const reviews = () => requests.filter(request => request.path.startsWith('/api/review?'));
  const cards = () => ({check: element('#rvCheck').textContent, out: element('#rvOut').textContent});
  function fireTimeout(delay) {
    const matches = [...timers].filter(([, t]) => !t.interval && t.delay === delay);
    assert.ok(matches.length, 'expected an active timeout of ' + delay + 'ms');
    for (const [id, timer] of matches) {timers.delete(id); timer.fn();}
  }
  return {run, flush, refresh, reviews, cards, element, requests, errors, timers, fireTimeout,
    respond(request, data, status = 200) {request.resolve(response(data, status));}};
}

function result(label) {
  const empty = () => ({n: 0, avg_ret1: null, avg_ret3: null, avg_ret5: null, hit_up8: 0});
  return {check: {ready: false, advice: label + ' CHECK', checks: [{ok: false, name: 'fixture', value: '1'}], closed: 0},
    outcomes: {verdict: label + ' OUT', stats: {approved: empty(), wait: empty(), rejected: empty(), unreviewed: empty()}, missed: [], dodged: []}};
}

async function observe() {
  const h = harness();
  await h.refresh();
  console.log('INITIAL_REVIEW_REQUESTS=' + h.reviews().length);
  await h.refresh();
  console.log('SECOND_RENDER_REVIEW_REQUESTS=' + h.reviews().length);
  h.reviews().at(-1).reject(new Error('fixture timeout'));
  await h.flush();
  const failed = h.cards();
  console.log('AFTER_FAILURE=' + JSON.stringify(failed));
  await h.refresh();
  const refreshed = h.cards();
  console.log('AFTER_REFRESH=' + JSON.stringify(refreshed));
  console.log('FINAL_REVIEW_REQUESTS=' + h.reviews().length);
  console.log('BOTH_ERRORS_VISIBLE=' + [failed.check, failed.out].every(value => value.includes('fixture timeout')));
  console.log('ERRORS_PRESERVED=' + (failed.check === refreshed.check && failed.out === refreshed.out));
}

async function suite() {
  {
    const h = harness();
    await h.refresh(); await h.refresh();
    assert.equal(h.reviews().length, 1, '15s page redraw must not duplicate in-flight review');
    h.reviews()[0].reject(new Error('fixture failure <img src=x>'));
    await h.flush();
    for (const id of ['#rvCheck', '#rvOut']) {
      assert.match(h.element(id).textContent, /fixture failure/);
      assert.match(h.element(id).innerHTML, /重试|重新/);
      assert.ok(!h.element(id).innerHTML.includes('<img src=x>'), 'error text must be escaped');
    }
    const before = h.cards(); await h.refresh();
    assert.deepEqual(h.cards(), before, 'auto refresh must preserve error instead of loading placeholder');
    assert.equal(h.reviews().length, 1, 'failure must not cause 15s retry loop');
    console.log('SINGLE_REQUEST_AND_BOTH_ERRORS=true');
  }
  {
    const h = harness(); await h.refresh();
    h.respond(h.reviews()[0], result('OLD')); await h.flush();
    await h.refresh();
    assert.equal(h.reviews().length, 1);
    assert.match(h.cards().check, /OLD CHECK/); assert.match(h.cards().out, /OLD OUT/);
    h.run('loadBookReview(true);loadBookReview(true)'); await h.flush();
    assert.equal(h.reviews().length, 2, 'manual retries must share the in-flight request');
    assert.match(h.cards().check, /OLD CHECK/); assert.match(h.cards().out, /OLD OUT/);
    h.respond(h.reviews()[1], result('NEW')); await h.flush();
    assert.match(h.cards().check, /NEW CHECK/); assert.match(h.cards().out, /NEW OUT/);
    assert.equal(h.errors.length, 0);
    console.log('RESULT_PRESERVED_AND_MANUAL_REFRESH=true');
  }
  {
    const h = harness({ignoreAbort: true}); await h.refresh();
    const old = h.reviews()[0]; h.fireTimeout(60000); await h.flush();
    assert.equal(old.options.signal.aborted, true);
    for (const id of ['#rvCheck', '#rvOut']) {
      assert.match(h.element(id).textContent, /超时/);
      assert.match(h.element(id).innerHTML, /重试|重新/);
    }
    await h.refresh(); assert.equal(h.reviews().length, 1);
    h.run('loadBookReview(true)'); await h.flush(); assert.equal(h.reviews().length, 2);
    h.respond(h.reviews()[1], result('RETRY')); await h.flush();
    h.respond(old, result('STALE')); await h.flush();
    assert.match(h.cards().check, /RETRY CHECK/);
    assert.doesNotMatch(h.cards().out, /STALE/);
    assert.ok(![...h.timers.values()].some(timer => timer.delay === 60000), 'completed request clears deadline');
    console.log('TIMEOUT_RETRY_AND_LATE_RESPONSE=true');
  }
  {
    const h = harness({ignoreAbort: true}); await h.refresh(); const stale = h.reviews()[0];
    h.run("PAGES.feed=[async()=>{$('#app').innerHTML='FEED'},0];location.hash='#feed';route();");
    await h.flush(); assert.equal(stale.options.signal.aborted, true);
    h.run("location.hash='#book';route();"); await h.flush();
    assert.equal(h.reviews().length, 2);
    h.respond(stale, result('STALE')); await h.flush();
    assert.equal(h.run('bookReview.loading'), true, 'old finally must not clear the current request state');
    assert.doesNotMatch(h.cards().check, /STALE/);
    h.respond(h.reviews()[1], result('CURRENT')); await h.flush();
    assert.match(h.cards().check, /CURRENT CHECK/); assert.doesNotMatch(h.cards().out, /STALE/);
    assert.equal(h.errors.length, 0, 'route cancellation should not report a failure');
    console.log('ROUTE_ABORT_AND_STALE_VIEW_GUARD=true');
  }
  {
    const h = harness();
    h.run("var explicitController=new AbortController();var directError='';api('/fixture',{signal:explicitController.signal,timeoutMs:60000}).catch(e=>directError=e.name);explicitController.abort();");
    await h.flush(); assert.equal(h.run('directError'), 'AbortError');
    assert.equal(h.requests[0].options.signal.aborted, true);
    assert.ok(![...h.timers.values()].some(timer => timer.delay === 60000));
    console.log('API_EXPLICIT_ABORT_CLEANS_TIMER=true');
  }
  {
    const h = harness(); await h.refresh();
    h.respond(h.reviews()[0], {error: 'fixture unavailable'}, 503); await h.flush();
    assert.match(h.cards().check, /fixture unavailable/); assert.match(h.cards().out, /fixture unavailable/);
    console.log('HTTP_FAILURE_VISIBLE_IN_BOTH_CARDS=true');
  }
  {
    const h = harness(); await h.refresh();
    h.respond(h.reviews()[0], result('SAVED')); await h.flush();
    h.run('loadBookReview(true)'); await h.flush();
    h.respond(h.reviews()[1], {unexpected: 'fixture invalid data'}); await h.flush();
    for (const id of ['#rvCheck', '#rvOut']) {
      assert.match(h.element(id).textContent, /SAVED/);
      assert.match(h.element(id).textContent, /异常|失败/);
      assert.match(h.element(id).innerHTML, /重试|重新/);
    }
    await h.refresh(); assert.equal(h.reviews().length, 2);
    assert.match(h.cards().check, /SAVED CHECK/);
    assert.equal(h.run('bookReview.loading'), false);
    console.log('INVALID_RESPONSE_PRESERVES_PRIOR_RESULT=true');
  }
  {
    const unhandled = [];
    const onUnhandled = error => unhandled.push(String(error));
    process.on('unhandledRejection', onUnhandled);
    try {
      for (const field of ['checks', 'missed', 'dodged']) {
        const h = harness(); await h.refresh();
        h.respond(h.reviews()[0], result('SAVED')); await h.flush();
        const malformed = result('INVALID');
        if (field === 'checks') malformed.check.checks = [null];
        else malformed.outcomes[field] = [null];
        const operation = h.run('loadBookReview(true)'); await h.flush();
        h.respond(h.reviews()[1], malformed);
        await assert.doesNotReject(operation, field + ' must not throw from render/finally');
        await h.flush();
        assert.equal(h.run('bookReview.data.check.advice'), 'SAVED CHECK', field + ' must not replace cached data');
        assert.equal(h.run('bookReview.loading'), false);
        for (const id of ['#rvCheck', '#rvOut']) {
          assert.match(h.element(id).textContent, /SAVED/);
          assert.match(h.element(id).textContent, /响应格式异常/);
          assert.match(h.element(id).innerHTML, /重试|重新/);
          assert.ok(!h.element(id).innerHTML.includes('disabled'), 'retry must remain enabled');
        }
        const failed = h.cards(); await h.refresh();
        assert.deepEqual(h.cards(), failed);
        assert.equal(h.reviews().length, 2);
        const retry = h.run('loadBookReview(true)'); await h.flush();
        assert.equal(h.reviews().length, 3);
        h.respond(h.reviews()[2], result('RECOVERED'));
        await assert.doesNotReject(retry); await h.flush();
        assert.match(h.cards().check, /RECOVERED CHECK/);
        assert.match(h.cards().out, /RECOVERED OUT/);
        assert.equal(h.run('bookReview.error'), '');
        assert.equal(h.errors.length, 0);
      }
      await new Promise(resolve => setImmediate(resolve));
      assert.deepEqual(unhandled, [], 'malformed nested rows must not produce an unhandled rejection');
      console.log('NESTED_MALFORMED_ROWS_RETRY_WITHOUT_UNHANDLED=true');
    } finally {
      process.removeListener('unhandledRejection', onUnhandled);
    }
  }
  {
    const h = harness({ignoreAbort: true}); await h.refresh();
    let finishBody;
    h.reviews()[0].resolve({status: 200, ok: true, json: () => new Promise(resolve => {finishBody = resolve;})});
    await h.flush(); h.fireTimeout(60000); await h.flush();
    assert.match(h.cards().check, /超时/); assert.match(h.cards().out, /超时/);
    finishBody(result('LATE_BODY')); await h.flush();
    assert.doesNotMatch(h.cards().check, /LATE_BODY/);
    assert.equal(h.run('bookReview.loading'), false);
    console.log('RESPONSE_BODY_DEADLINE=true');
  }
  console.log('ALL_REVIEW_LOADING_ASSERTIONS_PASSED=true');
}

(process.argv.includes('--observe') ? observe() : suite()).catch(error => {
  console.error(error.stack || error); process.exitCode = 1;
});
