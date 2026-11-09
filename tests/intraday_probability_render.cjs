const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../webui/templates/stock_analysis_home.html'), 'utf8');
const start = source.indexOf('        function renderFiveMinuteTrendScenario(');
const stop = source.indexOf('        function bindFiveMinuteTrendControls(', start);
const context = vm.createContext({
  normalizeKlineRecords: (rows) => rows,
  escapeHtml: (text) => String(text ?? '').replace(/</g, '&lt;'),
  formatPrice: (value) => Number(value).toFixed(2),
  chartStock: {code: '600000'},
});
vm.runInContext(source.slice(start, stop), context);
const bars = Array.from({length: 8}, (_, i) => ({date: `2026-10-20 10:${String(i*5).padStart(2,'0')}:00`, close: 10+i*.01}));
let html = context.renderFiveMinuteTrendScenario(bars, '2026-10-20 10:35:00', {});
assert(!/NaN|Infinity/.test(html));
assert(html.includes('等待可用且通过验证的模型'));
const review = {prediction_model: {
  prediction_available: true, anchor_price: 10.07, validation: {stocks: 360},
  horizons: {'5': {state: 'estimated', probability: {up: .35, down: .4, neutral: .25},
    target_at: '2026-10-20T10:40:00+08:00', point_available: false,
    point_change_pct: null, price: null, neutral_band_pct: .03,
    interval_80_pct: [-.2,.3], evaluation: {mae_pp: .17, interval_80_coverage: .82}}},
}};
html = context.renderFiveMinuteTrendScenario(bars, '2026-10-20 10:35:00', review);
assert(html.includes('上涨 35.0%') && html.includes('下跌 40.0%') && html.includes('震荡 25.0%'));
assert(html.includes('价格点估计未达标'));
assert(!html.includes('价格点估计 +0.000%'));
assert(!html.includes('stroke-width="3"'));
assert(html.includes('10:40') && html.includes('data-trend-fullscreen'));
assert(!/NaN|Infinity/.test(html));
review.prediction_model.horizons['5'].point_available = true;
review.prediction_model.horizons['5'].price = 10.08;
review.prediction_model.horizons['5'].point_change_pct = .1;
html = context.renderFiveMinuteTrendScenario(bars, '2026-10-20 10:35:00', review);
assert(html.includes('stroke-width="3"') && html.includes('价格点估计 +0.100%'));
console.log('PASS: calibrated three-class probabilities, failed point suppression, exact target labels and fullscreen controls');
