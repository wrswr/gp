const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../webui/static/lumo_desktop_app.js'), 'utf8');
const helperStart = source.indexOf('function validModelVoteShares(t){');
const metaEnd = source.indexOf('const SUITE_DIMENSION_META=', helperStart);
const paneStart = source.indexOf('function renderSuiteProbabilityPane(t){');
const paneEnd = source.indexOf('function renderSuiteLimitUpPane(t){', paneStart);
assert.ok(helperStart >= 0 && metaEnd > helperStart, 'vote renderer boundaries');
assert.ok(paneStart >= 0 && paneEnd > paneStart, 'model votes pane boundaries');
const renderer = source.slice(helperStart, metaEnd) + source.slice(paneStart, paneEnd);

function makeContext({plotly = true} = {}) {
  const elements = {
    suiteProbabilityDonut: {textContent: '', title: ''},
    suitePaneProbability: {dataset: {}, innerHTML: ''},
    suiteProbBigDonut: {textContent: ''},
  };
  const plots = [];
  let purges = 0;
  const context = vm.createContext({
    document: {getElementById: (id) => elements[id] || null},
    html: (value) => String(value ?? ''),
    Plotly: plotly ? {
      newPlot: (...args) => plots.push(args),
      purge: () => { purges += 1; },
    } : undefined,
  });
  return {context, elements, plots, get purges() { return purges; }};
}

function renderDonut(payload, options) {
  const state = makeContext(options);
  vm.runInContext(`${renderer}; drawProbabilityDonut(${JSON.stringify(payload)});`, state.context);
  return state;
}

function renderPane(payload, options) {
  const state = makeContext(options);
  vm.runInContext(`${renderer}; renderSuiteProbabilityPane(${JSON.stringify(payload)});`, state.context);
  return state;
}

const contract = {score_type: 'model_vote_share_not_probability'};
for (const payload of [
  {...contract, bullish: null, bearish: null, sideways: null},
  {...contract, bullish: 30, bearish: null, sideways: 70},
  {...contract, bullish: 30, bearish: 30, sideways: 30},
  {...contract, bullish: '', bearish: 30, sideways: 70},
]) {
  const result = renderDonut(payload);
  assert.equal(result.elements.suiteProbabilityDonut.textContent, '模型信号票数占比数据不足');
  assert.equal(result.plots.length, 0);
}

const unknownType = renderDonut({bullish: 10, bearish: 30, sideways: 60});
assert.equal(unknownType.elements.suiteProbabilityDonut.textContent, '模型票数口径未核验');
assert.equal(unknownType.plots.length, 0);

const valid = renderDonut({...contract, bullish: 3, bearish: 10, sideways: 87});
assert.equal(valid.plots.length, 1);
assert.deepEqual(Array.from(valid.plots[0][1][0].values), [3, 10, 87]);
assert.match(valid.elements.suiteProbabilityDonut.title, /不是未来涨跌概率/);

const noPlotly = renderDonut({...contract, bullish: 10, bearish: 30, sideways: 60}, {plotly: false});
assert.equal(noPlotly.elements.suiteProbabilityDonut.textContent, '图表组件未加载');

const partialPane = renderPane({success: true, overview: {scenario_probability: {
  ...contract, bullish: 30, bearish: null, sideways: 70,
}}});
assert.match(partialPane.elements.suitePaneProbability.innerHTML, /模型信号票数占比缺失或不完整/);
assert.equal(partialPane.plots.length, 0);
assert.doesNotMatch(partialPane.elements.suitePaneProbability.innerHTML, /看涨概率|\?\?0/);

const unknownPane = renderPane({success: true, overview: {scenario_probability: {
  bullish: 10, bearish: 30, sideways: 60,
}}});
assert.match(unknownPane.elements.suitePaneProbability.innerHTML, /模型票数口径未核验/);
assert.equal(unknownPane.plots.length, 0);

const validPane = renderPane({success: true, overview: {scenario_probability: {
  ...contract, bullish: 3, bearish: 10, sideways: 87,
  source: '30个已核验日线模型的信号票数占比',
}}});
assert.match(validPane.elements.suitePaneProbability.innerHTML, /看涨模型票占比/);
assert.match(validPane.elements.suitePaneProbability.innerHTML, /不是未来涨跌概率/);
assert.doesNotMatch(validPane.elements.suitePaneProbability.innerHTML, /看涨概率|看跌概率|震荡概率/);
assert.equal(validPane.plots.length, 1);
assert.deepEqual(Array.from(validPane.plots[0][1][0].values), [3, 10, 87]);

console.log('PASS: both model vote charts require complete sourced shares and never call them probabilities');
