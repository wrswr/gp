"""Read-only 51-stock retrospective ablation. No live admission or PIT claims."""
import json
import argparse
import sqlite3
from datetime import date, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
from analysis.factors.daily import compute_daily_factors
from analysis.factors.daily_structure import compute_daily_structure_factors
from analysis.factors import research_families as rf

ROOT = Path(__file__).resolve().parents[1]
END = '2026-12-10'
JOB = '9860b4087b54'


def db(name):
    return sqlite3.connect((ROOT/'runtime/data'/name).as_uri()+'?mode=ro', uri=True, timeout=15.0)


def _market_contexts(dates, market, signal_start):
    def valid(rows, fields):
        if any(row is None for row in rows):
            return False
        try:
            values=np.asarray([[row.get(field) for field in fields] for row in rows],dtype=float)
        except (TypeError,ValueError):
            return False
        return bool(np.isfinite(values).all() and (values>0).all())

    contexts={}
    for i,d in enumerate(dates):
        if d < signal_start:
            continue
        # Context windows have independent requirements. Missing the 273-bar
        # regime window must not remove otherwise usable signal dates/families.
        long_days=dates[max(0,i-272):i+1]
        long_hist=[market.get(k) for k in long_days]
        f1_days=dates[max(0,i-60):i+1]
        f1_hist=[market.get(k) for k in f1_days]
        benchmark_history=(f1_hist if len(f1_hist)==61 and valid(f1_hist,('close',)) else None)
        trend=None
        if len(long_hist)==273 and valid(long_hist,('open','high','low','close')):
            close=np.array([m['close'] for m in long_hist])
            vol=pd.Series(np.diff(np.log(close))).rolling(20).std().dropna().tail(252)
            adx=rf._adx14(long_hist)
            if adx is not None and len(vol)==252:
                trend=bool(adx>=25 and (vol<=vol.iloc[-1]).mean()<.9)
        future_index=[market.get(k) for k in dates[i+1:i+6]]
        benchmark_return=(future_index[-1]['close']/future_index[0]['open']-1
                          if len(future_index)==5 and valid(future_index,('open','close')) else None)
        # Preserve every requested signal date. Each downstream family/label
        # checks only the specific context it consumes.
        contexts[i]=(benchmark_history,trend,benchmark_return)
    return contexts


def _normalize_panel_history(rows):
    """Validate one stock's 61-session input without inventing missing volume."""
    if len(rows) != 61:
        return None, "stock_history_under_61_bars"
    if any(row is None for row in rows):
        return None, "stock_history_missing_session"
    bars, error = rf._normalize_bars(rows, require_amount=True)
    if error:
        return None, error
    for field in ("volume", "amount"):
        for row in bars:
            value = row.get(field)
            try:
                value = float(value)
            except (TypeError, ValueError, OverflowError):
                return None, f"{field}_missing_or_nonfinite"
            if not np.isfinite(value):
                return None, f"{field}_missing_or_nonfinite"
            if value <= 0:
                return None, f"{field}_nonpositive"
    return bars, None


def panel(job_id=JOB, end_date=END, source='baostock', start_date=None, diagnostics=None):
    end_date = str(end_date)[:10]
    end_key = end_date.replace('-', '')
    signal_start = str(start_date or '2025-01-01')[:10]
    # Keep a separate warm-up range for the longest factor window. About 450
    # calendar days supplies 273 market sessions while preserving the requested
    # signal start date.
    warmup_start = (date.fromisoformat(signal_start)-timedelta(days=450)).isoformat()
    warmup_key = warmup_start.replace('-', '')
    jobs = db('webui_jobs.sqlite')
    job = jobs.execute('select params_json from webui_jobs where id=?', (job_id,)).fetchone()
    if not job:
        raise ValueError(f'webui_job_not_found:{job_id}')
    codes = json.loads(job[0])['stock_codes']
    assert len(set(codes)) == len(codes) == 51
    con = db('lumo_data.sqlite')
    con.row_factory = sqlite3.Row
    cal = [str(r[0]) for r in con.execute(
        "select cal_date from trade_calendar where is_open=1 and cal_date between ? and ? order by cal_date",
        (warmup_key, end_key),
    )]
    dates = [f'{d[:4]}-{d[4:6]}-{d[6:]}' for d in cal]
    market = {r['date']:dict(r) for r in con.execute("""select substr(trade_date,1,4)||'-'||substr(trade_date,5,2)||'-'||substr(trade_date,7,2) date,
        open,high,low,close from market_daily where ts_code='000300.SH' and trade_date between ? and ?""", (warmup_key, end_key))}
    # Missing long index history only disables F4. Missing recent index
    # history only disables F1. Missing future index prices only withholds the
    # beta-adjusted residual label; none may remove a signal row.
    contexts=_market_contexts(dates,market,signal_start)
    print('dates',len(contexts),flush=True)
    excluded_rows={}
    excluded_batches={}
    output_rows=0

    def exclude_batch(reason):
        excluded_batches[reason]=excluded_batches.get(reason,0)+1

    for code in sorted(codes):
        b = con.execute("""select * from ohlcv_observation_batch where source=? and code=? and frequency='1d'
            and fetch_status='success' and adjustment_contract_status='known' and row_count>400
            and observed_end like ? order by received_at desc,batch_id limit 1""",(source,code,end_date+'%')).fetchone()
        if b is None:
            exclude_batch('verified_qfq_batch_missing')
            continue
        try:
            contract = json.loads(b['adjustment_contract_json'])
        except (TypeError, ValueError):
            exclude_batch('adjustment_contract_json_invalid')
            continue
        if not isinstance(contract, dict) or not isinstance(contract.get('parameters'), dict):
            exclude_batch('adjustment_contract_parameters_missing')
            continue
        p = contract['parameters']
        if (contract.get('adjustment_mode') != 'qfq'
                or contract.get('basis_reference') != 'front_adjusted_as_of_' + end_date
                or contract.get('basis_reference_status') != 'known'
                or p.get('volume_unit') != 'shares' or p.get('amount_unit') != 'CNY'
                or not p.get('verification')
                or b['provider_contract_version'] != p.get('verification')):
            exclude_batch('qfq_anchor_or_units_contract_invalid')
            continue
        units = dict(verified=True,source_id=source,contract_version=p['verification'],volume=p['volume_unit'],amount=p['amount_unit'])
        bars = {r['date']:dict(r) for r in con.execute('select substr(ts,1,10) date,open,high,low,close,volume,amount from ohlcv_observation_bar where batch_id=?',(b['batch_id'],))}
        if len(bars)!=b['row_count']:
            exclude_batch('observation_bar_count_mismatch')
            continue
        for i,(m,trend,bench) in contexts.items():
            seq = [bars.get(k) for k in dates[i-60:i+1]]
            h,err = _normalize_panel_history(seq)
            if err:
                excluded_rows[err]=excluded_rows.get(err,0)+1
                continue
            t = compute_daily_structure_factors(h)['values']
            v = rf._volume_profile(h,20)
            base = compute_daily_factors(h)['values']
            rel = rf._beta_relative_strength(h,m)
            micro,_ = rf._microstructure(h,units)
            shape,_ = rf._shape(h)
            row = dict(date=dates[i],code=code,batch=b['batch_id'],trend=trend,
                       tpo=t.get('tpo20_dist_to_poc_pct'),vp=v['volume_profile_20d_poc_distance_pct'],
                       net=np.nan,resid=np.nan,**base,**rel,**micro,**shape)
            # Never filter the signal universe on tomorrow's execution.
            future = [bars.get(k) for k in dates[i+1:i+6]]
            future_valid=len(future)==5 and all(future) and all(
                all(r.get(field) is not None and np.isfinite(r[field]) and r[field]>0
                    for field in ('volume','open','close')) for r in future)
            if future_valid:
                if future[0]['open']/h[-1]['close']<1.095 and future[-1]['close']/future[-2]['close']>.905:
                    row['net'] = future[-1]['close']/future[0]['open']-1-.002
                    beta=rel.get('beta_60_market')
                    if bench is not None and beta is not None and np.isfinite(beta):
                        row['resid'] = row['net']-beta*bench
            output_rows+=1
            yield row
    summary={
        'requested_start_date':signal_start,
        'requested_end_date':end_date,
        'market_context_dates':len(contexts),
        'feature_rows_emitted':output_rows,
        'excluded_batches':excluded_batches,
        'excluded_stock_dates':excluded_rows,
    }
    print('panel_input_audit',json.dumps(summary,ensure_ascii=False,sort_keys=True),flush=True)
    if isinstance(diagnostics, dict):
        diagnostics.clear()
        diagnostics.update(summary)

def evaluate(frame):
    specs = {
        'P0':['return_3d','return_5d','return_20d','ma20_deviation','-atr14_ratio','-log_volatility20'],
        'TPO':['-tpo'], 'F3':['-vp'],
        'F1':['excess_return_20d_market_beta'],
        'F2':['return_log_volume_change_corr_20d','-amihud_20d_cny_inverse','signed_volume_imbalance_5d','signed_volume_imbalance_20d'],
        'F5':['-return_skewness_20d','lower_minus_upper_shadow_20d']}
    clean=frame.replace([np.inf,-np.inf],np.nan).copy()

    def oriented_ranks(g, factors):
        cols=[k.lstrip('-') for k in factors]
        ranks=g.groupby('date')[cols].rank(pct=True)
        for factor in factors:
            if factor.startswith('-'):
                ranks[factor[1:]]=1-ranks[factor[1:]]
        return ranks

    def mean_score(ranks, factors):
        return ranks[[k.lstrip('-') for k in factors]].mean(axis=1)

    # Each family is evaluated on its own required inputs. Within a family,
    # baseline and candidate share exactly the same stock/date cohort.
    # Missing labels never remove a stock from signal formation.
    comparisons=[('P0',None),('TPO','TPO'),('F3','F3'),('F1','F1'),
                 ('F2','F2'),('F5','F5'),('F4','F4')]
    rows=[]
    for family,added in comparisons:
        required=list(specs['P0'])
        if added and added not in ('F4',):
            required.extend(specs[added])
        if added=='F4':
            required.append('trend')
        cols=[k.lstrip('-') for k in required]
        g=clean.dropna(subset=cols).copy()
        g=g[g.groupby('date').code.transform('size')>=30].copy()
        if g.empty:
            continue
        base_ranks=oriented_ranks(g,specs['P0'])
        base=mean_score(base_ranks,specs['P0'])
        if added is None:
            candidate=base
        elif added=='F4':
            momentum=mean_score(base_ranks,specs['P0'][:4])
            candidate=(6*base+momentum.where(g.trend,1-momentum))/7
        else:
            family_ranks=oriented_ranks(g,specs[added])
            candidate=(6*base+mean_score(family_ranks,specs[added]))/7

        g=g.assign(base_score=base,candidate_score=candidate)
        for date,x in g.groupby('date',sort=True):
            k=int(np.ceil(len(x)*.1))
            selected={}
            for label,score_col in (('baseline','base_score'),('candidate','candidate_score')):
                ranked=x.nlargest(k,score_col,keep='all')
                valid_net=ranked.dropna(subset=['net'])
                valid_resid=ranked.dropna(subset=['resid'])
                valid=x.dropna(subset=['resid'])
                ic=valid[score_col].rank().corr(valid.resid.rank()) if len(valid)>=2 else np.nan
                selected[label]=ranked
                rows.append(dict(date=date,family=family,variant=label,ic=ic,
                    top_net=valid_net.net.mean() if len(valid_net) else np.nan,
                    top_resid=valid_resid.resid.mean() if len(valid_resid) else np.nan,
                    slots=len(ranked),missing_net_labels=len(ranked)-len(valid_net),
                    missing_resid_labels=len(ranked)-len(valid_resid),
                    pool_resid=valid.resid.mean() if len(valid) else np.nan,
                    eligible_codes=len(x),feature_rows=len(g),required_fields=','.join(cols)))
            if family!='P0':
                deltas={}
                for metric,value_col in (('top_net','net'),('top_resid','resid')):
                    baseline_rows=selected['baseline']
                    candidate_rows=selected['candidate']
                    baseline=baseline_rows.dropna(subset=[value_col])[value_col]
                    candidate_values=candidate_rows.dropna(subset=[value_col])[value_col]
                    complete=(len(baseline)==len(baseline_rows)
                              and len(candidate_values)==len(candidate_rows))
                    candidate_mean=candidate_values.mean() if complete and len(candidate_values) else np.nan
                    baseline_mean=baseline.mean() if complete and len(baseline) else np.nan
                    deltas[metric]=(candidate_mean-baseline_mean
                                    if np.isfinite(candidate_mean) and np.isfinite(baseline_mean) else np.nan)
                rows.append(dict(date=date,family=family,variant='delta',**deltas,
                                 paired_net_complete=np.isfinite(deltas['top_net']),
                                 paired_resid_complete=np.isfinite(deltas['top_resid']),
                                 eligible_codes=len(x)))
    stats=pd.DataFrame(rows)
    print('input_rows',len(frame),'family_rows',len(stats),
          'families',stats.family.nunique() if not stats.empty else 0,
          'date_range',(stats.date.min(),stats.date.max()) if not stats.empty else None)
    if not stats.empty:
        print(stats[stats.variant.isin(['baseline','candidate'])].groupby(['family','variant']).agg(
            {'ic':'mean','top_net':'mean','top_resid':'mean','pool_resid':'mean',
             'slots':'sum','missing_net_labels':'sum','missing_resid_labels':'sum','eligible_codes':'mean'}))
    return stats

def _block_interval(values, seed=1212):
    values=np.asarray(values,dtype=float)
    if np.isfinite(values).sum()<10:
        return None
    n=len(values)
    rng=np.random.default_rng(seed)
    block=10
    indexes=(rng.integers(n,size=(5000,int(np.ceil(n/block)),1))+np.arange(block)).reshape(5000,-1)[:,:n]%n
    with np.errstate(invalid='ignore'):
        means=np.nanmean(values[indexes],axis=1)
    means=means[np.isfinite(means)]
    return np.quantile(means,[.005,.995]) if len(means)>=100 else None


def report(frame, output=None, start_date=None, end_date=END, source='baostock', job_id=JOB,
           panel_diagnostics=None):
    stats=evaluate(frame)
    date_label=f'{start_date or "history"} 至 {end_date}'
    replay_dates=sorted(str(value) for value in frame.date.dropna().unique())
    out=Path(output) if output else ROOT/'docs/research'/f'P0_51_family_{str(end_date).replace("-","")}.md'
    summary=stats[stats.variant.isin(['baseline','candidate'])]
    lines=['# P0 研判重构 · 51 股单家族消融（按家族独立取样）','',
           f'研究回放，全部暂缓准入。请求标签区间 {date_label}；实际覆盖 {frame.date.min() if len(frame) else "无"} 至 {frame.date.max() if len(frame) else "无"}；任务 {job_id}；来源 {source}。初选 {len(frame)} 行。各家族按自身必需因子取样，候选与 P0 基线在同一股票日截面配对；缺失候选因子只减少该家族覆盖，不会删除 P0 或其他家族的样本。','',
           '|方案|均值IC|有标签前组净收益%|有标签前组净残差%|P0完整标签配对增量bp|增量99%区间bp|缺残差标签/入选|有效残差配对日|平均截面数|信号日数|','|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name in ['P0','TPO','F3','F1','F2','F5','F4']:
        group=summary[summary.family==name]
        if group.empty:
            lines.append(f'|{name}|无可用截面|—|—|—|—|—|—|0|')
            continue
        candidate=group[group.variant=='candidate']
        delta=stats[(stats.family==name)&(stats.variant=='delta')]
        net=candidate.top_net.dropna()
        resid=candidate.top_resid.dropna()
        residual_delta=(delta.drop_duplicates('date').set_index('date').top_resid.reindex(replay_dates)*10000
                        if not delta.empty else pd.Series(dtype=float))
        interval=_block_interval(residual_delta.to_numpy()) if not delta.empty else None
        if name == 'P0':
            # P0 is the reference strategy; a P0-vs-P0 delta is not defined.
            interval_text='—（基准）'
        else:
            interval_text=f'{interval[0]:.1f} 至 {interval[1]:.1f}' if interval is not None else '样本不足'
        missing=int(candidate.missing_resid_labels.sum())
        slots=int(candidate.slots.sum())
        paired_days=int(delta.top_resid.count())
        paired_delta=(10000*delta.top_resid.mean()
                      if not delta.empty and np.isfinite(delta.top_resid).any() else None)
        delta_text=f'{paired_delta:.1f}' if paired_delta is not None else '—'
        paired_days_text=str(paired_days)
        if name == 'P0':
            delta_text='—（基准）'
            paired_days_text='—'
        lines.append(f"|{name}|{candidate.ic.mean():.4f}|{100*net.mean():.3f}|{100*resid.mean():.3f}|{delta_text}|{interval_text}|{missing}/{slots}|{paired_days_text}|{candidate.eligible_codes.mean():.1f}|{candidate.date.nunique()}|")
    lines.extend(['','增量仅使用同一信号日上候选与基线各自入选股票都具备完整结果标签的日期；有缺标签的整日不进入配对增量，且缺失计数仍单列，不填造结果。区间基于该家族有效完整配对日期，以10日循环区块自助抽样5000次。因子家族间覆盖不同，跨家族均值不应被误读为严格同样本因果差异。','',
        '## 数据覆盖与配对明细','','|家族|交易日|可用股票数|候选与P0残差增量bp|候选与P0净收益增量bp|','|---|---|---:|---:|---:|'])
    for name in ['TPO','F3','F1','F2','F5','F4']:
        d=stats[(stats.family==name)&(stats.variant=='delta')]
        for row in d.itertuples():
            # eligible_codes is present on delta rows; outcome deltas remain NaN if either side lacks labels.
            residual_text=f'{10000*row.top_resid:.1f}' if np.isfinite(row.top_resid) else '缺标签'
            net_text=f'{10000*row.top_net:.1f}' if np.isfinite(row.top_net) else '缺标签'
            lines.append(f'|{name}|{row.date}|{getattr(row,"eligible_codes",0)}|{residual_text}|{net_text}|')
    lines.extend(['','## 规则与边界','',
        f'股票池来自 webui_jobs {job_id}。数据来源 {source}，使用同批次、同锚点前复权日线；历史锚点晚于部分信号日，名单事后确定，历史ST与来源接收时间未逐日核实，结果仅用于探索，不能作为独立样本外证据。信号排序只看历史输入；五日结果缺失不删除信号，不补位。至少30只才能形成截面。','',
        '原六因子按当日截面百分位等权，收益与均线偏离正向，波动与ATR反向。每次仅增加一个家族，占1/7。该权重和符号是研究假设。TPO 与 F3 分别使用20日收盘相对时间或成交量密集价的负偏离。F3 为日线均摊近似，CYQ 未纳入。F1 用20日市场调整相对强弱。F2 用收益与对数成交量变化相关、负 Amihud、5日和20日方向量差等权。F5 用负偏度与下减上影线等权。F4 在指数ADX≥25且20日波动率近252窗分位低于90%时用动量，否则用反转。','',
        '五日标签为次日开盘至第5日收盘减20bp，再扣同期指数收益乘历史60日Beta。当前标签实现会排除首日开盘相对信号日收盘跳空≥9.5%、以及第5日收盘相对前一日跌幅≥9.5%的个股标签；这是基于事后价格的近似可交易筛选，会影响标签样本，不能解释为信号时已知的条件或真实盘口成交模拟。信号日仍保留，标签记缺失。末尾不足5个后续市场交易日的信号尚未成熟，不进入完整标签比较。前复权序列统一锚定在请求期末（本次为 '+end_date+'），因此早于锚点的历史价格不构成当时可见的PIT价格输入；本结果是事后研究回放，不是前瞻验证。区间只作敏感性诊断，未校正多重检验。','',
        '## 准入条件','',
        '该名单事后确定，历史ST与供应商接收时点未逐日核实。行业成分和市场宽度不足，F1、F4仅测简化版。未通过严格样本外验收。后续冻结时点股票池、原始快照与成本规则，独立留出并隔离5日标签，核实可成交性、换手与下行风险。五家族校正后增量下界仍须为正，缺项不得晋级。','',
        '输入筛除统计（缺失值保持缺失，不补零）：`'+json.dumps(panel_diagnostics or {},ensure_ascii=False,sort_keys=True)+'`','',
        f'复现命令：python -m scripts.portfolio51_family_ablation --job-id {job_id} --source {source} --end-date {end_date}'+(f' --start-date {start_date}' if start_date else '')+f' --output {out.as_posix()}'])
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text('\n'.join(lines)+'\n',encoding='utf8')
    return out
if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job-id',default=JOB)
    parser.add_argument('--source',default='baostock')
    parser.add_argument('--start-date')
    parser.add_argument('--end-date',default=END)
    parser.add_argument('--output')
    args=parser.parse_args()
    panel_diagnostics={}
    frame=pd.DataFrame(panel(args.job_id,args.end_date,args.source,args.start_date,panel_diagnostics))
    report(frame,args.output,args.start_date,args.end_date,args.source,args.job_id,panel_diagnostics)

