const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('webui/templates/stock_analysis_home.html', 'utf8');
const redlineStart = html.indexOf('        function reviewRedlineStatusText(');
const redlineEnd = html.indexOf('\n        function ', redlineStart + 20);
const slotRendererStart = html.indexOf('        function renderDailyCandidateSlotRow(');
const quickReviewStart = html.indexOf('        function renderQuickReviewJob(', slotRendererStart);
const quickReviewEnd = html.indexOf('\n        function ', quickReviewStart + 20);
assert.ok(redlineStart >= 0 && redlineEnd > redlineStart
        && slotRendererStart >= 0 && quickReviewStart > slotRendererStart && quickReviewEnd > quickReviewStart,
    'daily slot and quick-review renderers must exist in the template');

const context = {
    console,
    window: { __marketTurnoverGate: null },
    $: () => ({}),
    quickReviewBoardUpdatedFor: null,
    loadStockPushBoard: () => Promise.resolve(),
    escapeHtml: (value) => String(value).replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[char])),
};
vm.createContext(context);
vm.runInContext(
    html.slice(redlineStart, redlineEnd)
        + html.slice(slotRendererStart, quickReviewStart)
        + html.slice(quickReviewStart, quickReviewEnd),
    context,
);

function renderResult(result, id = 'candidate-summary') {
    const host = {
        dataset: {},
        hidden: true,
        innerHTML: '',
        querySelector: () => null,
        querySelectorAll: () => [],
    };
    context.quickReviewBoardUpdatedFor = null;
    context.renderQuickReviewJob([
        { id, status: 'finished', logs: [], result: { stocks: [], statistics: {}, ...result } },
    ], host, id);
    return host.innerHTML;
}

const runStatuses = [
    'produced', 'abstained', 'no_output', 'blocked_data', 'protocol_broken', 'run_failed',
];
const slots = Array.from({ length: 53 }, (_, index) => ({
    code: String(600000 + index),
    forecast_status: 'available',
    forecast_direction: 'up',
    candidate_status: 'available',
    candidate_run_status: runStatuses[index % runStatuses.length],
}));
const completeHtml = renderResult({
    daily_candidate_slots: slots,
    daily_candidate_cohort: { counts: {
        requested_units: 53,
        terminal_units: 53,
        produced: 10,
        abstained: 5,
        no_output: 8,
        blocked_data: 12,
        protocol_broken: 2,
        run_failed: 16,
    } },
});

assert.match(completeHtml, /请求单元：53 · 终态单元：53/);
assert.match(completeHtml, /候选已产出：10 · 候选弃权：5 · 无候选产出：8 · 数据门控阻断：12 · 协议异常：2 · 运行失败：16/);
assert.match(completeHtml, /本页 50 个槽位 · 页外未展示 3 个 · 总槽位 53/);
assert.match(completeHtml, /基线情景状态 \/ 原因/);
assert.match(completeHtml, /B0不判断涨跌，不能作为已验证方向预测或推荐/);
assert.match(completeHtml, /已生成/);
for (const label of ['已产出候选', '候选弃权', '无候选产出', '数据门控阻断', '协议异常', '运行失败']) {
    assert.ok(completeHtml.includes(label), `candidate run status ${label} must be readable in Chinese`);
}
assert.match(completeHtml, /data-candidate-count-integrity="ok"/);

const mismatchHtml = renderResult({
    daily_candidate_slots: slots,
    daily_candidate_cohort: { counts: {
        requested_units: 54,
        terminal_units: 55,
        produced: 10,
        abstained: 5,
        no_output: 8,
        blocked_data: 12,
        protocol_broken: 2,
        run_failed: 16,
    } },
}, 'candidate-summary-mismatch');
assert.match(mismatchHtml, /计数完整性错误/);
assert.match(mismatchHtml, /与返回槽位 53 不一致/);
assert.match(mismatchHtml, /终态单元 55 大于请求单元 54/);

const unfinishedHtml = renderResult({
    daily_candidate_slots: slots,
    daily_candidate_cohort: { counts: {
        requested_units: 53,
        terminal_units: 52,
        produced: 10,
        abstained: 5,
        no_output: 8,
        blocked_data: 12,
        protocol_broken: 2,
        run_failed: 15,
    } },
}, 'candidate-summary-unfinished');
assert.match(unfinishedHtml, /计数完整性错误/);
assert.match(unfinishedHtml, /终态单元 52 少于请求单元 53/);

const missingCountsHtml = renderResult({
    daily_candidate_slots: [],
    daily_candidate_cohort: { counts: { requested_units: 0, terminal_units: 0 } },
}, 'candidate-summary-missing');
assert.match(missingCountsHtml, /请求单元：0 · 终态单元：0/);
assert.match(missingCountsHtml, /候选已产出：未知（未返回）/);
assert.match(missingCountsHtml, /计数完整性无法完整核对/);
assert.match(missingCountsHtml, /data-candidate-count-integrity="unknown"/);
assert.doesNotMatch(missingCountsHtml, /候选已产出：0/);

const absentCountsHtml = renderResult({
    daily_candidate_slots: [slots[0]],
    daily_candidate_cohort: {},
}, 'candidate-summary-absent-counts');
assert.match(absentCountsHtml, /请求单元：未知（未返回）/);
assert.match(absentCountsHtml, /页外未展示 0 个/);
assert.match(absentCountsHtml, /计数完整性无法完整核对/);

const historyWithoutCollectionStatsHtml = renderResult({
    stocks: [{ code: '600460', name: '士兰微' }],
}, 'history-without-collection-stats');
assert.match(historyWithoutCollectionStatsHtml, /此历史快照未保存采集统计/);
assert.doesNotMatch(historyWithoutCollectionStatsHtml, /至少一种数据类型成功 0\/1/);

console.log('PASS: server cohort counts, denominator integrity, unknown counters, paging, and status labels are represented separately');
