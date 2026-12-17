const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const html = fs.readFileSync(path.join(__dirname, '../webui/templates/stock_analysis_home.html'), 'utf8');
const start = html.indexOf('        let watchAutoArchiveLoadSequence');
const end = html.indexOf('        async function watchSamples(', start);
assert.ok(start >= 0 && end > start);
assert.match(html, /id="watchAutoArchive" type="checkbox" disabled/);
const toggle = {checked: false, disabled: true};
const status = {textContent: ''};
const calls = [];
let response = {enabled: false, global_enabled: true};
const context = vm.createContext({
  $: selector => selector === '#watchAutoArchive' ? toggle : status,
  requestJson: async (url, options) => { calls.push({url, options}); return response; },
  setToast: () => {},
});
vm.runInContext(html.slice(start, end), context);
(async () => {
  await context.loadWatchAutoArchive();
  assert.equal(toggle.checked, false);
  assert.equal(toggle.disabled, false);
  assert.match(status.textContent, /未启用/);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].options, undefined);
  toggle.checked = true;
  response = {enabled: true, global_enabled: false};
  await context.saveWatchAutoArchive();
  assert.equal(calls[1].options.method, 'POST');
  assert.equal(JSON.parse(calls[1].options.body).enabled, true);
  assert.equal(calls[2].options, undefined);
  assert.match(status.textContent, /总开关关闭/);
  console.log('watchlist auto archive UI regression passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
