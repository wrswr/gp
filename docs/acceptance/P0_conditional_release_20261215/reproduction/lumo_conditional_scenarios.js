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
            && /^\d{4}-\d{2}-\d{2}/.test(String(b.date));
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
    function render(result, bars, future, day, archive) {
        const last=bars[bars.length-1];
        if (!last || !result.bars.length) return '<p>有效日线不足，条件路径待核。</p>';
        const l=result.levels, c=l.chips;
        const paths=[
            {id:'up', color:'#dc2626', name:'红色 · 放量突破', end:l.target, condition:'放量收盘站稳压力 '+price(l.pressure)+'，再观察历史高位 '+price(l.target)},
            {id:'flat', color:'#2563eb', name:'蓝色 · 区间震荡', end:c && c.mean, condition:'收盘维持区间，观察均成本 '+price(c && c.mean)},
            {id:'down', color:'#15803d', name:'绿色 · 破位防守', end:l.downTarget, condition:'支撑 '+price(l.support)+'；未破位观察支撑，已破位观察更低主峰 '+price(c && c.lowerPeak)}
        ];
        const actual=result.bars, after=Array.isArray(future) ? future.filter(validBar).slice(0,3) : [];
        const values=actual.flatMap(b=>[b.high,b.low]).concat(after.map(b=>b.close),
            paths.map(p=>p.end).filter(positive),[l.pressure,l.support].filter(positive),
            c && c.profile ? c.profile.map(p=>p.price).filter(positive) : []);
        const min=Math.min(...values), max=Math.max(...values), pad=Math.max((max-min)*.12,last.close*.005);
        const lo=min-pad, hi=max+pad, x=i=>42+i*72, y=p=>154-(p-lo)/(hi-lo)*130;
        const line=(pts)=>pts.map((p,i)=>(i?'L':'M')+x(p.i).toFixed(1)+' '+y(p.p).toFixed(1)).join(' ');
        const actualLine=line(actual.map((b,i)=>({i,p:b.close})));
        const futureLine=line([{i:2,p:last.close},...after.map((b,i)=>({i:i+3,p:b.close}))]);
        const profile=c && Array.isArray(c.profile) ? c.profile.filter(p=>p.price >= lo && p.price <= hi) : [];
        const maxWeight=profile.length ? Math.max(...profile.map(p=>p.weight)) : 0;
        const profileSvg=maxWeight > 0 ? '<g aria-label="同批次衰减筹码分布"><text x="432" y="11" font-size="10" fill="#475569">筹码分布</text>'
            +profile.map(p=>'<rect x="430" y="'+Math.max(12,y(p.price)-1).toFixed(1)+'" width="'+(95*p.weight/maxWeight).toFixed(1)
                +'" height="2.5" fill="'+(p.price<=last.close?'#dc2626':'#15803d')+'"><title>'+price(p.price)+'</title></rect>').join('')+'</g>' : '';
        const svg='<svg role="img" aria-label="实际收盘与条件路径示意" viewBox="0 0 550 186" style="width:100%;max-width:760px;display:block">'
            +'<path d="M 42 12 V 156 H 420" fill="none" stroke="#94a3b8"/>'
            +paths.map(p=>{
                if (!positive(p.end) || (p.id === 'up' && p.end <= last.close) || (p.id === 'down' && p.end >= last.close)) return '';
                const active=result.main===p.id;
                const d=line([{i:2,p:last.close},{i:5,p:p.end}]);
                return (active?'<path d="'+d+'" stroke="'+p.color+'" stroke-width="13" opacity=".13" fill="none"/>':'')
                    +'<path d="'+d+'" stroke="'+p.color+'" stroke-width="'+(active?3.5:1.6)+'" stroke-dasharray="5 4" fill="none"><title>'+esc(p.name)+' 条件示意</title></path>';
            }).join('')
            +actual.map((b,i)=>'<line x1="'+x(i)+'" x2="'+x(i)+'" y1="'+y(b.high)+'" y2="'+y(b.low)+'" stroke="#64748b"/>').join('')
            +'<path d="'+actualLine+'" fill="none" stroke="#334155" stroke-width="2.5"/>'
            +(after.length?'<path d="'+futureLine+'" fill="none" stroke="#64748b" stroke-width="2.5"/>':'')
            +actual.map((b,i)=>'<circle cx="'+x(i)+'" cy="'+y(b.close)+'" r="3" fill="#334155"/><text x="'+x(i)+'" y="174" text-anchor="middle" font-size="10">'+esc(String(b.date).slice(5,10))+'</text>').join('')
            +'<text x="186" y="174" font-size="10">条件区</text><text x="330" y="174" font-size="10">示意终点</text>'+profileSvg+'</svg>';
        const rows=actual.map(b=>'<tr><td>'+esc(String(b.date).slice(0,10))+'</td><td>实际日线</td><td>'+price(b.close)+'</td><td>'+price(b.low)+' – '+price(b.high)+'</td></tr>')
            .concat(after.map(b=>'<tr><td>'+esc(String(b.date).slice(0,10))+'</td><td>事后实际</td><td>'+price(b.close)+'</td><td>'+price(b.low)+' – '+price(b.high)+'</td></tr>')).join('');
        return '<div class="three-day-scenario-head"><h3>盘后条件路径</h3><span class="pill">'+esc(day)+'</span></div>'
            +'<p>锚点收盘 '+price(last.close)+' · '+(result.main?'主示意：'+esc(paths.find(p=>p.id===result.main).name):'证据不足或条件未确认，暂不设主线')+'</p>'
            +svg+'<p>深灰为实际收盘，浅灰为事后实际；彩色虚线为条件示意，浅色加粗仅突出主示意，不代表概率或逐日预测价格。</p>'
            +'<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px">'
            +paths.map(p=>'<section style="border-left:3px solid '+p.color+';padding:8px;overflow-wrap:anywhere"><b>'+esc(p.name)+(result.main===p.id?' · 主示意':'')+'</b><p>'+esc(p.condition)+'</p></section>').join('')+'</div>'
            +(c ? '<p>筹码主峰 '+price(c.peak)+' · 均成本 '+price(c.mean)+' · 盈利 '+c.profit.toFixed(1)+'% · 套牢 '+c.loss.toFixed(1)+'%。红色为现价下方估算筹码，绿色为上方。</p>' : '')
            +'<div class="three-day-scenario-basis"><b>四项条件依据</b><ul>'
            +result.contributions.map(v=>'<li><b>'+esc(v.label)+' '+(v.score===null?'待核':v.score>0?'+1':v.score<0?'−1':'0')+'</b> · '+esc(v.detail)+'</li>').join('')
            +'</ul>'+(result.warnings || []).map(w=>'<p>'+esc(w)+'</p>').join('')+'<p>'+esc(result.missing.length?'缺项：'+result.missing.join('、'):'四项均有可用依据')+'；'
            +esc(result.conflicts.join('；') || '无已识别方向冲突')+(result.defense?'；硬红线或高风险优先防守':'')+'</p></div>'
            +'<div class="six-day-table-wrap"><table class="six-day-table"><thead><tr><th>交易日</th><th>性质</th><th>收盘</th><th>实际低高</th></tr></thead><tbody>'+rows+'</tbody></table></div>'
            +(archive||'')+'<p>Kronos 仅供本地实验对照，未自动调用，不参与条件主图或正式准入。</p>';
    }
    return {calculate, render, validBar};
});