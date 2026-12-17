// Exercise the actual loaded panel renderers without a browser or network.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../webui/static/lumo_desktop_app.js'), 'utf8');
const start = source.indexOf('function renderSuitePanel(');
const end = source.indexOf('function renderSuiteAi(', start);
assert.ok(start >= 0 && end > start);
const pane = {dataset: {}, innerHTML: ''};
let requests = 0;
const context = {
  document: {getElementById: id => id === 'suitePanePanel' ? pane : null},
  fetch: () => { requests++; throw Error('network forbidden'); },
  html: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;'),
  suiteUnavailableBanner: reason => 'unavailable:' + String(reason || ''),
  suiteStaleBanner: () => 'stale',
  bbpSignalColor: () => '#123456', bbpSignalText: () => 'local signal',
  bbpStyleDetail: value => value, bbpInstallStyleHover: () => {},
  BBP_SCHOOL_ORDER: []
};
vm.createContext(context);
vm.runInContext(source.slice(start, end), context);
const payload = {
  success: true,
  panel: {data_status: 'available', consensus: {score: 62, label: 'LOCAL_ONLY', bull: 2,
    neutral: 1, bear: 0, used: 3, total: 4},
    indicators: [{group: 'technical', label: 'missing evidence', data_status: 'unavailable',
      value_text: 'unavailable'}]},
  analysis_overlay: {quality: 'FOREIGN_SENTINEL', advice: 'FOREIGN_SENTINEL'}
};
switch (process.argv[2]) {
  case 'panel':
    context.renderSuitePanel(payload);
    assert.equal(pane.dataset.rendered, '1');
    assert.match(pane.innerHTML, /LOCAL_ONLY/);
    assert.doesNotMatch(pane.innerHTML, /FOREIGN_SENTINEL/);
    context.renderSuitePanel({success: false, error: 'no evidence'});
    assert.match(pane.innerHTML, /unavailable:no evidence/);
    break;
  case 'overlay':
    assert.match(context.renderPanelOverlay(payload), /bbp-overlay-empty/);
    assert.doesNotMatch(context.renderPanelOverlay(payload), /FOREIGN_SENTINEL/);
    assert.equal(context.triggerPanelOverlay(payload), false);
    break;
  case 'quality':
    context.renderSuitePanel(payload);
    assert.match(pane.innerHTML, /bbp-ind off/);
    assert.match(pane.innerHTML, /missing evidence/);
    assert.doesNotMatch(pane.innerHTML, /FOREIGN_SENTINEL|bbp-overlay-redbar/);
    break;
  default: throw Error('unknown case');
}
assert.equal(requests, 0);
