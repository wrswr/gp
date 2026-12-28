// Isolated regression checks; synthetic fixtures never enter app storage or APIs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../webui/templates/stock_analysis_home.html'), 'utf8');
const jobListHost = {innerHTML: ''};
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
const host = {hidden: true, dataset: {}, innerHTML: '', querySelector: () => null, querySelectorAll: () => []};
const previewRequests = [];
const rankRequests = [];
const outcomeRequests = [];
const conditionalModuleContext = vm.createContext({});
vm.runInContext(
  fs.readFileSync(path.join(__dirname, '../webui/static/lumo_conditional_scenarios.js'), 'utf8'),
  conditionalModuleContext,
);
const conditionalScenarios = conditionalModuleContext.LumoConditionalScenarios;
const context = vm.createContext({
  escapeHtml: (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[char])),
  formatPrice: (value) => Number(value).toFixed(2),
  formatChange: (value) => `${value >= 0 ? '+' : ''}${Number(value).toFixed(2)}%`,
  normalizeKlineRecords: (records) => records,
  clamp: (value, min, max) => Math.max(min, Math.min(max, value)),
  classifyThreeDayPattern: () => ({label: 'test-only pattern', evidence: [], conflicts: []}),
  requestJson: async (url, options) => {
    if (String(url).startsWith('/api/stock-kline/')) {
      outcomeRequests.push(String(url));
      return {success: false, message: '测试用目标日行情缺口'};
    }
    if (!options) {
      rankRequests.push(String(url));
      return {data: {available: false, message: '测试用同池排名缺口'}};
    }
    previewRequests.push(JSON.parse(options.body));
    return {success: true, status: 'not_confirmed', forecast: {
    horizon_results: [
      {horizon_sessions: 1, point_price: 32.1, point_return: 0.003, upper_scenario: 33.1, lower_scenario: 31.1},
      {horizon_sessions: 2, point_price: 32.2, point_return: 0.006, upper_scenario: 33.2, lower_scenario: 31.2},
      {horizon_sessions: 3, point_price: 32.3, point_return: 0.009, upper_scenario: 33.3, lower_scenario: 31.3},
    ],
    reason_codes: [],
  }};
  },
  fetch: async () => ({ok: true, json: async () => ({events: []})}),
  chartStock: {code: '000001'},
  setChartStock: () => {},
  window: {LumoConditionalScenarios: conditionalScenarios},
  URLSearchParams,
  selectedKline: null,
  selectedStock: {code: '600460', price_adjustment: 'raw', source_counts: [{platform: '旧全局来源', count: 99}], evidence: {items: []}},
  $: (selector) => selector === '#quickReviewResult' ? host : selector === '#jobList' ? jobListHost : {value: selector === '#klinePeriod' ? 'daily' : ''},
  syncStockPushScanButton: () => {},
  activeQuickJobId: 'fixture-job', quickReviewBoardUpdatedFor: 'fixture-job',
  quickHistoryDateRange: () => ({label: '默认区间'}),
});
vm.runInContext(
  extract('estimateOhlcRangeVol', 'summarizeDailyPath') +
  extract('summarizeDailyPath', 'classifyThreeDayPattern') +
  extract('buildSixDayComparison', 'renderThreeDayScenario') +
  extract('renderThreeDayScenario', 'clamp') +
  extract('renderDailyCandidateSlotRow', 'renderQuickReviewJob') +
  extract('renderSourceCounts', 'renderFundamentalsSources'),
  context,
);
async function main() {
const records = [];
const cursor = new Date('2026-04-20T12:00:00Z');
while (records.length < 120) {
  if (![0, 6].includes(cursor.getUTCDay())) {
    const index = records.length;
    const close = 20 + index / 10 + Math.sin(index) / 10;
    records.push({date: cursor.toISOString().slice(0, 10), open: close - 0.1,
      close, high: close + 0.2, low: close - 0.2, volume: 1000 + index});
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
const panel = {hidden: true, innerHTML: '', querySelector: () => ({})};
const stockContext = {code: '000001', price_adjustment: 'qfq', data_stale: false,
  forecast_target_session: '2026-10-19', next_session_after_data: '2026-10-19',
  data_received_at: '2026-10-16T08:00:00+08:00', market_observation_cutoff_at: '2026-10-16T16:00:00+08:00',
  market_data_provenance: {data_as_of: '2026-10-16', observation_batch_refs: [{
    code: '000001', batch_id: 'fixture-batch', payload_sha256: 'a'.repeat(64), source: 'fixture-source',
    received_at: '2026-10-16T15:00:00+08:00',
  }]}, source_counts: [{platform: '本次股票来源', count: 2}], evidence: {items: []},
  adjustment_contract: {adjustment_mode: 'qfq', basis_reference: 'front_adjusted_as_of_2026-10-16', basis_reference_status: 'known'},
  data_as_of: '2026-10-16', source_observation_refs: [{code: '000001', batch_id: 'fixture-batch',
    payload_sha256: 'a'.repeat(64), source: 'fixture-source', received_at: '2026-10-16T15:00:00+08:00'}]};
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, stockContext);
assert.equal((panel.innerHTML.match(/<td>实际日线<\/td>/g) || []).length, 3);
assert.ok(panel.innerHTML.includes('盘后条件路径'));
assert.ok(panel.innerHTML.includes('证据不足或条件未确认，暂不设主线'));
assert.ok(panel.innerHTML.includes('同日 M1 分位 待核'));
assert.ok(panel.innerHTML.includes('不代表概率或逐日预测价格'));
assert.ok(!panel.innerHTML.includes('旧全局来源'));
assert.ok(!/NaN|Infinity/.test(panel.innerHTML));
assert.equal(previewRequests.length, 0);
assert.equal(rankRequests.length, 1);
assert.ok(rankRequests[0].startsWith('/api/stock/chart-rank-evidence?'));
assert.equal(outcomeRequests.length, 1);
assert.ok(outcomeRequests[0].includes('purpose=verified_target_outcome'));
context.selectedKline = {source: 'sina:stale-cache', data_stale: true,
  forecast_target_session: '2026-10-19', next_session_after_data: '2026-10-19',
  data_received_at: '2026-10-16T08:00:00+08:00', cache_status: 'stale_fallback',
  cache_source: 'sina', price_adjustment: 'raw'};
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, stockContext, context.selectedKline);
assert.equal(previewRequests.length, 0);
assert.equal(rankRequests.length, 1);
assert.ok(panel.innerHTML.includes('行情过期或覆盖未通过核验'));
assert.equal((panel.innerHTML.match(/data-candle=/g) || []).length, 3);
assert.ok(!panel.innerHTML.includes('盘后条件路径'));
context.selectedKline = null;
const unknownAdjustmentContext = {...stockContext};
delete unknownAdjustmentContext.adjustment_contract;
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, unknownAdjustmentContext);
assert.ok(panel.innerHTML.includes('前复权批次、基准或截止时间未核验'));
assert.ok(panel.innerHTML.includes('2026-10-16'));
assert.ok(!panel.innerHTML.includes('彩色虚线'));
const unknownFreshnessContext = {...stockContext};
delete unknownFreshnessContext.data_stale;
const rankCountBeforeUnknownFreshness = rankRequests.length;
await context.renderThreeDayScenario(records, 'fixture-source', panel, null, unknownFreshnessContext);
assert.equal(rankRequests.length, rankCountBeforeUnknownFreshness + 1);
assert.ok(panel.innerHTML.includes('同日 M1 分位 待核'));
await context.renderThreeDayScenario(records.slice(-2), 'fixture-source', panel, null, stockContext, stockContext);
assert.equal((panel.innerHTML.match(/data-candle=/g) || []).length, 2);
assert.ok(panel.innerHTML.includes('仅有 2 根有效日线'));
assert.ok(!panel.innerHTML.includes('盘后条件路径'));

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
vm.runInContext(extract('reviewRedlineStatusText', 'renderJobs'), context);
const job = {id: 'fixture-job', status: 'finished', result: {rows: 1, passed_count: 0, statistics: {
  total_stocks: 50, completed_stocks: 29, scoring_passed: 1,
  scoring_failed: 28, scoring_errors: 21,
}, stocks: [{
  code: '688568', score: 80.3, decision_score: 46.8, filter_status: '通过', rating: 'A',
  admission: {eligible: false, label: '研判未达标', reasons: ['研判分 46.8 < 门槛 70', '支持依据 0/5，至少需要5条']},
}], daily_candidate_slots: [{
  code: '600460', name: '士兰微', forecast_status: 'no_output', forecast_direction: '未产出',
  forecast_reason_codes: ['price_adjustment_unknown', 'forecast_input_not_applicable'],
  candidate_status: 'blocked_data', candidate_reason: 'gate_blocked',
  candidate_model_status: 'blocked_data', candidate_direction: 'unknown',
  candidate_run_status: 'completed', candidate_run_reason: 'candidate_diagnostics_saved',
  forecast_id: null, forecast_persistence_status: 'not_attempted',
}]}};
for (const [phase, label] of Object.entries({qfq_identity_preflight:'行情与非ST身份核验', scoring:'自选评分', formal_prediction:'逐只预测归档', short_term_review:'短线准入复核'})) {
  context.renderQuickReviewJob([{id:job.id, status:'running', logs:['上一阶段结束'], progress:{
    kind:'watchlist_daily_forecast', phase, processed_stock_count:12, total_stock_count:36,
    last_code:'600460', market_verified_count:12, identity_verified_count:0
  }}]);
  assert.ok(host.innerHTML.includes(label + ' · 12/36 · 600460'));
  assert.ok(!host.innerHTML.includes('上一阶段结束'));
}
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('研判未达标'));
assert.ok(host.innerHTML.includes('短线模块只负责风险红线、资金流与板块强弱观察'));
assert.ok(host.innerHTML.includes('单股因子统计不参与方向和推荐'));
assert.ok(host.innerHTML.includes('本批三日基线情景与候选状态 · 返回槽位 1 个'));
assert.ok(host.innerHTML.includes('data-forecast-status="no_output"'));
assert.ok(host.innerHTML.includes('复权口径未知'));
assert.ok(host.innerHTML.includes('行情输入未满足基线情景计算条件'));
assert.ok(host.innerHTML.includes('数据门控阻断 · 研判输入门槛未通过'));
assert.ok(host.innerHTML.includes('基线情景状态 / 原因'));
assert.ok(host.innerHTML.includes('候选运行状态'));
assert.ok(host.innerHTML.includes('评分处理：完成 29/50'));
assert.ok(host.innerHTML.includes('评分筛选通过 1'));
assert.ok(host.innerHTML.includes('评分筛选未通过 28'));
assert.ok(host.innerHTML.includes('评分异常 21'));
assert.ok(host.innerHTML.includes('正式准入通过 0'));
assert.ok(!host.innerHTML.includes('未通过准入 28'));
assert.ok(!host.innerHTML.includes('data-forecast-status="available"'));
assert.ok(host.innerHTML.includes('review-passed-summary is-empty'));
assert.ok(!host.innerHTML.includes('<b>通过</b>'));
assert.ok(!host.innerHTML.includes('未提供未通过原因'));
assert.ok(source.includes('本次暂无已验证逻辑通过的正式推荐'));
assert.ok(source.includes('研究观察/未达准入：'));
assert.ok(source.includes("'/api/quick-review/start'"));
job.result.stocks[0].admission = {eligible: true, label: '研判达标', reasons: []};
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('本次正式验证逻辑达标 · 1 只'));

vm.runInContext(
  extract('batchAnalysisStatusSummary', 'renderJobs') +
  extract('renderJobs', 'marketScanStatusText'),
  context,
);
assert.equal(context.reviewRedlineStatusText({blocked: true, items: []}), '硬红线已拦截');
assert.equal(context.reviewRedlineStatusText({blocked: false, warn_count: 2, items: [{status: 'warn'}]}), '存在风险警告 2 项（非硬拦截）');
assert.equal(context.reviewRedlineStatusText({blocked: false, warn_count: 0, items: [{status: 'pass'}]}), '已核验未触发硬红线');
assert.equal(context.reviewRedlineStatusText({blocked: false, items: [{status: 'block'}]}), '硬红线状态冲突，按拦截处理');
assert.equal(context.reviewRedlineStatusText({}), '硬红线状态不完整');
context.renderJobs([
  {id: 'ff20400e878b', type: 'batch_analysis', status: 'finished', result: {
    requested_count: 50, passed_count: 0, displayed_admitted_count: 0, statistics: {
      total_stocks: 50, collection_complete_success: 50, collection_success: 50,
      completed_stocks: 29, scoring_errors: 21, scoring_passed: 1, scoring_failed: 28,
    },
  }},
  {id: 'separate-single', type: 'batch_analysis', status: 'finished', result: {
    requested_count: 1, passed_count: 0, displayed_admitted_count: 0, statistics: {
      total_stocks: 1, collection_complete_success: 1, collection_success: 1,
      completed_stocks: 1, scoring_errors: 0, scoring_passed: 0,
    },
  }},
]);
assert.ok(jobListHost.innerHTML.includes('全部数据类型采集 50/50'));
assert.ok(jobListHost.innerHTML.includes('评分完成 29/50'));
assert.ok(jobListHost.innerHTML.includes('评分筛选通过 1'));
assert.ok(jobListHost.innerHTML.includes('评分筛选未通过 28'));
assert.ok(jobListHost.innerHTML.includes('评分异常 21'));
assert.ok(jobListHost.innerHTML.includes('正式推荐准入通过 0'));
assert.ok(jobListHost.innerHTML.includes('全部数据类型采集 1/1'));
assert.ok(!jobListHost.innerHTML.includes('全部数据类型采集 51/51'));
context.renderJobs([{id: 'legacy-job', type: 'batch_analysis', status: 'finished', result: {stocks: []}}]);
assert.ok(jobListHost.innerHTML.includes('评分筛选通过 未返回'));
assert.ok(jobListHost.innerHTML.includes('正式推荐准入通过 未返回'));
assert.ok(!jobListHost.innerHTML.includes('评分筛选通过 0'));

// A completed source screen does not imply completed review or recommendation.
vm.runInContext(extract('marketScanStatusText', 'syncStockPushScanButton'), context);
const partialScanText = context.marketScanStatusText({status: 'finished'}, {
  status: 'complete', as_of: '2026-12-15', candidate_count: 2,
  candidate_input_coverage: {target_count: 2, qfq_verified_count: 2, identity_verified_count: 1, both_verified_count: 1},
  review_accounting: {candidate_scored_count: 1, screened_candidate_count: 2, scored_count: 1,
    requested_count: 2, formal_qualified_count: 0, unscored_count: 1, complete: false},
});
assert.ok(partialScanText.includes('候选研判完成 1/2'));
assert.ok(partialScanText.includes('保留原推荐快照'));
assert.ok(context.marketScanStatusText({status: 'failed'}, {status: 'complete'}).includes('研判任务失败'));
assert.ok(context.marketScanStatusText({}, {status: 'unavailable', reason: '无快照', watchlist_count: 3})
  .includes('全市场筛选未完成'));
assert.ok(context.marketScanStatusText({}, {status: 'complete', candidate_count: 0})
  .includes('研判覆盖尚未核验'));

// Submitted scope is not progress, even when the queue has 51 codes.
const queuedScan = {status: 'unavailable', watchlist_count: 51, reason: '缺快照'};
const queuedText = context.marketScanStatusText({status: 'queued'}, queuedScan);
assert.ok(queuedText.includes('待处理名单 51 只'));
assert.ok(!queuedText.includes('评分完成') && !queuedText.includes('仅处理'));
const runningText = context.marketScanStatusText({status: 'running'}, {
  ...queuedScan, phase: 'analysis_running', processed_stock_count: 0,
});
assert.ok(runningText.includes('评分完成 0 只'));
assert.ok(runningText.includes('名单 51 只'));
assert.ok(context.marketScanStatusText({status: 'running'}, {
  ...queuedScan, processed_stock_count: null,
}).includes('评分完成数未核实'));
const partialText = context.marketScanStatusText({status: 'failed'}, {
  ...queuedScan, phase: 'failed', processed_stock_count: 7, review_accounting: {scored_count: 6},
});
assert.ok(partialText.includes('评分完成 6 只') && partialText.includes('缺快照') && partialText.includes('任务失败'));
assert.ok(context.marketScanStatusText({status: 'finished'}, {
  ...queuedScan, phase: 'finished', processed_stock_count: 0,
}).includes('评分完成 0 只'));
assert.ok(context.marketScanStatusText({status: 'finished'}, {
  status: 'coverage_unverified', watchlist_count: 51, reason: '名单未接入',
}).includes('评分完成数未核实'));
assert.ok(context.marketScanStatusText({status: 'queued'}, {
  status: 'coverage_unverified', watchlist_count: 0, processed_stock_count: 9,
}).includes('待处理名单 0 只'));
assert.ok(context.marketScanStatusText({status: 'finished'}, {
  status: 'unavailable', watchlist_count: 51, processed_stock_count: ' ',
}).includes('评分完成数未核实'));
assert.ok(context.marketScanStatusText({status: 'running'}, {
  status: 'complete', processed_stock_count: 0,
}).includes('评分完成 0 只'));

Object.assign(job.result.stocks[0], {
  code: '600460', name: '士兰微', short_term_rank_percentile: null,
  forecast_sample_count: 0,
  market_data_provenance: {
    source: 'pingan_terminal', adjustment_mode: 'qfq',
    basis_reference_status: 'known', basis_reference: 'front_adjusted_as_of_2026-12-04',
    coverage_status: 'complete', expected_session_count: 485,
    observed_session_count: 485, missing_session_count: 0, data_as_of: '2026-12-04',
  },
  directional_history: {
    available: false, reason: 'no_matching_score_identity', mature_candidate_count: 4,
    mature_matching_count: 0, matching_identity_count: 0,
    message: '4条旧身份成熟样本不混算',
  },
  evidence: {minimum: 5, items: [
    {direction: 'support', counted: true},
    {direction: 'oppose', counted: true},
    {direction: 'neutral', counted: false},
  ]},
  short_term_data_driven: {
    input_data: {status: 'available', source: 'pingan_terminal_qfq_as_of_2026-12-04', bar_count: 486, data_as_of: '2026-12-04'},
    action_summary: {code: 'oos_failed', label: '样本外规律失效（观望）'},
    calibration: {primary_horizon: '5d', '5d': {
      active_factor_count: 6, horizon_days: 5,
      walk_forward_oos: {oos_rank_ic: -0.336, spread_pct: -5.59},
      date_range: {as_of: '2026-12-04'},
    }},
    redline_gates: {blocked: false, block_count: 0, warn_count: 0, items: []},
    regime: {label: '谨慎态', guidance: '谨慎观察'},
  },
});
job.result.stocks[0].admission = {eligible: false, label: '研判未达标', reasons: ['样本外验证未通过']};
delete host.dataset.finishedJob;
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('样本外规律失效（观望）'));
assert.ok(host.innerHTML.includes('Rank IC -0.3360'));
assert.ok(host.innerHTML.includes('单股研究分位（非横截面排名） 不可用 · 5日'));
assert.ok(!host.innerHTML.includes('历史分位 0.0%'));

job.result.stocks[0].short_term_data_driven.calibration['5d'].walk_forward_oos = {};
job.result.stocks[0].short_term_data_driven.calibration['5d'].date_range = {};
delete host.dataset.finishedJob;
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('训练样本 未生成'));
assert.ok(host.innerHTML.includes('样本外 Rank IC 未生成 · 高低组差 未生成'));

job.result.stocks[0].historical_replay = {
  month: '2026-09至2026-11', source: 'baostock',
  adjustment_anchor: '2026-12-10', source_batch_id: 'verified-batch',
  display_note: '回顾性研究，与正式预测样本分开。',
  rows: [{as_of: '2026-11-03', training_samples: null, oos_days: null}],
};
delete host.dataset.finishedJob;
context.renderQuickReviewJob([job]);
assert.ok(host.innerHTML.includes('2026-09至2026-11回放 · 1 个时点'));
assert.ok(host.innerHTML.includes('<td>未生成</td><td>未生成</td>'));

const compactSlot = context.renderDailyCandidateSlotRow({
  code: '600460', name: '士兰微', forecast_status: 'available',
  forecast_direction_label: '观望 · B0零漂移基线（不判断方向）',
  candidate_reason: 'candidate_model_not_supplied', candidate_status: 'not_confirmed',
  candidate_run_status: 'no_output', forecast_id: 'dfv1-123',
  forecast_persistence_status: 'saved', event_sha256: 'abc123',
}, true);
assert.equal((compactSlot.match(/<td(?:\s|>)/g) || []).length, 4);
assert.ok(!compactSlot.includes('未配置研究候选模型'));
const compactGateBlockedSlot = context.renderDailyCandidateSlotRow({
  code: '002647', name: '仁东控股', forecast_status: 'no_output',
  candidate_status: 'unavailable', candidate_reason: 'gate_blocked',
  candidate_run_status: 'blocked_data', candidate_run_reason: 'gate_blocked',
}, true, true);
assert.equal((compactGateBlockedSlot.match(/<td(?:\s|>)/g) || []).length, 5);
assert.ok(compactGateBlockedSlot.includes('数据门控阻断'));
assert.ok(compactGateBlockedSlot.includes('研判输入门槛未通过'));
let autoLoadedThreeDayCount = 0;
const threeDayButtons = Array.from({length: 6}, () => ({
  disabled: false, dataset: {threeDay: '600460'}, addEventListener() {},
  click() { autoLoadedThreeDayCount += 1; },
}));
host.querySelectorAll = (selector) => selector === '[data-three-day]' ? threeDayButtons : [];
const sixStockJob = {id: 'six-stock-job', status: 'finished', result: {
  rows: 6, requested_count: 6, auto_load_three_day: true,
  statistics: {total_stocks: 6, completed_stocks: 5, scoring_failed: 4, scoring_errors: 1},
  stocks: Array.from({length: 6}, (_, index) => ({
    code: String(600460 + index), name: `测试${index}`, admission: {eligible: false, reasons: []},
    short_term_data_driven: {action_summary: {label: '观望'}},
  })),
  daily_candidate_slots: [{
    code: '600460', name: '士兰微', forecast_status: 'available',
    forecast_direction_label: '观望 · B0零漂移基线（不判断方向）',
    candidate_reason: 'candidate_model_not_supplied', candidate_status: 'not_confirmed',
    candidate_run_status: 'no_output', forecast_id: 'dfv1-123',
    forecast_persistence_status: 'saved', event_sha256: 'abc123',
  }, {
    code: '002647', name: '仁东控股', forecast_status: 'no_output',
    forecast_reason_codes: ['latest_expected_qfq_bar_missing'],
    candidate_reason: 'gate_blocked', candidate_status: 'unavailable',
    candidate_run_status: 'blocked_data', candidate_run_reason: 'gate_blocked',
    forecast_persistence_status: 'not_attempted',
  }],
  daily_candidate_cohort: {counts: {
    requested_units: 2, terminal_units: 2, produced: 0, abstained: 0,
    no_output: 1, blocked_data: 1, protocol_broken: 0, run_failed: 0,
  }},
}};
context.quickReviewBoardUpdatedFor = sixStockJob.id;
context.renderQuickReviewJob([sixStockJob], host, sixStockJob.id);
assert.ok(host.innerHTML.includes('评分处理：完成 5/6'));
assert.ok(host.innerHTML.includes('评分筛选未通过 4'));
assert.ok(host.innerHTML.includes('评分异常 1'));
assert.ok(host.innerHTML.includes('三日走势按需加载'));
assert.ok(host.innerHTML.includes('T4方向候选尚未启用'));
assert.ok(host.innerHTML.includes('没有同时通过冻结账本、样本外验证与审批的权重'));
assert.ok(host.innerHTML.includes('<th>候选状态（异常）</th>'));
assert.ok(host.innerHTML.includes('另有 1 只因研判输入门槛阻断'));
assert.ok(host.innerHTML.includes('候选运行终态：候选已产出：0 · 候选弃权：0 · 无候选产出：1 · 数据门控阻断：1 · 协议异常：0 · 运行失败：0'));
assert.ok(host.innerHTML.includes('服务端请求分母、终态单元与终态分布计数一致'));
assert.ok(host.innerHTML.includes('不可用 · 研判输入门槛未通过 · 数据门控阻断'));
assert.ok(!host.innerHTML.includes('<th>候选模型状态</th>'));
assert.ok(!host.innerHTML.includes('<th>候选运行</th>'));
assert.ok(host.innerHTML.includes('<th>走势情景</th>'));
assert.equal(autoLoadedThreeDayCount, 0);
console.log('PASS: current three-day comparison, concise B0-only rows, scoring-vs-collection status and lazy-loading for large batches');
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
