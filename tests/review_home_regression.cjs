// Isolated regression checks; synthetic fixtures never enter app storage or APIs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../webui/templates/stock_analysis_home.html'), 'utf8');
function extract(name, nextName) {
  const start = Math.max(
    source.indexOf(`        function ${name}(`),
    source.indexOf(`        async function ${name}(`),
  );
  const end = Math.max(
    source.indexOf(`        function ${nextName}(`, start + 1),
    source.indexOf(`        async function ${nextName}(`, start + 1),
  );
  assert.ok(start >= 0 && end > start, `function boundaries: ${name}`);
  return source.slice(start, end);
}
const host = {hidden: true, dataset: {}, innerHTML: '', querySelectorAll: () => []};
const previewRequests = [];
const context = vm.createContext({
  escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[char])),
  formatPrice: (value) => Number(value).toFixed(2),
  formatChange: (value) => `${value >= 0 ? '+' : ''}${Number(value).toFixed(2)}%`,
  normalizeKlineRecords: (records) => records,
  clamp: (value, min, max) => Math.max(min, Math.min(max, value)),
  classifyThreeDayPattern: () => ({label: 'test-only pattern', evidence: [], conflicts: []}),
  requestJson: async (_url, options) => {
    previewRequests.push(JSON.parse(options.body));
    return {success: true, status: 'not_confirmed', forecast: {
    horizon_results: [
      {horizon_sessions: 1, point_price: 32.1, upper_scenario: 33.1, lower_scenario: 31.1},
      {horizon_sessions: 2, point_price: 32.2, upper_scenario: 33.2, lower_scenario: 31.2},
      {horizon_sessions: 3, point_price: 32.3, upper_scenario: 33.3, lower_scenario: 31.3},
    ],
    reason_codes: [],
  }};
  },
  chartStock: {code: '000001'},
  selectedKline: null,
  selectedStock: {code: '600460', price_adjustment: 'raw', source_counts: [{platform: '旧全局来源', count: 99}], evidence: {items: []}},
  $: (selector) => selector === '#quickReviewResult' ? host : {value: selector === '#klinePeriod' ? 'daily' : ''},
  activeQuickJobId: 'fixture-job', quickReviewBoardUpdatedFor: 'fixture-job',
});
vm.runInContext(
  extract('estimateOhlcRangeVol', 'summarizeDailyPath') +
  extract('summarizeDailyPath', 'classifyThreeDayPattern') +
  extract('buildSixDayComparison', 'renderThreeDayScenario') +
  extract('renderThreeDayScenario', 'clamp') +
  extract('renderSourceCounts', 'renderFundamentalsSources'),
  context,
);
async function main() {
const records = [];
const cursor = new Date('2026-04-20T12:00:00Z');
while (records.length < 120) {
  if (![0, 6].includes(cursor.getUTCDay())) {
    const index = records.length;
    records.push({date: cursor.toISOString().slice(0, 10), close: 20 + index / 10 + Math.sin(index) / 10, high: 21 + index / 10, low: 19 + index / 10});
  }
  cursor.setUTCDate(cursor.getUTCDate() + 1);
}
// Only dates of the last three rows are displayed; give them actual trading dates.
records[117].date = '2026-10-14'; records[118].date = '2026-10-15'; records[119].date = '2026-10-16';
const six = context.buildSixDayComparison(records.slice(-3), [32, 33, 34, 35], [32, 34, 35, 36], [32, 31, 30, 29]);
assert.equal(six.length, 6);
assert.equal(six.filter((day) => day.type === 'actual').length, 3);
assert.equal(six.filter((day) => day.type === 'scenario').length, 3);
assert.equal(six[3].label, '预测第1根有效日线'); // Do not fabricate future trading-calendar dates.
assert.equal(six[2].label, '2026-10-16');
assert.equal(six[3].close, 33); // Forecast anchor must not become an extra seventh day.
const panel = {hidden: true, innerHTML: ''};
const stockContext = {code: '000001', price_adjustment: 'raw', data_stale: false,
  data_received_at: '2026-10-16T08:00:00+08:00', source_counts: [{platform: '本次股票来源', count: 2}], evidence: {items: []}};
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, stockContext);
assert.equal((panel.innerHTML.match(/data-six-day-type="actual"/g) || []).length, 3);
assert.equal((panel.innerHTML.match(/data-six-day-type="scenario"/g) || []).length, 3);
assert.ok(panel.innerHTML.includes('预测只使用起点及之前日 K'));
assert.ok(panel.innerHTML.includes('按 39 个历史不重叠三根日线窗口统计'));
assert.ok(panel.innerHTML.includes('研究状态 未确认'));
assert.ok(panel.innerHTML.includes('浏览器不再重复计算旧版 B2 漂移回放'));
assert.ok(panel.innerHTML.includes('data-history-count="3" data-future-count="3"'));
assert.ok(panel.innerHTML.includes('本次股票来源：<b>2 条</b>'));
assert.ok(!panel.innerHTML.includes('旧全局来源'));
assert.ok(!/NaN|Infinity/.test(panel.innerHTML));
assert.equal(previewRequests.length, 1);
assert.equal(previewRequests[0].kline_payload.data_stale, false);
assert.equal(previewRequests[0].kline_payload.price_adjustment, 'raw');
context.selectedKline = {source: 'sina:stale-cache', data_stale: true,
  data_received_at: '2026-10-16T08:00:00+08:00', cache_status: 'stale_fallback',
  cache_source: 'sina', price_adjustment: 'raw'};
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, stockContext);
assert.equal(previewRequests.length, 2);
assert.equal(previewRequests[1].kline_payload.data_stale, true);
assert.equal(previewRequests[1].kline_payload.source, 'sina:stale-cache');
assert.equal(previewRequests[1].kline_payload.cache_status, 'stale_fallback');
context.selectedKline = null;
const unknownAdjustmentContext = {...stockContext};
delete unknownAdjustmentContext.price_adjustment;
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, unknownAdjustmentContext);
assert.ok(panel.innerHTML.includes('复权口径未知'));
assert.ok(panel.innerHTML.includes('2026-10-16'));
assert.ok(!panel.innerHTML.includes('不在浏览器回退计算另一套中线'));
const unknownFreshnessContext = {...stockContext};
delete unknownFreshnessContext.data_stale;
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, unknownFreshnessContext);
assert.equal(previewRequests[2].kline_payload.data_stale, null);

const explicitZero = context.renderSourceCounts({source_counts: [{platform: '零计数来源', count: 0}]});
assert.ok(explicitZero.includes('零计数来源：<b>0 条</b>'));
const missingCount = context.renderSourceCounts({source_counts: [{platform: '缺失计数来源'}]});
assert.ok(missingCount.includes('缺失计数来源：<b>条数未返回</b>'));
assert.ok(!missingCount.includes('缺失计数来源：<b>0 条</b>'));
const evidenceFallback = context.renderSourceCounts({evidence: {items: [
  {id: 'e1', references: [{source: '证据来源'}]},
  {id: 'e2', references: [{source: '证据来源'}]},
]}});
assert.ok(evidenceFallback.includes('证据来源：<b>2 条资料</b>'));
assert.ok(evidenceFallback.includes('不是来源端计数'));

vm.runInContext(extract('renderQuickReviewJob', 'renderReviewEvidence'), context);
const job = {id: 'fixture-job', status: 'finished', result: {rows: 1, passed_count: 1, stocks: [{
  code: '688568', score: 80.3, decision_score: 46.8, filter_status: '通过', rating: 'A',
  admission: {eligible: false, label: '研判未达标', reasons: ['研判分 46.8 < 门槛 70', '支持依据 0/5，至少需要5条']},
}]}};
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('研判未达标'));
assert.ok(host.innerHTML.includes('原模型筛选：通过'));
assert.ok(host.innerHTML.includes('review-passed-summary is-empty'));
assert.ok(!host.innerHTML.includes('<b>通过</b>'));
assert.ok(!host.innerHTML.includes('未提供未通过原因'));
assert.ok(source.includes('样本外验证通过的正式推荐'));
assert.ok(source.includes('研究观察 · 非推荐'));
assert.ok(source.includes('上一次全市场研判'));
job.result.stocks[0].admission = {eligible: true, label: '研判达标', reasons: []};
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('本次验证逻辑达标 · 1 只'));
console.log('PASS: six-day comparison, retained full history, explicit low-score rejection and revised admission rerender');
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
