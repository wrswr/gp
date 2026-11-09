const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const node = () => ({value: '', checked: false, hidden: false, disabled: false,
  textContent: '', events: {}, addEventListener(n, f) { this.events[n] = f; }});
const elements = Object.fromEntries(['account_name', 'token', 'clear_token', 'single_stock_enabled',
  'daily_symbol_limit', 'daily_query_limit'].map(k => [k, node()]));
const save = node(); save.disabled = true;
const form = {...node(), elements, querySelector: () => save,
  reset() { for (const e of Object.values(elements)) { e.value = ''; e.checked = false; } }};
const ids = {jvquantSettingsForm: form, jvquantStatus: node(), jvquantLogin: node(),
  jvquantLogout: node(), jvquantAppUser: node(), jvquantAppPassword: node()};
let calls = [], failed = false;
const settings = {token_masked: '已保存', account_name: '<test>', single_stock_enabled: false,
  daily_symbol_limit: 10, daily_query_limit: 20};
const fakeFetch = async (url, options) => {
    calls.push({url, options});
    return {ok: !failed, status: failed ? 401 : 200, json: async () => failed ? {success: false} :
      url.includes('login') ? {success: true, access_token: 'fixture-session'} : {success: true, settings}};
};
const window = {fetch: fakeFetch, location: {href: 'https://app.test/desktop/settings', origin: 'https://app.test'}};
const storage = new Map();
vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../webui/static/lumo_jvquant_settings.js'), 'utf8'), {
  document: {getElementById: id => ids[id]}, window, URL, Headers,
  sessionStorage: {getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v), removeItem: k => storage.delete(k)}
});
(async () => {
  assert.equal(calls.length, 0, 'no automatic requests or supplier calls');
  await ids.jvquantLogin.events.click();
  assert.equal(calls[1].options.headers.Authorization, 'Bearer fixture-session');
  assert.equal(elements.account_name.value, '<test>');
  elements.token.value = 'fixture-new-secret';
  await form.events.submit({preventDefault() {}});
  assert.equal(JSON.parse(calls[2].options.body).token, 'fixture-new-secret');
  assert.equal(elements.token.value, '');
  assert.equal(save.disabled, false);
  assert.ok(![...storage.values()].join('').includes('fixture-new-secret'));
  settings.single_stock_enabled = true;
  await form.events.submit({preventDefault() {}});
  const start = calls.length;
  await window.fetch('/api/stock-kline/600519?period=daily');
  assert.ok(calls[start].url.includes('jvquant_fallback=1'));
  assert.equal(calls[start].options.headers.get('Authorization'), 'Bearer fixture-session');
  for (const [url, options] of [['/api/batch-analysis/start', {method:'POST'}],
    ['/api/stock-analysis-suite/600519/ai', {method:'POST'}],
    ['https://other.test/api/stock-kline/600519', {}]]) {
    await window.fetch(url, options);
    assert.equal(calls.at(-1).url, url);
    assert.equal(calls.at(-1).options.headers, undefined);
  }
  failed = true;
  await form.events.submit({preventDefault() {}});
  assert.ok(ids.jvquantStatus.textContent.includes('保存失败'));
  const expiredStart = calls.length;
  await window.fetch('/api/stock-kline/600519');
  assert.equal(calls.length, expiredStart + 2);
  assert.equal(calls.at(-1).url, '/api/stock-kline/600519');
  assert.equal(calls.at(-1).options.headers, undefined);
  await ids.jvquantLogout.events.click();
  assert.equal(save.disabled, true);
  assert.equal(elements.account_name.value, '');
  console.log('5 scenarios passed: login/read, save/clear, failure, expired-session routing, logout; no supplier calls');
})().catch(e => { console.error(e); process.exitCode = 1; });
