/* Display-only conditional scenarios. No forecasts, network, or storage writes. */
(function(root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    root.LumoConditionalScenarios = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function() {
    const finite = x => typeof x === 'number' && Number.isFinite(x);
    const positive = x => finite(x) && x > 0;
    const esc = x => String(x == null ? '' : x).replace(/[&<>"']/g, c => (
        {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
    const price = x => positive(x) ? x.toFixed(2) : '待核';
    function validBar(b) {
        return b && positive(b.open) && positive(b.high) && positive(b.low) && positive(b.close)
            && b.high >= Math.max(b.open,b.close) && b.low <= Math.min(b.open,b.close)
            && /^\d{4}-\d{2}-\d{2}$/.test(String(b.date));
    }
    function calculate(input) {
        const bars = Array.isArray(input.bars) ? input.bars : [];
        const valid = bars.length >= 21 && bars.every(validBar)
            && bars.every((b,i) => !i || String(b.date).slice(0,10) > String(bars[i-1].date).slice(0,10));
        const out = {main:null, contributions:[], missing:[], conflicts:[], levels:{}, bars:valid ? bars.slice(-3) : []};
        const add = (key, label, score, detail) => {
            out.contributions.push({key, label, score, detail});
            if (score === null) out.missing.push(label);
        };
        const rank = input.rank;
        if (rank && rank.status === 'available' && rank.signal_date === input.day
            && rank.pool_id && rank.pool_count >= 5 && finite(rank.rank_percentile)
            && rank.rank_percentile >= 0 && rank.rank_percentile <= 100) {
            const p = rank.rank_percentile;
            add('rank','同日 M1 分位',p >= 65 ? 1 : p < 40 ? -1 : 0,
                p.toFixed(2) + '% · ' + rank.signal_date + ' · 池 ' + rank.pool_count + ' · ' + rank.pool_id);
        } else add('rank','同日 M1 分位',null,
            '缺同股、同锚、同池及截止前有效排名'
            + (rank?.previous_signal_date ? '；最近记录 '+rank.previous_signal_date+'，历史或未核，不计入' : '')
            + (rank?.reason === 'ledger_lineage_schema_unavailable' ? '；旧账本缺少输入溯源字段' : ''));
        let chips = null, pressure = null, support = null, target = null;
        let breakout = false, breakdown = false, fade = false, fake = false, volumeReady = false;
        if (valid) {
            const last = bars[bars.length-1], prior = bars.slice(-21,-1);
            pressure = Math.max(...prior.map(b => b.high));
            support = Math.min(...prior.map(b => b.low));
            const higher = bars.slice(-120,-21).map(b => b.high).filter(p => p > Math.max(pressure,last.close));
            target = higher.length ? Math.min(...higher) : null;
            const supplied = input.chartEvidence || {};
            const chip = supplied.chips;
            if (chip && bars.slice(-120).length >= 20 && bars.slice(-120).every(b=>positive(b.volume)) && chip.available === true && positive(chip.avg_cost) && positive(chip.peak_price)
                && finite(chip.profit_ratio_pct) && chip.profit_ratio_pct >= 0 && chip.profit_ratio_pct <= 100
                && finite(chip.loss_ratio_pct) && Math.abs(chip.latest_close-last.close) <= .0002) {
                const profile = Array.isArray(chip.profile) ? chip.profile.filter(p =>
                    positive(p.price) && finite(p.weight) && p.weight >= 0) : [];
                chips={profit:chip.profit_ratio_pct, loss:chip.loss_ratio_pct, mean:chip.avg_cost,
                    peak:chip.peak_price, profile, fade:chip.distribution_fade_risk === true,
                    basis:chip.basis, shift:chip.peak_shift_5d_pct};
                const below=profile.filter(p => p.price < Math.min(last.close,support) && p.weight > 0)
                    .sort((a,b)=>b.weight-a.weight);
                chips.lowerPeak=below.length ? below[0].price : null;
            }
            volumeReady = positive(last.volume) && prior.every(b => positive(b.volume));
            if (volumeReady) {
                const avg=prior.reduce((s,b)=>s+b.volume,0)/20;
                breakout = last.close > pressure && last.volume >= 1.5*avg;
                fake = last.high > pressure && last.close <= pressure && last.volume >= 1.5*avg;
                breakdown = last.close < support;
                const action=supplied.price_action;
                fade=!!(action && action.available && action.counts && action.counts.gap_up_fade_3d >= 2);
            }
        }
        const last=valid ? bars[bars.length-1] : null;
        const downTarget=last && positive(support)
            ? (last.close > support ? support : chips && chips.lowerPeak) : null;
        out.levels={pressure,support,target,chips,downTarget};
        if (chips) {
            const loss=chips.loss;
            add('chips','筹码估算',chips.profit >= 60 ? 1 : loss >= 70 ? -1 : 0,
                '盈利 '+chips.profit.toFixed(1)+'% · 套牢 '+loss.toFixed(1)+'% · 均成本 '+price(chips.mean)+'（日线量价衰减估算）');
        } else add('chips','筹码估算',null,'缺完整正成交量或价格分布');
        const risk=input.risk || {};
        const riskKnown = risk.verified === true && finite(risk.score) && risk.score >= 0 && risk.score <= 100
            && typeof risk.fade === 'boolean' && (risk.clear === true || risk.fade || risk.hard === true || risk.score >= 75);
        const hard = risk.verified === true && risk.hard === true;
        const defense = hard || (riskKnown && (risk.fade || risk.score >= 75));
        if (riskKnown) add('risk','风险与退潮',defense ? -1 : risk.clear === true && !risk.fade && risk.score < 65 ? 1 : 0,
            '风险 '+risk.score.toFixed(1)+' · '+(risk.fade ? '已确认退潮' : risk.clear ? '已核未触发退潮' : '观察状态，未计安全加分')+(hard ? ' · 硬红线' : ''));
        else add('risk','风险与退潮',null,hard ? '已触发硬红线，其他风险证据待核' : '风险或退潮证据未核实');
        if (Array.isArray(risk.warnings)) {
            for (const warning of risk.warnings) {
                if (typeof warning === 'string' && warning.trim()) out.conflicts.push('已核风险提示：' + warning);
            }
        }
        if (valid && volumeReady) add('price','量价结构',breakout ? 1 : (fake || breakdown || fade) ? -1 : 0,
            breakout ? '放量收盘突破近20日压力' : fake ? '放量冲高回落' : breakdown ? '收盘跌破近20日支撑' : fade ? '近3日反复高开低走' : '未确认突破或破位');
        else add('price','量价结构',null,'缺完整 OHLCV 窗口');
        const scores=out.contributions.filter(c => c.score !== null).map(c => c.score);
        if (scores.some(s => s > 0) && scores.some(s => s < 0)) out.conflicts.push('各项信号方向存在冲突');
        const sum=scores.reduce((a,b)=>a+b,0);
        if (defense) {
            if (positive(downTarget) && downTarget < last.close) out.main='down';
            else out.conflicts.push('防守优先，缺少可用下方支撑，暂不绘制主线');
        } else if (scores.length === 4 && riskKnown && volumeReady && valid) {
            if (sum >= 2 && breakout && positive(target)) out.main='up';
            else if (sum <= -2 && (fake || breakdown || fade) && positive(downTarget) && downTarget < last.close) out.main='down';
            else if (chips && positive(chips.mean)) out.main='flat';
        }
        if (chips && chips.fade) out.conflicts.push('筹码上移松动预警，盈利盘信号需谨慎');
        out.defense=defense;
        return out;
    }
    // Only a frozen first-session estimate can supply the blue marker.
    function closeChart(bars, context = {}) {
        const {snapshot, code, source, next, archived = [], historical = false} = context;
        const date = b => String(b.date).slice(0,10);
        const grouped = new Map();
        bars.filter(validBar).forEach(b => {
            const key = date(b);
            if (!grouped.has(key)) grouped.set(key, []);
            grouped.get(key).push(b);
        });
        // A duplicated session is ambiguous; do not silently choose one candle.
        const rows = [...grouped.entries()].filter(([, values]) => values.length === 1)
            .map(([, values]) => values[0]).sort((a,b) => date(a).localeCompare(date(b)));
        if (!rows.length) return '';
        const last = date(rows.at(-1));
        const src = v => String(v || '').trim().toLowerCase();
        const day = v => /^\d{4}-\d{2}-\d{2}$/.test(v);
        const h = snapshot?.horizon_results?.find?.(r => r?.horizon_sessions === 1);
        const saved = snapshot?.origin_mode === 'prospective' && snapshot.data_status === 'available'
            && snapshot.forecast_id && snapshot.code === code
            && h?.availability === 'available' && h.target_resolution === 'confirmed'
            ? {...snapshot.input_ref, ...h, code:snapshot.code, anchor_date:snapshot.anchor?.date,
               anchor_price:snapshot.anchor?.price, generated_at:snapshot.generated_at,
               model_id:snapshot.model_ref?.model_id, forecast_id:snapshot.forecast_id} : null;
        const archivedForSnapshot = context.forecastId
            ? archived.filter(r=>r?.forecast_id===context.forecastId
                && r?.anchor_date===context.anchor && r?.target_date===next)
            : [];
        const candidates = [saved, ...archivedForSnapshot];
        const point = candidates.find(r => {
            if (!r || r.code !== code || r.horizon_sessions !== 1 || !positive(r.point_price)
                || !r.forecast_id || !context.forecastId || r.forecast_id !== context.forecastId
                || !day(r.anchor_date) || !day(r.target_date) || r.target_date <= r.anchor_date
                || r.anchor_date !== context.anchor || (day(next) && r.target_date !== next)
                || !src(source) || src(r.source)!==src(source) || r.price_adjustment!=='qfq'
                || r.price_adjustment_evidence !== 'front_adjusted_as_of_'+r.anchor_date
                || (context.basisReference && r.price_adjustment_evidence !== context.basisReference)
                || (historical && r.anchor_date !== context.anchor)) return false;
            const generated = Date.parse(r.generated_at);
            const ix = rows.findIndex(b => date(b) === r.anchor_date);
            return ix >= 0 && positive(r.anchor_price) && Math.abs(rows[ix].close-r.anchor_price)<0.005
                && generated >= Date.parse(r.anchor_date+'T15:00:00+08:00')
                && generated < Date.parse(r.target_date+'T00:00:00+08:00')
                && (r.target_date === date(rows[ix+1] || {}) ||
                    (!rows[ix+1] && r.anchor_date===last && r.target_date===next));
        });
        const target = point?.target_date || next;
        const anchor = point?.anchor_date || context.anchor || last;
        const actual = rows.filter(b=>date(b)<=anchor).slice(-3);
        const observed = rows.find(b=>date(b)===target && date(b)>anchor) || null;
        if (observed) actual.push(observed);
        const prices = actual.flatMap(b=>[b.low,b.high]);
        if (point) prices.push(point.point_price);
        if (!prices.length) return '';
        const max=Math.max(...prices), min=Math.min(...prices), pad=Math.max((max-min)*.15,max*.002);
        const y=v=>18+150*(max+pad-v)/(max-min+2*pad);
        const x=i=>82+86*i, tx=x(actual.length-(observed?1:0));
        let svg='<svg viewBox="0 0 460 204" style="width:100%;max-width:680px;display:block;margin:auto" role="img" aria-label="实际日K线与下一交易日预测收盘价">';
        for (let i=0;i<3;i++) {
            const v=min+(max-min)*i/2;
            if (max===min && i) break;
            svg+='<path d="M50 '+y(v)+'H448" stroke="#e2e8f0"/><text x="45" y="'+(y(v)+4)+'" text-anchor="end" fill="#64748b" font-size="11">'+price(v)+'</text>';
        }
        const label=(xx,d)=>'<text x="'+xx+'" y="191" text-anchor="middle" fill="#475569" font-size="12">'+esc(d.slice(5))+'</text>';
        actual.forEach((b,i)=>{
            const color=b.close>b.open?'#d82f40':b.close<b.open?'#078655':'#475569';
            const top=Math.min(y(b.open),y(b.close)), height=Math.abs(y(b.open)-y(b.close));
            svg+='<g data-candle="'+esc(date(b))+'"><title>'+esc(date(b))+' 开 '+price(b.open)+' 高 '+price(b.high)+' 低 '+price(b.low)+' 收 '+price(b.close)+'</title>'
                +'<path d="M'+x(i)+' '+y(b.high)+'V'+y(b.low)+'" stroke="'+color+'" stroke-width="1.5"/>'
                +'<rect x="'+(x(i)-11)+'" y="'+top+'" width="22" height="'+Math.max(1,height)+'" fill="'+color+'"/></g>'+label(x(i),date(b));
        });
        if (!observed && day(target) && target>anchor) svg+=label(tx,target);
        if (point) {
            const py=y(point.point_price);
            svg+='<circle data-forecast="1" cx="'+tx+'" cy="'+py+'" r="5" stroke="white" stroke-width="2" fill="#2563eb"/>'
                +'<text x="'+(tx+18)+'" y="'+(py+5)+'" font-size="14" fill="#1d4ed8" font-weight="700">'+price(point.point_price)+'</text>';
        }
        const title = point ? esc(target)+' · 预测收盘 '+price(point.point_price)+' 元'
            +(point.model_id==='zero-return-b0-v1'?'（B0 昨收基线）':'') : '实际日 K 线';
        return '<div class="three-day-scenario-head"><h3>'+title+'</h3></div>'+svg+'</svg>'
            +(observed ? '<p>事后实际 · '+esc(target)+' 收盘 '+price(observed.close)+' 元'
            +(point?' · 实际减预测 '+(observed.close-point.point_price >= 0 ? '+' : '−')
                +Math.abs(observed.close-point.point_price).toFixed(2)+' 元':'')+'</p>':'')
            +(!point?'<p class="muted">未取得同口径、目标日前冻结的次日预测，暂不标点。</p>':'');
    }
    function verifyOutcome(rows, target, code, metadata, verificationAt = Date.now()) {
        const fail = reason => ({ok:false, reason, bar:null, ref:null});
        const day = String(target || '').slice(0,10);
        if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return fail('目标交易日无效');
        const targetRows = (Array.isArray(rows) ? rows : [])
            .filter(row => String(row?.date || '').slice(0,10) === day);
        if (targetRows.length !== 1) return fail(targetRows.length ? '目标日行情重复或冲突' : '没有目标日行情');
        const bar = targetRows[0];
        if (!validBar(bar)) return fail('目标日 OHLC 不合法');
        if (metadata?.data_stale === true || String(metadata?.data_as_of || '') < day)
            return fail('行情未覆盖目标日或已过期');
        const contract = metadata?.adjustment_contract || {};
        if (contract.adjustment_mode !== 'qfq' || contract.basis_reference_status !== 'known'
            || !/^front_adjusted_as_of_\d{4}-\d{2}-\d{2}$/.test(String(contract.basis_reference || '')))
            return fail('目标日复权口径未核验');
        const map = metadata?.source_observation_ref_by_trade_date;
        const ref = map && typeof map === 'object' && !Array.isArray(map) ? map[day] : null;
        const source = String(metadata?.source || contract.source || '').trim().toLowerCase();
        if (!ref || ref.code !== code || ref.trade_date !== day || !source
            || String(ref.source || '').trim().toLowerCase() !== source
            || String(contract.source || '').trim().toLowerCase() !== source
            || !String(ref.batch_id || '').trim()
            || !/^[0-9a-f]{64}$/i.test(String(ref.payload_sha256 || '')))
            return fail('缺少该股票、目标日及来源批次的精确引用');
        const refs = Array.isArray(metadata?.source_observation_refs) ? metadata.source_observation_refs : [];
        const batchRefs = refs.filter(item => item?.batch_id === ref.batch_id);
        if (batchRefs.length !== 1 || batchRefs[0]?.code !== code
            || String(batchRefs[0]?.source || '').trim().toLowerCase() !== source
            || String(batchRefs[0]?.payload_sha256 || '').toLowerCase() !== String(ref.payload_sha256).toLowerCase()
            || batchRefs[0]?.received_at !== ref.received_at)
            return fail('目标日引用与行情批次清单不一致');
        const received = Date.parse(ref.received_at || '');
        const closeAt = Date.parse(day+'T15:00:00+08:00');
        const verifiedAt = typeof verificationAt === 'number' ? verificationAt : Date.parse(verificationAt || '');
        if (!Number.isFinite(received) || !Number.isFinite(closeAt) || !Number.isFinite(verifiedAt)
            || received < closeAt || received > verifiedAt)
            return fail('目标日接收时间不在收盘后至核验时点之间');
        return {ok:true, reason:'目标日行情及来源批次已核验', bar, ref,
            basis:String(contract.basis_reference), source:String(metadata.source || contract.source)};
    }
    function outcomeChart(outcome, reason = '') {
        if (!outcome?.ok || !validBar(outcome.bar)) return '';
        const b=outcome.bar, low=b.low, high=b.high, span=Math.max(high-low,Math.max(high,low)*0.003);
        const pad=span*0.28, min=low-pad, max=high+pad;
        const y=v=>18+144*(max-v)/(max-min), x=220;
        const color=b.close>b.open?'#d82f40':b.close<b.open?'#078655':'#475569';
        const bodyTop=Math.min(y(b.open),y(b.close)), bodyHeight=Math.max(2,Math.abs(y(b.open)-y(b.close)));
        let svg='<svg viewBox="0 0 300 190" role="img" aria-label="独立价格轴的目标日真实日K线">';
        for(let i=0;i<3;i++){
            const v=max-(max-min)*i/2;
            svg+='<path d="M42 '+y(v)+'H286" stroke="#e2e8f0"/><text x="36" y="'+(y(v)+4)+'" text-anchor="end" fill="#64748b" font-size="11">'+price(v)+'</text>';
        }
        svg+='<g data-outcome-candle="'+esc(String(b.date).slice(0,10))+'"><title>'+esc(String(b.date).slice(0,10))
            +' 开 '+price(b.open)+' 高 '+price(b.high)+' 低 '+price(b.low)+' 收 '+price(b.close)+'</title>'
            +'<path d="M'+x+' '+y(b.high)+'V'+y(b.low)+'" stroke="'+color+'" stroke-width="2"/>'
            +'<rect x="'+(x-18)+'" y="'+bodyTop+'" width="36" height="'+bodyHeight+'" fill="'+color+'"/></g>'
            +'<text x="'+x+'" y="181" text-anchor="middle" fill="#475569" font-size="12">'+esc(String(b.date).slice(5,10))+'</text></svg>';
        return '<section class="three-day-outcome-card"><div class="three-day-scenario-head"><h3>目标日真实 K 线 · 独立价格轴</h3></div>'
            +svg+'<p><b>'+esc(String(b.date).slice(0,10))+'</b> · 开 '+price(b.open)+' / 高 '+price(b.high)
            +' / 低 '+price(b.low)+' / 收 '+price(b.close)+' 元</p><p>来源 '+esc(outcome.source)
            +' · 复权基准 '+esc(outcome.basis)+' · 批次 '+esc(outcome.ref.batch_id)+'</p>'
            +'<p class="muted">'+esc(reason || '与冻结预测分开展示，不计算误差。')+'</p></section>';
    }
    function pairCharts(forecastHtml, outcomeHtml) {
        if (!outcomeHtml) return forecastHtml;
        return '<div class="three-day-chart-pair"><section class="three-day-forecast-card">'+forecastHtml+'</section>'
            +outcomeHtml+'</div>';
    }
    function render(result, bars, future, day, archive, context) {
        const last=bars[bars.length-1];
        if (!last || !result.bars.length) return '<p>有效日线不足，条件路径待核。</p>';
        const l=result.levels, c=l.chips;
        const paths=[
            {id:'up', color:'#dc2626', name:'红色 · 放量突破', end:l.target, condition:'放量收盘站稳压力 '+price(l.pressure)+'，再观察历史高位 '+price(l.target)},
            {id:'flat', color:'#2563eb', name:'蓝色 · 区间震荡', end:c && c.mean, condition:'收盘维持区间，观察均成本 '+price(c && c.mean)},
            {id:'down', color:'#15803d', name:'绿色 · 破位防守', end:l.downTarget, condition:'支撑 '+price(l.support)+'；未破位观察支撑，已破位观察更低主峰 '+price(c && c.lowerPeak)}
        ];
        const actual=result.bars;
        const target=String(context.next || '').slice(0,10);
        const after=Array.isArray(future) ? future.filter(validBar)
            .filter(b=>String(b.date).slice(0,10)===target).slice(0,1) : [];
        const svg=closeChart([...bars,...after], {...context,anchor:day});
        const outcome=context?.uncomparedOutcome
            ? outcomeChart(context.uncomparedOutcome,context.uncomparedReason) : '';
        const chartPair=pairCharts(svg,outcome);
        const separateOutcomeRow=context?.uncomparedOutcome?.ok
            ? '<tr><td>'+esc(String(context.uncomparedOutcome.bar.date).slice(0,10))+'</td><td>实际行情（口径不可比）</td><td>'
                +price(context.uncomparedOutcome.bar.close)+'</td><td>'+price(context.uncomparedOutcome.bar.low)+' – '
                +price(context.uncomparedOutcome.bar.high)+'</td></tr>' : '';
        const rows=actual.map(b=>'<tr><td>'+esc(String(b.date).slice(0,10))+'</td><td>实际日线</td><td>'+price(b.close)+'</td><td>'+price(b.low)+' – '+price(b.high)+'</td></tr>')
            .concat(after.map(b=>'<tr><td>'+esc(String(b.date).slice(0,10))+'</td><td>事后实际</td><td>'+price(b.close)+'</td><td>'+price(b.low)+' – '+price(b.high)+'</td></tr>')).join('')
            + separateOutcomeRow;
        return chartPair + (result.warnings || []).map(w=>'<p>'+esc(w)+'</p>').join('')
            +'<details><summary>盘后条件路径与风险依据 · '+esc(day)+'</summary>'
            +'<p>锚点收盘 '+price(last.close)+' · '+(result.main?'主示意：'+esc(paths.find(p=>p.id===result.main).name):'证据不足或条件未确认，暂不设主线')+'</p>'
            +'<p>以下条件不代表概率或逐日预测价格。</p>'
            +'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px">'
            +paths.map(p=>'<section style="border-left:3px solid '+p.color+';padding:8px;overflow-wrap:anywhere"><b>'+esc(p.name)+(result.main===p.id?' · 主示意':'')+'</b><p>'+esc(p.condition)+'</p></section>').join('')+'</div>'
            +(c ? '<p>筹码主峰 '+price(c.peak)+' · 均成本 '+price(c.mean)+' · 盈利 '+c.profit.toFixed(1)+'% · 套牢 '+c.loss.toFixed(1)+'%。红色为现价下方估算筹码，绿色为上方。</p>' : '')
            +'<div class="three-day-scenario-basis"><b>四项条件依据</b><ul>'
            +result.contributions.map(v=>'<li><b>'+esc(v.label)+' '+(v.score===null?'待核':v.score>0?'+1':v.score<0?'−1':'0')+'</b> · '+esc(v.detail)+'</li>').join('')
            +'</ul>'+'<p>'+esc(result.missing.length?'缺项：'+result.missing.join('、'):'四项均有可用依据')+'；'
            +esc(result.conflicts.join('；') || '无已识别方向冲突')+(result.defense?'；硬红线或高风险优先防守':'')+'</p></div>'
            +'<div class="six-day-table-wrap"><table class="six-day-table"><thead><tr><th>交易日</th><th>性质</th><th>收盘</th><th>实际低高</th></tr></thead><tbody>'+rows+'</tbody></table></div>'
            +'<p>Kronos 仅供本地实验对照，未自动调用，不参与条件主图或正式准入。</p></details>'+(archive||'');
    }
    return {calculate, render, validBar, closeChart, verifyOutcome, outcomeChart, pairCharts};
});
