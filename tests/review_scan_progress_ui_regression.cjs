const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(
  require('node:path').join(__dirname, '../webui/templates/stock_analysis_home.html'),
  'utf8',
);
const start = source.indexOf('        function marketScanStatusText(');
const end = source.indexOf('        function syncStockPushScanButton(', start + 1);
assert.ok(start >= 0 && end > start, 'status formatter boundaries');

const context = vm.createContext({});
vm.runInContext(
  source.slice(start, end) + '\nthis.marketScanStatusText = marketScanStatusText;',
  context,
);

const liveText = context.marketScanStatusText({
  status: 'running',
  progress: {
    kind: 'watchlist_daily_forecast',
    phase: 'formal_prediction',
    processed_stock_count: 36,
    total_stock_count: 36,
    last_status: 'blocked_data',
  },
}, {
  status: 'coverage_unverified',
  watchlist_count: 36,
  source_row_count: 3048,
  research_candidate_count: 3017,
  target_universe_coverage: {status: 'incomplete'},
  reason: '目标日名单与行情快照不一致',
});
assert.ok(liveText.includes('日线样本归档进度 36/36'));
assert.ok(liveText.includes('最近结果受数据校验阻断'));

const finalText = context.marketScanStatusText({status: 'finished'}, {
  status: 'coverage_unverified',
  watchlist_count: 36,
  processed_stock_count: 0,
  review_accounting: {scored_count: 0, unscored_count: 36},
  source_row_count: 3048,
  research_candidate_count: 3017,
  target_universe_coverage: {status: 'incomplete'},
  reason: '目标日名单与行情快照不一致',
});
assert.ok(finalText.includes('评分完成 0 只'));

assert.ok(source.includes('自选行情核验、研判与归档耗时随名单和数据情况变化'));
assert.ok(!source.includes("'预计约 1–2 分钟'"));
console.log('review scan progress UI regression passed');
