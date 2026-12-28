const assert = require('node:assert/strict');
const fs = require('node:fs');

const template = fs.readFileSync('webui/templates/stock_analysis_home.html', 'utf8');
const c6Page = fs.readFileSync('webui/templates/c6_research.html', 'utf8');
const app = fs.readFileSync('webui/robyn_app.py', 'utf8');

assert.match(template, /id="uiActionTriggerRail"/);
assert.match(template, /id="uiActionTriggerPanel" hidden/);
assert.match(template, /document\.addEventListener\('click',[\s\S]*?\}, true\)/);
assert.match(template, /fetch\('\/api\/ui-action-triggers\/trigger'/);
assert.match(template, /startQuickReviewBtn: 'single_review'/);
assert.match(template, /eodCollectorRunNowBtn: 'eod_manual'/);
assert.match(template, /watchlistFreezeRunBtn: 'watchlist_freeze_manual'/);
assert.match(template, /loadUiActionTriggers\(\)\.catch/);
assert.match(template, /uiActionTriggerCount\.textContent = '未知'/);
assert.match(template, /今日有 \$\{todayCount\} 项功能记录到手动或定时触发/);
assert.match(template, /今日暂无手动或定时触发记录/);
assert.doesNotMatch(template, /请先登录账户|登录成功后再检查当前账户/);
assert.match(template, /generation !== uiActionTriggerLoadGeneration/);
assert.match(template, /quickWatchlistRequest \+= 1/);
assert.match(template, /if \(event\.isTrusted === false\) return;/);
assert.match(c6Page, /本机单用户数据目录/);
assert.doesNotMatch(c6Page, /HttpOnly Cookie|c6DailyAuthLogin|c6DailyAuthLogout/);
assert.match(app, /@_native_get\("\/api\/ui-action-triggers"\)/);
assert.match(app, /@_native_post\("\/api\/ui-action-triggers\/trigger"\)/);
assert.match(app, /remote_write_route_is_authorized/);
assert.match(app, /"eod_scheduled"/);
assert.match(app, /"watchlist_freeze_scheduled"/);
assert.match(app, /"\/api\/watchlist\/quick"/);

console.log('ui action trigger regression passed');
