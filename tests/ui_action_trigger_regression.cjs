const assert = require('node:assert/strict');
const fs = require('node:fs');

const template = fs.readFileSync('webui/templates/stock_analysis_home.html', 'utf8');
const app = fs.readFileSync('webui/robyn_app.py', 'utf8');

assert.match(template, /id="uiActionTriggerRail"/);
assert.match(template, /id="uiActionTriggerPanel" hidden/);
assert.match(template, /document\.addEventListener\('click',[\s\S]*?\}, true\)/);
assert.match(template, /fetch\('\/api\/ui-action-triggers\/trigger'/);
assert.match(template, /startQuickReviewBtn: 'single_review'/);
assert.match(template, /eodCollectorRunNowBtn: 'eod_manual'/);
assert.match(template, /watchlistFreezeRunBtn: 'watchlist_freeze_manual'/);
assert.match(template, /loadUiActionTriggers\(\)\.catch/);
assert.match(app, /@_native_get\("\/api\/ui-action-triggers"\)/);
assert.match(app, /@_native_post\("\/api\/ui-action-triggers\/trigger"\)/);
assert.match(app, /"eod_scheduled"/);
assert.match(app, /"watchlist_freeze_scheduled"/);

console.log('ui action trigger regression passed');
