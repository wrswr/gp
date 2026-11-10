const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const window={};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../webui/static/lumo_intraday_review_chart.js'),'utf8'),{window});
const chart=window.LumoIntradayReviewChart;
const snapshot={id:1,anchor_bar_at:'2026-10-23 10:00:00',anchor_price:10,created_at:'2026-10-23T10:00:03+08:00',model_version:'frozen-v1',
  predictions:{'5':{target_at:'2026-10-23 10:05:00',price:10.2,point_available:true},
               '15':{target_at:'2026-10-23 10:15:00',point_available:false,price:null}}};
const records=[{date:'2026-10-23 10:00:00',open:10,high:10.1,low:9.9,close:10},
  {date:'2026-10-23 10:05:00',open:10,high:10.3,low:9.9,close:10.1},
  {date:'2099-01-01 10:00:00',open:10,high:11,low:9,close:10},
  {date:'2026-10-23 10:10:00',open:10,high:9,low:8,close:10}];
const before=JSON.stringify({snapshot,records});
let series=chart.buildSeries(snapshot,records,Date.parse('2026-10-26T10:00:00+08:00'));
assert.equal(series.bars.length,2);
assert.equal(series.points.length,1);
assert.equal(series.points[0].price,10.2);
assert.equal(series.points[0].forward,true);
assert.equal(JSON.stringify({snapshot,records}),before);
series=chart.buildSeries({...snapshot,created_at:'2026-10-23T10:06:00+08:00'},records);
assert.equal(series.points[0].forward,false);
const target={innerHTML:'',querySelector:()=>null};
chart.render(target,[snapshot],records,{source:'sina',bar_timestamp_convention:'end'});
assert(target.innerHTML.includes('冻结预测与实际5分钟K线对照'));
assert(target.innerHTML.includes('休市和缺失时段不补造K线'));
assert(!target.innerHTML.includes('NaN'));
console.log('PASS: real OHLC chart, immutable frozen points, no probability-to-price invention, future/bad bars excluded, retrospective records identified');
