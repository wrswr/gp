// Synthetic fixtures only. Execute the actual template function in a DOM-free VM.
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const nodeCrypto=require('node:crypto');
require('../webui/static/lumo_conditional_scenarios.js');
const api=globalThis.LumoConditionalScenarios;
const html=fs.readFileSync('webui/templates/stock_analysis_home.html','utf8');
const catalystStart=html.indexOf('async function loadOvernightCatalysts(');
const catalystEnd=html.indexOf('        const catalystRefreshBtn =',catalystStart);
assert.ok(catalystStart >= 0 && catalystEnd > catalystStart, 'overnight catalyst loader remains available');
const catalystFunction=html.slice(catalystStart,catalystEnd);
const catalystElements={
  catalystCountBadge:{textContent:'',className:''},catalystHeadline:{textContent:''},
  catalystMatchList:{innerHTML:''},catalystUpdated:{textContent:''},catalystRefreshBtn:{disabled:false},
};
const catalystContext={window:{},document:{getElementById:id=>catalystElements[id]||null},
  fetch:async()=>({ok:true,json:async()=>({success:false,reason_code:'llm_authentication_failed',
    message:'DeepSeek 认证未通过。'})}),escapeHtml:value=>String(value)};
vm.createContext(catalystContext); vm.runInContext(catalystFunction,catalystContext);
const code=html.slice(html.indexOf('async function renderThreeDayScenario('),html.indexOf('        function clamp(value, min, max)'));
const shadowStart=html.indexOf('const renderShadowReview = (review) => {');
const shadowEnd=html.indexOf('const renderPillarOutcomeReview =',shadowStart);
assert.ok(shadowStart >= 0 && shadowEnd > shadowStart, 'existing five-pillar helper remains present');
const renderShadowReview=new Function('escapeHtml','details','momentum',
    html.slice(shadowStart,shadowEnd)+'; return renderShadowReview;')(
      value=>String(value), '', '冻结五日动量输入不可比较');
const referenceMarkup=renderShadowReview({status:'computed',paired_outcome_denominator:null,
  proposal_5_6_8_reference:{version:'lumo-forecast-5-6-8-reference-v1',variants:{proposal_5_6_reference:{
    targets:{'1':10.25,'2':null,'3':10.75},point_returns_pp:{'1':0.5,'2':null,'3':0.75},
    shadow_reference:{catalyst_label:'AI标签'}}}}});
assert.match(referenceMarkup,/五支柱启发式趋势参考模型/);
assert.match(referenceMarkup,/催化仅作标签，不参与正式结算/);
assert.match(referenceMarkup,/第1日目标价 10\.25，收益 0\.500%/);
assert.match(referenceMarkup,/第2日目标价 —，收益 —/,
    'null target and return remain unknown rather than rendering as zero');
assert.match(referenceMarkup,/第3日目标价 10\.75，收益 0\.750%/);
const bars=Array.from({length:80},(_,i)=>({date:new Date(Date.UTC(2020,8,i+1)).toISOString().slice(0,10),
    open:20+i*.02,high:20.1+i*.02,low:19.9+i*.02,close:20.02+i*.02,volume:100}));
const day=bars.at(-1).date;
const rank={status:'available',signal_date:day,rank_percentile:70,pool_count:10,pool_id:'fixture'};
const risk={verified:true,score:40,fade:false,hard:false};
const chips={available:true,latest_close:bars.at(-1).close,profit_ratio_pct:65,loss_ratio_pct:35,
    avg_cost:20.5,peak_price:20.4,distribution_fade_risk:false,
    profile:[{price:20.4,weight:.5},{price:20.1,weight:.5}]};
const chartEvidence={chips,price_action:{available:true,counts:{gap_up_fade_3d:0}}};
function calc(extra={}) {return api.calculate({bars,day,rank,risk:{...risk,clear:true},chartEvidence,...extra});}
assert.equal(calc().contributions.length,4);
assert.equal(calc({rank:{...rank,signal_date:'2020-01-01'}}).contributions[0].score,null);
assert.equal(calc({rank:null}).contributions[0].score,null);
assert.equal(calc({risk:{verified:true,score:80,fade:false}}).main,'down');
assert.equal(calc({risk:{verified:true,score:null,fade:false,hard:true}}).defense,true);
const missing=bars.map(b=>({...b,volume:null}));
assert.equal(calc({bars:missing}).main,null);
assert.equal(calc({bars:missing,chartEvidence:null}).contributions.find(c=>c.key==='chips').score,null);
assert.equal(calc({bars:bars.map(b=>({...b,high:null}))}).main,null);
const breakout=bars.map(b=>({...b})); breakout.at(-1).close=23; breakout.at(-1).high=23.1; breakout.at(-1).volume=300;
assert.equal(calc({bars:breakout}).contributions.find(c=>c.key==='price').score,1);
const ref={code:'600171',source:'fixture',batch_id:'b',payload_sha256:'a'.repeat(64),received_at:day+'T16:00:00+08:00'};
const cut=day+'T18:00:00+08:00';
const targetDate=bars.at(-1).date;
const targetRef={code:'600171',source:'fixture',trade_date:targetDate,batch_id:'target-batch',
    payload_sha256:'c'.repeat(64),received_at:targetDate+'T16:00:00+08:00'};
const meta={data_as_of:day,source:'fixture',price_adjustment:'qfq',
    adjustment_contract:{source:'fixture',adjustment_mode:'qfq',basis_reference_status:'known',
      basis_reference:'front_adjusted_as_of_'+day},
    source_observation_refs:[ref],forecast_target_session:'next',next_session_after_data:'next'};
const stock={code:'600171',risk:65,market_observation_cutoff_at:cut,
    market_data_provenance:{data_as_of:day,observation_batch_refs:[ref]},
    review_context:{short_heat:{available:true,level:'未触发组合',block_recommendation:false}},
    short_term_rank_percentile:99};
const panel={innerHTML:'',querySelector:()=>({})}, calls=[];
const context={window:{LumoConditionalScenarios:api,crypto:nodeCrypto.webcrypto,lumoC6LoadTargetForecasts:async()=>({success:true,forecasts:[]})},
    $:()=>({value:'daily'}),quickHistoryDateRange:r=>r||({start:null,end:null}),URLSearchParams,Date,Number,Map,TextEncoder,
    escapeHtml:s=>String(s),formatPrice:n=>Number(n).toFixed(2),formatChange:n=>Number(n).toFixed(2)+'%',
    requestJson:async url=>{calls.push(url); const code=new URL(url,'http://local').searchParams.get('code');
      return {...rank,chart_evidence:{...chartEvidence,code,day,batch_id:'b',payload_sha256:'a'.repeat(64)}};},
    classifyThreeDayPattern:()=>({label:'',evidence:[]})};
vm.createContext(context); vm.runInContext(code,context);
(async()=>{
    await catalystContext.loadOvernightCatalysts();
    assert.equal(catalystElements.catalystCountBadge.textContent,'扫描失败');
    assert.match(catalystElements.catalystHeadline.textContent,/认证未通过/);
    assert.match(catalystElements.catalystHeadline.textContent,/不能判断“暂无强催化”/);
    assert.doesNotMatch(catalystElements.catalystMatchList.innerHTML,/暂无强催化/);
    assert.equal(catalystContext.window.__overnightCatalystCodes.size,0);
    catalystContext.fetch=async()=>({ok:true,json:async()=>({success:true,matches:[],
      market_headline:'已完成快讯扫描。'})});
    await catalystContext.loadOvernightCatalysts();
    assert.equal(catalystElements.catalystCountBadge.textContent,'暂无强催化',
        'a completed successful scan may report no strong catalysts');
    await context.renderThreeDayScenario(bars,'fixture',panel,null,stock,meta);
    assert.match(panel.innerHTML,/盘后条件路径/);
    assert.match(panel.innerHTML,/Kronos 仅供本地实验对照/);
    assert.match(panel.innerHTML,/70.00%/);
    assert.ok(calls.every(u=>u.startsWith('/api/stock/chart-rank-evidence?')));
    context.window.lumoC6LoadTargetForecasts=async()=>({success:false,status:'unavailable',
      error:'local_archive_read_unavailable'});
    await context.renderThreeDayScenario(bars,'fixture',panel,null,stock,meta);
    assert.match(panel.innerHTML,/冻结预测归档未读取：local_archive_read_unavailable/);
    assert.match(panel.innerHTML,/不使用其他批次代替/);
    context.window.lumoC6LoadTargetForecasts=async()=>({success:true,forecasts:[]});
    calls.length=0;
    await context.renderThreeDayScenario(bars,'fixture',panel,null,{...stock,code:'002617'},
        {...meta,source_observation_refs:[{...ref,code:'002617'}]});
    assert.match(panel.innerHTML,/风险或退潮证据未核实/);
    assert.doesNotMatch(panel.innerHTML,/99.00%/);
    await context.renderThreeDayScenario(bars,'fixture',panel,null,stock,
        {...meta,adjustment_contract:{adjustment_mode:'qfq',basis_reference_status:'unknown'}});
    assert.match(panel.innerHTML,/暂不生成条件路径/);
    // A local experiment selection or cached Kronos prediction cannot alter the main chart.
    calls.length=0;
    await context.renderThreeDayScenario(bars,'fixture',panel,null,stock,meta);
    const baseline=panel.innerHTML;
    await context.renderThreeDayScenario(bars,'fixture',panel,null,stock,
        {...meta,forecast:{model_ref:{model_id:'kronos'},horizon_results:[{point_price:1}]}});
    assert.equal(panel.innerHTML,baseline);
    const gates=['short_heat_fade','liquidity_floor','unlock_supply','fundamental_mine']
        .map(id=>({id,status:'pass',evidence_status:'verified',detail:'fixture'}));
    const review={code:'600171',input_data:{verified_contract:true,adjustment_mode:'qfq',
      basis_reference:'fixture',data_as_of:day,adjustment_anchor_date:day},redline_gates:{blocked:false,items:gates}};
    const alignedMeta={...meta,adjustment_contract:{...meta.adjustment_contract,basis_reference:'fixture'}};
    const alignedStock={...stock,short_term_data_driven:review,conditional_review_input_refs:[ref],
      review_context:{risk:65,short_heat:{available:true,level:'未触发组合',block_recommendation:false,data_quality_warnings:[]}}};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,alignedStock,alignedMeta);
    assert.match(panel.innerHTML,/风险与退潮 0|风险与退潮 待核/);
    const safeStock={...alignedStock,review_context:{...alignedStock.review_context,risk:40}};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,safeStock,alignedMeta);
    assert.match(panel.innerHTML,/风险与退潮 \+1/);
    const warnedGates=gates.map((g,i)=>i===2?{...g,status:'warn',detail:'已核解禁提醒'}:g);
    await context.renderThreeDayScenario(bars,'fixture',panel,null,{...safeStock,
        short_term_data_driven:{...review,redline_gates:{blocked:false,items:warnedGates}}},alignedMeta);
    assert.doesNotMatch(panel.innerHTML,/风险与退潮 \+1/);
    assert.match(panel.innerHTML,/已核解禁提醒/);
    await context.renderThreeDayScenario(bars,'fixture',panel,null,{...safeStock,
      conditional_review_input_refs:[{...ref,batch_id:'other'}]},alignedMeta);
    assert.match(panel.innerHTML,/风险与退潮 待核/);
    let release;
    context.requestJson=url=>new Promise(resolve=>{release=resolve;});
    const old=context.renderThreeDayScenario(bars,'fixture',panel,null,stock,meta);
    context.requestJson=async()=>rank;
    await context.renderThreeDayScenario(bars,'fixture',panel,null,{...stock,code:'002617'},
        {...meta,source_observation_refs:[{...ref,code:'002617'}]});
    const newer=panel.innerHTML; release(rank); await old;
    assert.equal(panel.innerHTML,newer);
    // A saved batch reopens from its exact frozen cutoff, forecast id and QFQ basis.
    const frozenAnchor=bars[62].date, frozenTarget=bars[63].date;
    const frozenCutoff=frozenAnchor+'T17:00:00+08:00';
    const frozenBasis='front_adjusted_as_of_'+frozenAnchor;
    const frozenRef={code:'600171',source:'fixture',batch_id:'frozen-A',
      payload_sha256:'b'.repeat(64),received_at:frozenAnchor+'T16:00:00+08:00'};
    const outcomeRef={code:'600171',source:'fixture',batch_id:'outcome-A',
      payload_sha256:'c'.repeat(64),received_at:frozenTarget+'T16:00:00+08:00'};
    const frozenSnapshot={code:'600171',forecast_id:'forecast-A',origin_mode:'prospective',data_status:'available',
      generated_at:frozenAnchor+'T18:00:00+08:00',anchor:{date:frozenAnchor,price:bars[62].close},
      input_ref:{source:'fixture',price_adjustment:'qfq',price_adjustment_evidence:frozenBasis,record_count:63,
        market_input_ref:{code:'600171',source:'fixture',trade_date:frozenAnchor,data_as_of:frozenAnchor,
          adjustment_mode:'qfq',basis_reference_status:'known',basis_reference:frozenBasis,
          observation_cutoff_at:frozenCutoff,observation_batch_refs:[frozenRef]}},
      horizon_results:[{horizon_sessions:1,availability:'available',target_resolution:'confirmed',
        target_date:frozenTarget,point_price:20.13},{horizon_sessions:2,availability:'available',target_resolution:'confirmed',target_date:bars[64].date},
        {horizon_sessions:3,availability:'available',target_resolution:'confirmed',target_date:bars[65].date}]};
    const pitKline={code:'600171',available:true,data_as_of:frozenAnchor,source:'fixture',
      price_adjustment:'qfq',data_received_at:frozenRef.received_at,coverage_status:'complete',missing_session_count:0,
      adjustment_contract:{source:'fixture',adjustment_mode:'qfq',basis_reference_status:'known',basis_reference:frozenBasis},
      source_observation_refs:[frozenRef],records:bars.slice(0,63)};
    const outcomeMeta={...meta,data_as_of:frozenTarget,data_received_at:outcomeRef.received_at,data_stale:false,
      source_observation_refs:[outcomeRef],source_observation_ref_by_trade_date:{[frozenTarget]:{
        ...outcomeRef,trade_date:frozenTarget}},adjustment_contract:{source:'fixture',adjustment_mode:'qfq',
        basis_reference_status:'known',basis_reference:frozenBasis}};
    const frozenStock={...stock,daily_forecast:frozenSnapshot,market_observation_cutoff_at:frozenCutoff,
      market_data_provenance:{data_as_of:frozenAnchor,observation_batch_refs:[frozenRef]}};
    const frozenCalls=[];
    context.requestJson=async url=>{
      frozenCalls.push(url);
      if (url.startsWith('/api/stock-kline/')) {
        assert.equal(new URL(url,'http://local').searchParams.get('as_of'),frozenCutoff);
        return {data:pitKline};
      }
      if (url.startsWith('/api/stock/chart-rank-evidence?')) return {status:'unavailable'};
      throw new Error('unexpected endpoint '+url);
    };
    context.window.lumoC6LoadTargetForecasts=async()=>({success:true,forecasts:[{
      forecast_id:'forecast-B',code:'600171',target_date:frozenTarget,anchor_date:frozenAnchor,
      anchor_price:bars[62].close,point_price:99,source:'fixture',price_adjustment:'qfq',
      price_adjustment_evidence:frozenBasis,model_id:'other-batch'}]});
    await context.renderThreeDayScenario(bars,'fixture',panel,null,frozenStock,outcomeMeta);
    assert.match(panel.innerHTML,/forecast-A|预测收盘 20\.13/);
    assert.match(panel.innerHTML,/实际减预测 \+1\.15 元/);
    assert.equal((panel.innerHTML.match(/data-forecast=/g)||[]).length,1);
    assert.equal((panel.innerHTML.match(/data-candle=/g)||[]).length,4);
    assert.match(panel.innerHTML,/forecast-B|other-batch/);
    assert.match(panel.innerHTML,/其他冻结批次/);
    assert.ok(frozenCalls.some(url=>url.includes('as_of=')));
    const incomparableMeta={...outcomeMeta,adjustment_contract:{...outcomeMeta.adjustment_contract,
      basis_reference:'front_adjusted_as_of_'+frozenTarget}};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,frozenStock,incomparableMeta);
    assert.equal((panel.innerHTML.match(/data-forecast=/g)||[]).length,1,
      'the frozen point remains while an incomparable actual is kept off the plot');
    assert.equal((panel.innerHTML.match(/data-candle=/g)||[]).length,3);
    assert.equal((panel.innerHTML.match(/data-outcome-candle=/g)||[]).length,1,
      'a verified but incomparable actual is shown in a separate chart with its own axis');
    assert.match(panel.innerHTML,/独立价格轴/);
    assert.match(panel.innerHTML,/目标日复权基准与冻结预测不同/);
    assert.match(panel.innerHTML,/前复权锚点不同/);
    const targetBar=bars[63];
    const targetMeta={...outcomeMeta,source_observation_refs:[{...outcomeRef,code:'600171',source:'fixture'}],
      source_observation_ref_by_trade_date:{[frozenTarget]:{...outcomeRef,code:'600171',source:'fixture',trade_date:frozenTarget}}};
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600171',targetMeta).ok,true);
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600171',targetMeta,
      Date.parse(frozenTarget+'T15:59:59+08:00')).reason,
      '目标日接收时间不在收盘后至核验时点之间',
      'the exact target-day batch must already have arrived by the display verification time');
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600460',targetMeta).reason,
      '缺少该股票、目标日及来源批次的精确引用');
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600171',{...targetMeta,
      source_observation_refs:[{...targetMeta.source_observation_refs[0],code:undefined}]}).ok,false,
      'a reference with no stock code cannot certify the actual candle');
    const futureRef={...targetMeta.source_observation_refs[0],received_at:'2099-01-01T16:00:00+08:00'};
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600171',{...targetMeta,
      source_observation_refs:[futureRef],source_observation_ref_by_trade_date:{[frozenTarget]:{
        ...targetMeta.source_observation_ref_by_trade_date[frozenTarget],...futureRef}}}).reason,
      '目标日接收时间不在收盘后至核验时点之间');
    assert.equal(api.verifyOutcome([...bars,targetBar],frozenTarget,'600171',targetMeta).reason,
      '目标日行情重复或冲突');
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600171',{...targetMeta,
      source_observation_ref_by_trade_date:{}}).ok,false);
    assert.equal(api.verifyOutcome(bars,frozenTarget,'600171',{...targetMeta,
      source_observation_refs:[{...targetMeta.source_observation_refs[0],batch_id:'other'}]}).ok,false);
    const pageTarget='2020-11-20';
    const pageTargetRef={code:'600171',source:'fixture-target',trade_date:pageTarget,
      batch_id:'601375-target-batch',payload_sha256:'e'.repeat(64),
      received_at:pageTarget+'T16:40:25+08:00'};
    const pageTargetPayload={code:'600171',available:true,data_as_of:pageTarget,data_stale:false,
      source:'fixture-target',price_adjustment:'qfq',data_received_at:pageTargetRef.received_at,
      source_observation_refs:[pageTargetRef],source_observation_ref_by_trade_date:{[pageTarget]:pageTargetRef},
      adjustment_contract:{source:'fixture-target',adjustment_mode:'qfq',basis_reference_status:'known',
        basis_reference:'front_adjusted_as_of_'+pageTarget},
      records:[{date:pageTarget,open:22.1,high:22.8,low:21.9,close:22.6,volume:1000,amount:22000}]};
    const pageTargetCalls=[];
    context.requestJson=async url=>{
      pageTargetCalls.push(url);
      if (url.startsWith('/api/stock-kline/')) {
        const query=new URL(url,'http://local').searchParams;
        assert.equal(query.get('purpose'),'verified_target_outcome');
        assert.equal(query.get('target_date'),pageTarget);
        return {data:pageTargetPayload};
      }
      if (url.startsWith('/api/stock/chart-rank-evidence?')) return {status:'unavailable'};
      throw new Error('unexpected endpoint '+url);
    };
    await context.renderThreeDayScenario(bars,'fixture',panel,null,stock,
      {...meta,forecast_target_session:pageTarget,next_session_after_data:pageTarget,
        source_observation_ref_by_trade_date:{}});
    assert.ok(pageTargetCalls.some(url=>url.startsWith('/api/stock-kline/')),
      'missing target ref in the range stream must use the exact local target-day read endpoint');
    assert.equal((panel.innerHTML.match(/data-outcome-candle=/g)||[]).length,1);
    assert.match(panel.innerHTML,/601375-target-batch/);
    assert.match(panel.innerHTML,/独立价格轴/);
    // Historical replay uses a separately requested PIT slice. Later bars remain outcomes only.
    const anchor=bars[62].date, pitRef={...ref,received_at:anchor+'T16:00:00+08:00'};
    const pit={...meta,available:true,data_as_of:anchor,coverage_status:'complete',missing_session_count:0,
      data_received_at:pitRef.received_at,source_observation_refs:[pitRef],records:bars.slice(0,63)};
    context.requestJson=async url=>url.startsWith('/api/stock-kline/') ? {data:pit} : {status:'unavailable'};
    context.window.lumoC6LoadTargetForecasts=async()=>({success:true,forecasts:[{
      target_date:bars[63].date,anchor_date:anchor,anchor_price:bars[62].close,point_price:22,
      source:'fixture',lower_scenario:20,upper_scenario:24}]});
    await context.renderThreeDayScenario(bars,'fixture',panel,{start:bars[60].date,end:bars[65].date},stock,meta);
    assert.match(panel.innerHTML,/事后实际/);
    assert.match(panel.innerHTML,/正式冻结预测与历史对账/);
    assert.match(panel.innerHTML,/冻结情景范围/);
    assert.doesNotMatch(panel.innerHTML,/Kronos.*预测点位/);

    // Legacy committed snapshots do not have market_input_ref. The saved model
    // bars and linked hashes are sufficient to display that exact point, while
    // a different QFQ anchor keeps the observed candle separate.
    const legacyRows=bars.slice(0,63).map(b=>({...b,volume:100,amount:10000}));
    const legacyAnchor=legacyRows.at(-1).date, legacyTarget=bars[63].date;
    const legacyBasis='front_adjusted_as_of_'+legacyAnchor;
    const legacyIntKeys=new Set(['horizon_sessions','bar_count','minimum_bars','record_count','horizons_sessions']);
    const legacyCanonical=(value,key='')=>value===null?'null':typeof value==='number'
      ? legacyIntKeys.has(key)?String(value):((Math.abs(value)!==0&&(Math.abs(value)<1e-4||Math.abs(value)>=1e16))
        ?value.toExponential().replace(/e([+-])(\d+)$/u,(_,sign,exp)=>'e'+sign+exp.padStart(2,'0'))
        :JSON.stringify(value)+(Number.isInteger(value)?'.0':''))
      :typeof value==='string'?JSON.stringify(value):typeof value==='boolean'?String(value)
      :Array.isArray(value)?'['+value.map(item=>legacyCanonical(item,key)).join(',')+']'
      :'{'+Object.keys(value).sort().map(k=>JSON.stringify(k)+':'+legacyCanonical(value[k],k)).join(',')+'}';
    const legacyHash=value=>nodeCrypto.createHash('sha256').update(legacyCanonical(value),'utf8').digest('hex');
    const legacyModel={schema_version:'daily-forecast-model-input-v1',records:legacyRows};
    legacyModel.sha256=legacyHash({schema_version:legacyModel.schema_version,records:legacyRows});
    const legacyId='dfv1-'+'a'.repeat(64);
    const legacySnapshot={schema_version:'daily-forecast-v1',request_id:'legacy-fixture',forecast_id:legacyId,
      identity_hash:'a'.repeat(64),target_definition_version:'close-session-return-v1',code:'600171',
      analysis_as_of:legacyAnchor,origin_mode:'prospective',data_status:'available',
      generated_at:legacyAnchor+'T18:00:00+08:00',anchor:{date:legacyAnchor,price:legacyRows.at(-1).close},
      model_ref:{model_id:'legacy-b1'},model_input_snapshot:legacyModel,
      input_ref:{source:'fixture',frequency:'1d',analysis_scope:'current_review',purpose:'current_review',
        completeness:'complete',data_status:'available',data_as_of:legacyAnchor,last_bar_at:legacyAnchor,
        record_count:legacyRows.length,input_hash:'f'.repeat(64),price_adjustment:'qfq',
        price_adjustment_evidence:legacyBasis,analysis_allowed:true,
        model_input_snapshot_sha256:legacyModel.sha256},
      target_contract:{target_resolution:'confirmed',target_dates:[legacyTarget,bars[64].date,bars[65].date],
        horizons_sessions:[1,2,3]},
      horizon_results:[1,2,3].map((h,i)=>({horizon_sessions:h,availability:'available',
        target_resolution:'confirmed',target_date:[legacyTarget,bars[64].date,bars[65].date][i],
        point_price:20.13,point_return:0.0}))};
    legacySnapshot.content_hash=legacyHash(legacySnapshot);
    const legacyRef={code:'600171',source:'fixture',batch_id:'legacy-target',payload_sha256:'d'.repeat(64),
      received_at:legacyTarget+'T16:00:00+08:00'};
    const legacyMeta={...meta,data_as_of:legacyTarget,data_stale:false,source:'fixture',price_adjustment:'qfq',
      adjustment_contract:{source:'fixture',adjustment_mode:'qfq',basis_reference_status:'known',basis_reference:legacyBasis},
      source_observation_refs:[legacyRef],source_observation_ref_by_trade_date:{[legacyTarget]:{
        ...legacyRef,trade_date:legacyTarget}}};
    const legacyStock={...stock,daily_forecast:legacySnapshot,
      market_data_provenance:{source:'fixture',adjustment_mode:'qfq',basis_reference_status:'known',
        basis_reference:legacyBasis,coverage_status:'complete',observed_session_count:legacyRows.length,
        missing_session_count:0,data_as_of:legacyAnchor,latest_bar_observation:{trade_date:legacyAnchor,
          received_at:legacyAnchor+'T17:00:00+08:00',close:legacyRows.at(-1).close}},
      short_term_data_driven:{code:'600171',input_data:{verified_contract:true,data_as_of:legacyAnchor,
        source:'fixture',bar_count:legacyRows.length,coverage_status:'complete',adjustment_mode:'qfq',
        basis_reference:legacyBasis,adjustment_anchor_date:legacyAnchor}},
      review_context:{evidence:{stock_code:'600171',as_of:legacyAnchor},short_heat:{available:true,
        fade_evidence:[{detail:'同锚点已核高开低走风险线索'}]}}};
    context.requestJson=async()=>{throw new Error('legacy self-contained snapshot must not refetch history');};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,legacyStock,legacyMeta);
    assert.match(panel.innerHTML,/forecast-A|预测收盘 20\.13/);
    assert.match(panel.innerHTML,/旧版冻结快照已核对内容摘要、模型输入摘要及锚点/);
    assert.equal((panel.innerHTML.match(/data-forecast=/g)||[]).length,1);
    assert.equal((panel.innerHTML.match(/data-candle=/g)||[]).length,4);
    assert.match(panel.innerHTML,/实际减预测/);
    assert.match(panel.innerHTML,/同锚点已核高开低走风险线索/,
      'legacy chart keeps same-stock, same-QFQ-input warning evidence');
    const differentLegacyBasis={...legacyMeta,adjustment_contract:{...legacyMeta.adjustment_contract,
      basis_reference:'front_adjusted_as_of_'+legacyTarget}};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,legacyStock,differentLegacyBasis);
    assert.equal((panel.innerHTML.match(/data-forecast=/g)||[]).length,1,
      'legacy snapshot A remains the only forecast marker even when another same-target row exists');
    assert.equal((panel.innerHTML.match(/data-candle=/g)||[]).length,3,
      'different QFQ anchor prevents overlay of the actual target candle');
    assert.equal((panel.innerHTML.match(/data-outcome-candle=/g)||[]).length,1,
      'legacy forecast keeps a separately scaled actual target candle');
    assert.match(panel.innerHTML,/不叠加、不计算误差/);
    const tamperedLegacy={...legacySnapshot,model_input_snapshot:{...legacyModel,
      records:legacyRows.map((row,index)=>index===legacyRows.length-1?{...row,close:row.close+1}:row)}};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,{...legacyStock,daily_forecast:tamperedLegacy},legacyMeta);
    assert.doesNotMatch(panel.innerHTML,/data-forecast=/,
      'tampering with saved bars invalidates the legacy forecast marker');
    assert.match(panel.innerHTML,/原档案 .*完整性核验未通过/);
    const notAllowedLegacy={...legacySnapshot,input_ref:{...legacySnapshot.input_ref,analysis_allowed:false}};
    notAllowedLegacy.content_hash=legacyHash(Object.fromEntries(Object.entries(notAllowedLegacy)
      .filter(([key])=>key!=='content_hash')));
    await context.renderThreeDayScenario(bars,'fixture',panel,null,{...legacyStock,daily_forecast:notAllowedLegacy},legacyMeta);
    assert.doesNotMatch(panel.innerHTML,/data-forecast=/,
      'legacy inputs without explicit analysis permission cannot create a forecast marker');
    const lateLegacyStock={...legacyStock,market_data_provenance:{...legacyStock.market_data_provenance,
      latest_bar_observation:{...legacyStock.market_data_provenance.latest_bar_observation,
        received_at:legacyAnchor+'T19:00:00+08:00'}}};
    await context.renderThreeDayScenario(bars,'fixture',panel,null,lateLegacyStock,legacyMeta);
    assert.match(panel.innerHTML,/未找到与该旧预测同股、同锚点、同来源且在预测生成前收到的可核风险线索/,
      'late risk inputs cannot leak into a frozen legacy forecast');
    assert.doesNotMatch(panel.innerHTML,/同锚点已核高开低走风险线索/);

    console.log('conditional chart UI regression passed (synthetic fixtures)');
})().catch(e=>{console.error(e);process.exitCode=1;});

// Synthetic fixtures: support and the next lower peak are distinct.
const levelsBars=bars.map(b=>({...b,open:23.2,high:23.6,low:21.8,close:23.22}));
const levelChips={...chips,latest_close:23.22,peak_price:22.34,avg_cost:22.6,
  profile:[{price:22.34,weight:.6},{price:21.5,weight:.4}]};
let levelResult=calc({bars:levelsBars,chartEvidence:{chips:levelChips},risk:{verified:true,score:80,fade:false}});
assert.equal(levelResult.levels.downTarget,21.8);
assert.equal(levelResult.main,'down');
const broken=levelsBars.map(b=>({...b}));
broken[broken.length-1]={...broken.at(-1),open:22.1,high:22.2,low:21.5,close:21.6};
levelResult=calc({bars:broken,chartEvidence:{chips:{...levelChips,latest_close:21.6}},risk:{verified:true,score:80,fade:false}});
assert.equal(levelResult.levels.downTarget,21.5);
levelResult=calc({bars:broken,chartEvidence:{chips:{...levelChips,latest_close:21.6,profile:[{price:22.34,weight:1}]}},risk:{verified:true,score:80,fade:false}});
assert.equal(levelResult.levels.downTarget,null);
assert.equal(levelResult.main,null);
assert.equal(calc({risk:{verified:true,score:40,fade:false,clear:false}}).contributions.find(c=>c.key==='risk').score,null);
levelResult=calc({chartEvidence:{chips:{...chips,distribution_fade_risk:true}}});
assert.ok(levelResult.conflicts.some(c=>c.includes('筹码上移')));

{
    const inputs=bars.slice(0,63), anchor=inputs.at(-1).date, target=bars[63].date;
    const snapshot={code:'600171',forecast_id:'fixture',origin_mode:'prospective',data_status:'available',
      anchor:{date:anchor,price:inputs.at(-1).close},generated_at:anchor+'T16:00:00+08:00',
      input_ref:{source:'fixture',price_adjustment:'qfq',price_adjustment_evidence:'front_adjusted_as_of_'+anchor},
      horizon_results:[{horizon_sessions:1,target_resolution:'confirmed',target_date:target,point_price:20.13,availability:'available'}]};
    const ctx={snapshot,forecastId:'fixture',code:'600171',anchor,next:target,source:'fixture',
      basisReference:'front_adjusted_as_of_'+anchor};
    const chart=a=>api.render(calc({bars:inputs}),a,[],anchor,'',ctx);
    assert.equal((chart(inputs).match(/data-forecast=/g)||[]).length,1);
    assert.equal((chart(inputs).match(/data-candle=/g)||[]).length,3);
    const realized=chart(bars);
    assert.equal((realized.match(/data-candle=/g)||[]).length,4);
    assert.match(realized,/预测收盘 20.13/);
    assert.match(realized,/实际减预测/);
    assert.match(realized,/实际减预测 \+/);
    snapshot.horizon_results[0].point_price=22.13;
    assert.match(chart(bars),/实际减预测 −/);
    snapshot.horizon_results[0].point_price=20.13;
    assert.doesNotMatch(realized,/示意终点|条件区|NaN/);
    ctx.source='another';
    assert.doesNotMatch(chart(inputs),/data-forecast=/);
    ctx.source='fixture';
    snapshot.generated_at=target+'T10:00:00+08:00';
    assert.doesNotMatch(chart(bars),/data-forecast=/);
    snapshot.generated_at=anchor+'T16:00:00+08:00';
    const otherForecast={forecast_id:'fixture-B',code:'600171',horizon_sessions:1,
      anchor_date:anchor,target_date:target,anchor_price:inputs.at(-1).close,point_price:99,
      generated_at:anchor+'T17:00:00+08:00',source:'fixture',price_adjustment:'qfq',
      price_adjustment_evidence:'front_adjusted_as_of_'+anchor};
    const noSnapshot=api.closeChart(inputs,{code:'600171',forecastId:'fixture-A',anchor,next:target,
      source:'fixture',basisReference:'front_adjusted_as_of_'+anchor,archived:[otherForecast]});
    assert.doesNotMatch(noSnapshot,/data-forecast=/,
      'a different forecast_id for the same code/anchor/target must not replace the selected batch');
    for (const code of ['600171','600460','600576']) {
      const sameStock={...snapshot,code,forecast_id:'f-'+code};
      const good=api.closeChart(inputs,{snapshot:sameStock,forecastId:sameStock.forecast_id,code,
        anchor,next:target,source:'fixture',basisReference:'front_adjusted_as_of_'+anchor});
      assert.match(good,/data-forecast=/);
      assert.doesNotMatch(api.closeChart(inputs,{snapshot:sameStock,forecastId:sameStock.forecast_id,
        code:'000001',anchor,next:target,source:'fixture',basisReference:'front_adjusted_as_of_'+anchor}),
        /data-forecast=/);
    }
    const extraFuture=bars.slice(63,66);
    const exactTargetOnly=api.render(calc({bars:inputs}),inputs,extraFuture,anchor,'',ctx);
    assert.equal((exactTargetOnly.match(/data-candle=/g)||[]).length,4,
      'only three preceding bars and the exact target-session outcome are drawn');
    assert.doesNotMatch(exactTargetOnly,/11-04|11-05/);
}
