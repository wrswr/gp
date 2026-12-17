// Replays real legacy forecast snapshots through the page's actual template VM.
// Input is an ephemeral fixture built from SQLite read-only observations.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const crypto=require('node:crypto');
require('../webui/static/lumo_conditional_scenarios.js');
const api=globalThis.LumoConditionalScenarios;
const [fixturePath,reportPath,screenshotHtmlPath]=process.argv.slice(2);
if(!fixturePath||!reportPath||!screenshotHtmlPath) throw new Error('usage: node ... fixtures.json report.csv screenshot.html');
const fixtures=JSON.parse(fs.readFileSync(fixturePath,'utf8'));
const batchVerificationAt=new Date();
const template=fs.readFileSync('webui/templates/stock_analysis_home.html','utf8');
const templateCss=template.slice(template.indexOf('<style>')+7,template.indexOf('</style>'));
const functionSource=template.slice(template.indexOf('async function renderThreeDayScenario('),template.indexOf('        function clamp(value, min, max)'));
const escapeHtml=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const quote=s=>'"'+String(s??'').replace(/"/g,'""')+'"';
const lines=['code,forecast_id,anchor_date,forecast_point,anchor_bar_dates,target_date,actual_ohlc,forecast_source,forecast_basis,source,basis,batch_id,actual_received_at,payload_sha256,verification_at,selection_mode,comparable,verification_reason,reason,render_status'];
let screenshot='';
(async()=>{
for(const item of fixtures){
  const code=String(item.code),snapshot=item.snapshot,actual=item.actual;
  const modelRecords=snapshot?.model_input_snapshot?.records||[];
  const rawRecords=[...modelRecords,...(actual?.bar?[actual.bar]:[])];
  const target=snapshot?.horizon_results?.find(h=>h.horizon_sessions===1)?.target_date||'';
  const outcomeVerification=actual?.bar
    ? api.verifyOutcome(rawRecords,target,code,actual.metadata,batchVerificationAt.getTime())
    : {ok:false,reason:actual?.blocked_reason||'没有目标日行情'};
  if(actual) actual.verification=outcomeVerification;
  const panel={innerHTML:'',hidden:false};
  const window={LumoConditionalScenarios:api,crypto:crypto.webcrypto,
    lumoC6LoadTargetForecasts:async()=>({success:true,forecasts:[]})};
  const context={window,$:()=>({value:'daily'}),quickHistoryDateRange:()=>({start:null,end:null}),
    URLSearchParams,Date,Number,Map,TextEncoder,escapeHtml,formatPrice:n=>Number(n).toFixed(2),
    formatChange:n=>Number(n).toFixed(2)+'%',classifyThreeDayPattern:()=>({label:'',evidence:[]}),
    requestJson:async()=>({status:'unavailable'}),console};
  vm.createContext(context);vm.runInContext(functionSource,context);
  const stock={code,daily_forecast:snapshot,review_context:{evidence:{stock_code:code,as_of:snapshot?.anchor?.date},short_heat:{available:false}}};
  await context.renderThreeDayScenario(rawRecords,actual?.metadata?.source||'unknown',panel,null,stock,actual?.metadata||{});
  const html=panel.innerHTML;
  const marker=(html.match(/data-forecast=/g)||[]).length;
  const anchorCandles=(html.match(/data-candle=/g)||[]).length;
  const outcomeCandles=(html.match(/data-outcome-candle=/g)||[]).length;
  const actualBar=actual?.bar;
  const contract=actual?.metadata?.adjustment_contract||{};
  const oldInput=snapshot?.input_ref||{};
  const comparable=Boolean(outcomeVerification.ok&&oldInput.source===actual?.metadata?.source
    &&oldInput.price_adjustment_evidence===contract.basis_reference);
  const reason=comparable?'same_source_and_qfq_basis':!outcomeVerification.ok?outcomeVerification.reason
    :(oldInput.source!==actual?.metadata?.source?'行情来源不同':'前复权基准不同');
  const status=marker===1&&anchorCandles===3&&(!actual?.verification?.ok?outcomeCandles===0:
    comparable?outcomeCandles===0:outcomeCandles===1)?'pass':'blocked';
  lines.push([code,snapshot?.forecast_id,snapshot?.anchor?.date,
    snapshot?.horizon_results?.find(h=>h.horizon_sessions===1)?.point_price,
    modelRecords.slice(-3).map(b=>b.date).join('|'),target,
    actualBar?[actualBar.open,actualBar.high,actualBar.low,actualBar.close].join('|'):'',
    oldInput.source,oldInput.price_adjustment_evidence,actual?.metadata?.source,contract.basis_reference,
    actual?.verification?.ref?.batch_id,actual?.verification?.ref?.received_at,
    actual?.verification?.ref?.payload_sha256,batchVerificationAt.toISOString(),actual?.selection||'none',comparable?'yes':'no',
    outcomeVerification.reason,reason,status].map(quote).join(','));
  assert.equal(marker,1,`${code}: saved forecast marker must remain tied to this snapshot`);
  assert.equal(anchorCandles,3,`${code}: exactly three saved anchor candles`);
  if(outcomeVerification.ok){
    assert.equal(outcomeCandles,comparable?0:1,`${code}: actual outcome uses matching overlay or separate chart`);
    if(!comparable) assert.match(html,/独立价格轴/);
  }else assert.equal(outcomeCandles,0,`${code}: unverified outcome must not be drawn`);
  if(code==='600171') screenshot=html;
}
fs.writeFileSync(reportPath,lines.join('\n')+'\n','utf8');
if(screenshot){
 const css=templateCss+`body{padding:18px;background:var(--page)}main{max-width:1180px;margin:auto;padding:20px;background:var(--surface);border:1px solid var(--line);border-radius:14px}h1{margin:0 0 8px;font-size:24px;color:var(--ink)}@media(max-width:700px){body{padding:8px}main{padding:10px}h1{font-size:21px}}`;
 fs.writeFileSync(screenshotHtmlPath,`<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>600171 旧批次预测图验收</title><style>${css}</style></head><body><main><h1>600171 上海贝岭 · 2026-12-15 旧批次回看</h1><p>来源批次 10249af1edac · 左侧原冻结预测；右侧目标日实际行情独立价格轴（复权锚点不同，不计算误差）</p><div class="three-day-scenario">${screenshot}</div></main></body></html>`,'utf8');
}
console.log(`legacy real-batch VM: ${fixtures.length} rows; report=${reportPath}`);
})().catch(error=>{console.error(error);process.exitCode=1;});
