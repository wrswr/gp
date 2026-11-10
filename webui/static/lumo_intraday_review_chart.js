(function (global) {
  'use strict';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function time(value) {
    let text = String(value || '').trim().replace(' ', 'T');
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(text)) text += '+08:00';
    return Date.parse(text);
  }
  function validSnapshotId(value) {
    return (typeof value === 'string' && value.trim() !== '')
      || (typeof value === 'number' && Number.isSafeInteger(value) && value > 0);
  }
  const REVIEW_PROVENANCE_FIELDS = [
    'source', 'received_at', 'bar_timestamp_convention', 'freshness_status',
    'freshness_reason', 'reason_code'
  ];
  function projectReviewProvenance(value, hasValidAuditRef, snapshotId) {
    const source = value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    const projected = {};
    for (const key of REVIEW_PROVENANCE_FIELDS) {
      if (typeof source[key] === 'string') {
        const value = key === 'freshness_status' ? source[key].trim() : source[key];
        if (value) projected[key] = value;
      }
    }
    if (!projected.freshness_status) projected.freshness_status = 'unknown';
    if (hasValidAuditRef) {
      projected.audit_ref = {source:'intraday_forecast_journal', snapshot_id:snapshotId};
    }
    return projected;
  }
  function buildSeries(snapshot = {}, records = [], now = Date.now()) {
    const hasSnapshotRef = validSnapshotId(snapshot.id);
    const seen = new Map();
    for (const row of records) {
      const at = time(row.date), values = ['open','high','low','close'].map(key => Number(row[key]));
      if (!Number.isFinite(at) || at > now || !values.every(v => Number.isFinite(v) && v > 0)) continue;
      const [open, high, low, close] = values;
      if (high < Math.max(open, close) || low > Math.min(open, close) || low > high) continue;
      seen.set(at, {at, date: row.date, open, high, low, close});
    }
    const bars = [...seen.values()].sort((a,b) => a.at-b.at).slice(-240);
    const anchorAt = hasSnapshotRef ? time(snapshot.anchor_bar_at) : NaN;
    const anchorPrice = hasSnapshotRef ? Number(snapshot.anchor_price) : NaN;
    const createdAt = time(snapshot.created_at);
    const points = (hasSnapshotRef ? Object.entries(snapshot.predictions || {}) : []).flatMap(([horizon, prediction]) => {
      const at = time(prediction.target_at), price = Number(prediction.price);
      if (prediction.point_available !== true || !Number.isFinite(at) || at <= anchorAt || !(price > 0) || !Number.isFinite(price)) return [];
      return [{at, date: prediction.target_at, price, horizon, forward: Number.isFinite(createdAt) && createdAt < at}];
    }).sort((a,b) => a.at-b.at);
    return {bars, points, anchorAt, anchorPrice, createdAt, hasSnapshotRef};
  }
  function buildAuditView(snapshot = {}, mappingResult = {}) {
    const hasSnapshotRef = validSnapshotId(snapshot.id);
    const result = mappingResult && typeof mappingResult === 'object' && !Array.isArray(mappingResult)
      ? mappingResult : {};
    const hasReviewProvenance = result.review_provenance && typeof result.review_provenance === 'object'
      && !Array.isArray(result.review_provenance);
    const reviewSource = hasReviewProvenance ? result.review_provenance : result;
    const auditRef = result.audit_ref;
    const provenanceAuditRef = reviewSource.audit_ref;
    const forecastRef = result.forecast_ref && typeof result.forecast_ref === 'object'
      ? result.forecast_ref : {};
    const matchesSnapshot = reference => !!reference && typeof reference === 'object'
      && reference.source === 'intraday_forecast_journal'
      && validSnapshotId(reference.snapshot_id)
      && typeof reference.snapshot_id === typeof snapshot.id
      && reference.snapshot_id === snapshot.id;
    const mappedRows = Array.isArray(result.horizon_results) ? result.horizon_results : [];
    const validMappedRows = mappedRows.length > 0 && mappedRows.every(row => row && typeof row === 'object'
      && !Array.isArray(row) && Number.isFinite(Number(row.target_horizon_minutes))
      && row.prediction && typeof row.prediction === 'object' && !Array.isArray(row.prediction)
      && row.evaluation && typeof row.evaluation === 'object' && !Array.isArray(row.evaluation));
    const hasExactSnapshotRef = result.schema_version === 'intraday-prediction-audit-v1'
      && result.snapshot_match_status === 'matched'
      && hasSnapshotRef
      && hasReviewProvenance
      && matchesSnapshot(auditRef)
      && matchesSnapshot(provenanceAuditRef)
      && validSnapshotId(forecastRef.snapshot_id)
      && typeof forecastRef.snapshot_id === typeof snapshot.id
      && forecastRef.snapshot_id === snapshot.id;
    const hasValidAuditRef = hasExactSnapshotRef && result.mapping_status === 'mapped' && validMappedRows;
    const isUnavailable = hasExactSnapshotRef && result.mapping_status === 'unavailable';
    const horizonResults = hasValidAuditRef ? mappedRows.map(row => {
      const prediction = row.prediction;
      const evaluation = row.evaluation;
      return {
        target_horizon_minutes: Number(row.target_horizon_minutes),
        prediction_state: row.prediction_state || 'unknown',
        evaluation_state: row.evaluation_state || evaluation.status || 'unknown',
        maturity_state: row.maturity_state || evaluation.maturity_state || evaluation.status || 'unknown',
        evaluation_reason_code: row.evaluation_reason_code || null,
        prediction,
        evaluation
      };
    }).sort((a,b) => a.target_horizon_minutes-b.target_horizon_minutes) : [];
    const firstPrediction = horizonResults[0]?.prediction || {};
    const serviceReason = result.schema_version === 'intraday-prediction-audit-v1'
      && typeof result.reason_code === 'string' && result.reason_code.trim() ? result.reason_code : null;
    return {
      schema_version: 'intraday-prediction-audit-v1',
      mapping_status: hasValidAuditRef && horizonResults.length ? 'mapped' : isUnavailable ? 'unavailable' : 'unmatched',
      reason_code: !hasSnapshotRef ? 'snapshot_id_missing'
        : hasValidAuditRef ? null
          : serviceReason || (!Object.keys(result).length ? 'journal_provenance_missing' : 'journal_provenance_mismatch_or_invalid'),
      forecast_ref: hasValidAuditRef ? {
        snapshot_id: snapshot.id,
        run_id: forecastRef.run_id || firstPrediction.run_id || null,
        anchor_at: forecastRef.anchor_at || null,
        generated_at: forecastRef.generated_at || null
      } : null,
      model_ref: {
        model_id: snapshot.model_version || 'unknown',
        model_sha256: snapshot.model_sha256 || firstPrediction.model_sha256 || null,
        feature_version: firstPrediction.feature_version || null,
        feature_sha256: snapshot.feature_sha256 || firstPrediction.feature_sha256 || null
      },
      input_ref: {
        input_ref_id: firstPrediction.input_ref_id || firstPrediction.input_batch_id || null,
        input_batch_id: firstPrediction.input_batch_id || null,
        input_batch_sha256: firstPrediction.input_batch_sha256 || null,
        input_sha256: snapshot.input_sha256 || firstPrediction.input_sha256 || null,
        data_source: snapshot.data_source || firstPrediction.data_source || null,
        received_at: snapshot.received_at || firstPrediction.received_at || null,
        received_at_origin: snapshot.received_at_origin || firstPrediction.received_at_origin || null,
        observed_through_at: snapshot.observed_through_at || firstPrediction.observed_through_at || null,
        complete_through_at: snapshot.complete_through_at || firstPrediction.complete_through_at || null,
        watermark_state: snapshot.watermark_state || firstPrediction.watermark_state || 'unknown'
      },
      review_provenance: projectReviewProvenance(reviewSource, hasExactSnapshotRef, snapshot.id),
      horizon_results: horizonResults,
      audit_ref: hasExactSnapshotRef ? {source:'intraday_forecast_journal', snapshot_id:snapshot.id} : null
    };
  }
  function svg(snapshot, records, meta = {}) {
    const series = buildSeries(snapshot, records);
    const {bars, points, anchorAt, anchorPrice} = series;
    const actualStatus = meta.data_status;
    const actualReason = meta.reason_code || '';
    const actualNotice = actualStatus === 'stale'
      ? `行情数据陈旧，当前不可用（${actualReason || 'unknown'}）`
      : actualStatus === 'unavailable'
        ? `行情数据不可用（${actualReason || 'unknown'}）`
        : actualStatus === 'available' && Number(meta.bar_count || 0) === 0
          ? '所选日期当前行情窗口未取得K线，无法据此判断目标是否出现或成熟' : '';
    const freshnessNotice = `行情新鲜度：${esc(meta.freshness_status || 'unknown')}`;
    const ticks = [...new Set([...bars.map(b => b.at), ...points.map(p => p.at),
      ...(Number.isFinite(anchorAt) && anchorPrice > 0 ? [anchorAt] : [])])].sort((a,b) => a-b);
    if (!ticks.length) return `<p role="status">${esc(actualNotice || '该日期没有可展示的真实K线或已冻结价格预测。')}</p><small>${freshnessNotice}</small>`;
    const prices = bars.flatMap(b => [b.low,b.high]).concat(points.map(p => p.price));
    if (anchorPrice > 0) prices.push(anchorPrice);
    const width=900, height=300, left=64, right=25, top=34, bottom=48;
    const low=Math.min(...prices), high=Math.max(...prices), pad=Math.max((high-low)*0.12,high*0.001);
    const x = at => left + ticks.indexOf(at)/Math.max(1,ticks.length-1)*(width-left-right);
    const y = price => top+(high+pad-price)/(high-low+2*pad)*(height-top-bottom);
    const candleWidth=Math.min(7,Math.max(1.5,(width-left-right)/Math.max(1,ticks.length)*0.55));
    const candles=bars.map(b => {
      const color=b.close>=b.open?'#dc2626':'#047857';
      return `<g><title>${esc(b.date)} O ${b.open} H ${b.high} L ${b.low} C ${b.close}</title><line x1="${x(b.at)}" x2="${x(b.at)}" y1="${y(b.high)}" y2="${y(b.low)}" stroke="${color}"/><rect x="${x(b.at)-candleWidth/2}" y="${Math.min(y(b.open),y(b.close))}" width="${candleWidth}" height="${Math.max(1,Math.abs(y(b.open)-y(b.close)))}" fill="${color}"/></g>`;
    }).join('');
    const path = rows => rows.map((p,i) => `${i?'L':'M'}${x(p.at)},${y(p.price)}`).join(' ');
    const actual=path(bars.map(b=>({at:b.at,price:b.close})));
    const start = Number.isFinite(anchorAt)&&anchorPrice>0 ? [{at:anchorAt,price:anchorPrice}] : [];
    const forecasts=[true,false].map(forward => {
      const selected=points.filter(p=>p.forward===forward);
      if(!selected.length) return '';
      const color=forward?'#7c3aed':'#94a3b8';
      return `<path d="${path([...start,...selected])}" fill="none" stroke="${color}" stroke-width="2" stroke-dasharray="6 4"/>`+selected.map(p=>`<circle cx="${x(p.at)}" cy="${y(p.price)}" r="4" fill="${color}"><title>原记录 +${esc(p.horizon)}m ${esc(p.date)} 价格 ${p.price}${forward?'':'（事后记录，不计预测成绩）'}</title></circle>`).join('');
    }).join('');
    const grid=[0,1,2,3].map(i=>{const price=low-pad+(high-low+2*pad)*i/3;return `<line x1="${left}" x2="${width-right}" y1="${y(price)}" y2="${y(price)}" stroke="#e2e8f0"/><text x="${left-8}" y="${y(price)+4}" text-anchor="end" font-size="11">${price.toFixed(2)}</text>`;}).join('');
    const label=at=>{const row=bars.find(b=>b.at===at)||points.find(p=>p.at===at);return esc(String(row?.date||snapshot.anchor_bar_at||'').replace('T',' ').slice(5,16));};
    return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="冻结预测与实际5分钟K线对照" style="width:100%;min-width:600px;background:white"><text x="${left}" y="18" font-size="12">实际K线/蓝色收盘线 · 紫色虚线为原始价格预测 · 灰色虚线为事后记录</text>${grid}${candles}<path d="${actual}" fill="none" stroke="#2563eb" stroke-width="1" opacity=".6"/>${forecasts}<text x="${left}" y="${height-15}" font-size="11">${label(ticks[0])}</text><text x="${width-right}" y="${height-15}" text-anchor="end" font-size="11">${label(ticks.at(-1))}</text></svg><small>行情源：${esc(meta.source||'未记录')}；时间口径：${esc(meta.bar_timestamp_convention||'未知')}；${freshnessNotice}。按记录时间排列，休市和缺失时段不补造K线；预测点连线只便于对照。没有价格点估计的快照只显示实际行情和下方概率复盘。${actualNotice ? ` ${esc(actualNotice)}。` : ''}</small>`;
  }
  function render(target, snapshots, records, actualMeta) {
    if (!target) return;
    const rows=[...(snapshots||[])].filter(row=>row&&validSnapshotId(row.id)).sort((a,b)=>String(b.anchor_bar_at).localeCompare(String(a.anchor_bar_at)));
    if (!rows.length) {
      target.innerHTML='<p role="status">没有带真实快照 ID 的盘中原预测；历史预测不可用。</p>';
      return;
    }
    const draw = index => {
      const snapshot=rows[index]||{};
      const view=buildAuditView(snapshot,snapshot.audit_mapping||{});
      const chartSnapshot=view.mapping_status === 'mapped' ? snapshot : {predictions:{}};
      const field=value=>value==null||value===''?'unknown':esc(value);
      const noActualBars = actualMeta?.data_status === 'available' && Number(actualMeta.bar_count || 0) === 0;
      const actualUnavailable = actualMeta?.data_status === 'unavailable' || actualMeta?.data_status === 'stale';
      const actualStatusText = actualMeta?.data_status === 'stale'
        ? `行情数据陈旧，当前不可用（${actualMeta.reason_code || 'unknown'}）`
        : actualMeta?.data_status === 'unavailable'
          ? `行情数据不可用（${actualMeta.reason_code || 'unknown'}）`
          : noActualBars ? '所选日期当前行情窗口未取得K线，无法据此判断目标是否出现或成熟' : '';
      const actualStatusNotice = actualStatusText ? `<p role="status">${esc(actualStatusText)}</p>` : '';
      const horizons=view.horizon_results.map(item=>{
        const prediction=item.prediction||{},evaluation=item.evaluation||{},probability=prediction.probability||{};
        const pct=value=>Number.isFinite(Number(value))?`${(Number(value)*100).toFixed(1)}%`:'unknown';
        const probs=Object.keys(probability).length?`上涨 ${pct(probability.up)} · 下跌 ${pct(probability.down)} · 震荡 ${pct(probability.neutral)}`:'概率 unavailable';
        const point=prediction.point_available===true&&prediction.price!=null?`点估计 ${field(prediction.price)} 元 (${field(prediction.change_pct)}%)`:'点估计 unavailable';
        const maturity=evaluation.maturity_state||evaluation.status||'unknown';
        const storedEvaluation=['scored','direction_unconfirmed'].includes(evaluation.status)
          && evaluation.actual_change_pct!=null&&Number.isFinite(Number(evaluation.actual_change_pct));
        const pendingTarget=evaluation.status==='pending'&&(prediction.target_at||evaluation.target_at);
        const missingContext=noActualBars||actualUnavailable;
        const contextLabel=missingContext
          ? storedEvaluation ? `已有评价证据（${field(evaluation.status)}；已保存实际 ${field(evaluation.actual_change_pct)}%），当前行情证据缺失`
            : pendingTarget ? `按日志目标时间等待至 ${field(pendingTarget)}；当前行情证据缺失`
              : '目标成熟/评价状态未知；缺少有效保存评价，当前行情证据缺失'
          : `标签成熟 ${field(maturity)}`;
        return `<li>+${field(item.target_horizon_minutes)} 分钟 · 目标 ${field(prediction.target_at||evaluation.target_at)} (${field(prediction.target_time_basis)}) · 预测状态 ${field(item.prediction_state)} · ${probs} · ${point} · ${contextLabel}${!missingContext&&evaluation.reason?` · ${field(evaluation.reason)}`:''}</li>`;
      }).join('');
      const input=view.input_ref,model=view.model_ref,review=view.review_provenance;
      const auditTitle=view.audit_ref
        ? `真实原预测快照 #${field(view.audit_ref.snapshot_id)}`
        : `快照来源未匹配 · ${field(view.reason_code)}`;
      const audit=`<section data-intraday-audit="${field(view.audit_ref?.snapshot_id)}"><strong>${auditTitle}</strong><br>映射状态 ${field(view.mapping_status)} · 审计来源 ${field(review.audit_ref?.source)} · 审计快照 ${field(review.audit_ref?.snapshot_id)}<br>锚点 ${field(view.forecast_ref?.anchor_at)} · 生成 ${field(view.forecast_ref?.generated_at)}<br>模型 ${field(model.model_id)} · SHA-256 ${field(model.model_sha256)}<br>特征版本 ${field(model.feature_version)} · 特征 SHA-256 ${field(model.feature_sha256)}<br>输入引用 ${field(input.input_ref_id)} · 批次 ${field(input.input_batch_id)} · 输入 SHA-256 ${field(input.input_sha256)} · 批次 SHA-256 ${field(input.input_batch_sha256)}<br>预测输入源 ${field(input.data_source)} · 接收 ${field(input.received_at)} (${field(input.received_at_origin)})<br>预测输入观测至 ${field(input.observed_through_at)} · 完整水位 ${field(input.complete_through_at)} · 水位状态 ${field(input.watermark_state)}<br>本次复盘行情源 ${field(review.source)} · 接收 ${field(review.received_at)} · 时间口径 ${field(review.bar_timestamp_convention)}<br>数据新鲜度 ${field(review.freshness_status)} · 原因 ${field(review.freshness_reason||review.reason_code)}</section>`;
      const options=rows.map((row,i)=>{
        const rowView=buildAuditView(row,row.audit_mapping||{});
        const label=rowView.mapping_status==='mapped'
          ? `${row.anchor_bar_at||'unknown'} · ${row.model_version||'unknown'} · #${row.id}`
          : rowView.mapping_status==='unavailable' ? `复盘不可用 · #${row.id}` : `来源未匹配 · #${row.id}`;
        return `<option value="${i}" ${i===index?'selected':''}>${esc(label)}</option>`;
      }).join('');
      target.innerHTML=`<label>选择原预测快照 <select data-review-anchor>${options}</select></label>`+
        `${audit}${view.mapping_status === 'unmatched' ? '<p role="status">复盘来源未匹配，标签/成熟状态不作确认</p>' : view.mapping_status === 'unavailable' ? `<p role="status">复盘数据不可用 · ${field(view.reason_code)}</p>` : ''}${actualStatusNotice}<ul>${horizons||'<li>期限结果 unavailable</li>'}</ul><div style="overflow:auto;margin:8px 0">${svg(chartSnapshot,records||[],actualMeta||{})}</div>`;
      target.querySelector('[data-review-anchor]')?.addEventListener('change', event=>draw(Number(event.target.value)));
    };
    draw(0);
  }
  global.LumoIntradayReviewChart={buildSeries,buildAuditView,render};
})(window);
