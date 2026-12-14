"""Research only. Historical anchors, no write to production or candidate registration."""
from contextlib import closing
import math

import numpy as np
import pandas as pd

from scripts.portfolio51_family_ablation import ROOT, db, panel, END

ALL_FACTORS = """return_3d return_5d return_20d ma20_deviation -atr14_ratio -log_volatility20
excess_return_20d_market_beta return_log_volume_change_corr_20d -amihud_20d_cny_inverse
signed_volume_imbalance_5d signed_volume_imbalance_20d -tpo -vp -return_skewness_20d
lower_minus_upper_shadow_20d""".split()
OUT = ROOT/'docs/research'
SEED = 1212
# Daily OHLC range-uniform profile is an approximation, not a validated
# strategy gate. Keep historical results archived, but do not generate new
# TPO/F3 hard-filter candidates until a volume-at-price source is validated.
ENABLE_RANGE_PROFILE_STRATEGY_EXPERIMENTS = False
FACTORS = [f for f in ALL_FACTORS if ENABLE_RANGE_PROFILE_STRATEGY_EXPERIMENTS or f not in ('-tpo','-vp')]
COLS = [s.lstrip('-') for s in FACTORS]


def enrich(frame):
    with closing(db('lumo_data.sqlite')) as c:
        days = [r[0] for r in c.execute("select cal_date from trade_calendar where is_open=1 and cal_date between '20250101' and '20261210' order by cal_date")]
        days = pd.to_datetime(days).strftime('%Y-%m-%d')
        market = pd.read_sql("select trade_date,open,close from market_daily where ts_code='000300.SH'",c)
        market.index = pd.to_datetime(market.trade_date.astype(str)).dt.strftime('%Y-%m-%d')
        market = market.reindex(days)
        bars = {}
        blocks = []
        for code,x in frame.groupby('code'):
            assert x.batch.nunique()==1
            b = pd.read_sql("select substr(ts,1,10) d, open, high, low, close, volume, amount from ohlcv_observation_bar where batch_id=?",
                            c,params=[x.batch.iloc[0]],index_col='d').reindex(days)
            valid = (np.isfinite(b).all(axis=1) & (b.low>0) & (b.amount>0) & (b.volume>0)
                     & (b.high>=b[['open','close']].max(axis=1)) & (b.low<=b[['open','close']].min(axis=1)))
            b.loc[~valid] = np.nan
            fade = ((b.open/b.close.shift()-1>=.008) & (b.close/b.open-1<=-.005)
                    & ((b.close-b.low)/(b.high-b.low)<=.45))
            b['liquid'] = b.amount.rolling(20).mean()>=5e7
            b['safe'] = fade.rolling(3).sum()<2
            b['blocked'] = b.open.shift(-1)/b.close>=1.095
            b['exit_delay'] = b.close.shift(-5)/b.close.shift(-4)<=.905
            b['trade'] = b.close.shift(-5)/b.open.shift(-1)-1
            b['index_ret'] = market.close.shift(-5)/market.open.shift(-1)-1
            b['i'] = np.arange(len(b))
            bars[code] = b[['open','close']].to_numpy()
            blocks.append(x.join(b[['i','liquid','safe','blocked','exit_delay','trade','index_ret']],on='date'))
    g = pd.concat(blocks).replace([np.inf,-np.inf],np.nan)
    g['net5'] = g.trade-.002
    g['y'] = g.net5-g.index_ret*g.beta_60_market
    assert np.allclose(g.loc[g.resid.notna(),'y'],g.resid.dropna())
    return g, bars, days


def ranks(g,cols):
    r = g.groupby('date')[cols].rank(pct=True)
    for k in cols:
        if '-'+k in FACTORS:
            r[k] = 1-r[k]
    return r


def scores(g):
    r = ranks(g,COLS)
    m = r.iloc[:,:4].mean(axis=1)
    risk = r.iloc[:,4:6].mean(axis=1)
    f1 = r.iloc[:,6]
    f2 = r.iloc[:,7:11].mean(axis=1)
    # Preserve the legacy arithmetic order at the tie boundary.
    base = sum(r[k] for k in COLS[:6])/6
    mix = (f1+f2)/2
    models = dict(M0=base,M1=(6*base+f2)/7,M2=(6*base+f1)/7,M3=(r.return_20d+risk)/2,
                  M4=f1,M5=f2,M6=mix,
                  rounded0=base.round(12),rounded1=((6*base+f2)/7).round(12))
    if ENABLE_RANGE_PROFILE_STRATEGY_EXPERIMENTS:
        models.update(TPO=(6*base+r.tpo)/7,F3=(6*base+r.vp)/7)
    liquid = g.liquid & g.safe
    keep = liquid & (r.atr14_ratio>=.1-1e-10) & (r.log_volatility20>=.1-1e-10)
    filter_variants = [('L',g.liquid),('H',liquid),('M7',keep)]
    if ENABLE_RANGE_PROFILE_STRATEGY_EXPERIMENTS:
        filter_variants.extend([
            ('M8',keep & ((g.tpo<=0)|(r.tpo>=.1-1e-10))),
            ('M9',keep & ((g.vp<=0)|(r.vp>=.1-1e-10))),
        ])
    for key, mask in filter_variants:
        sub = ranks(g.loc[mask],COLS[6:11])
        candidate = (sub.iloc[:,0]+sub.iloc[:,1:].mean(axis=1))/2
        enough = mask.groupby(g.date).sum()
        candidate = candidate.where(g.date.map(enough)>=30)
        models[key] = candidate
    models.update(A=(6*base+m.where(g.trend,1-m))/7,
                  B=base.where(g.trend,(4*(1-m)+2*risk)/6),
                  C=base.where(g.trend),D=base)
    for j,k in enumerate(COLS[:6]):
        models['drop'+str(j+1)] = r[COLS[:6]].drop(columns=k).mean(axis=1)
    for j,k in enumerate(COLS[7:11]):
        models['F2drop'+str(j+1)] = r[COLS[7:11]].drop(columns=k).mean(axis=1)
        models['M1drop'+str(j+1)] = (6*base+models['F2drop'+str(j+1)])/7
    return models

def tails(g, score, fixed=False):
    x = g.assign(s=score).dropna(subset=['s']).copy()
    n = (g if fixed else x).groupby('date').size()
    k = np.ceil(x.date.map(n)/10)
    grp = x.groupby('date').s
    top = x[grp.rank(method='min',ascending=False)<=k]
    low = x[grp.rank(method='min')<=k]
    v = x.dropna(subset=['y'])
    r = v.groupby('date')[['s','y']].rank()
    u = r-r.groupby(v.date).transform('mean')
    ic = (u.s*u.y).groupby(v.date).sum()/np.sqrt((u.s**2).groupby(v.date).sum()*(u.y**2).groupby(v.date).sum())
    return x, top, low, ic


def interval(series):
    # Retain gaps on the original calendar during circular block resampling.
    a = series.to_numpy()*10000
    n = len(a)
    ix = (np.random.default_rng(SEED).integers(n,size=(5000,math.ceil(n/10),1))+np.arange(10)).reshape(5000,-1)[:,:n]%n
    lo,hi = np.nanquantile(np.nanmean(a[ix],axis=1),[.005,.995])
    return f'{lo:.1f} ~ {hi:.1f}'


def tail_mean(x, field='y'):
    group = x.groupby('date')[field]
    return group.mean().where(group.count()==group.size())


def simulate(top,bars,start,stop,half=False,cost=.002):
    # Five self-financing sleeves. Reuse only released cash; never replace blocked slots.
    cash = [.2]*5
    held = [[] for _ in cash]
    nav = [1.]
    delayed = stale = blocked = fills = 0
    turnover = exposure = 0.
    cohorts = {int(i)+1:x for i,x in top.groupby('i')}
    for t in range(start+1,stop+1):
        j = (t-start-1)%5
        if t in cohorts:
            x = cohorts[t]
            w = .5 if half and not x.trend.iloc[0] else 1.
            budget = cash[j]*w/len(x)
            for row in x.itertuples():
                op = bars[row.code][t,0]
                if not np.isfinite(op) or row.blocked:
                    blocked += 1
                    continue
                fills += 1
                cash[j] -= budget
                turnover += budget/nav[-1]
                held[j].append((row.code,budget/op,t+4,op,budget))
        value = 0.
        for k,positions in enumerate(held):
            remaining = []
            for code,qty,due,last,budget in positions:
                cl = bars[code][t,1]
                prev = bars[code][t-1,1]
                if not np.isfinite(cl):
                    stale += 1
                else:
                    last = cl
                if t>=due and np.isfinite(cl) and np.isfinite(prev) and cl/prev>.905:
                    cash[k] += qty*cl-budget*cost
                    turnover += qty*cl/nav[-1]
                else:
                    delayed += int(t>=due)
                    value += qty*last
                    remaining.append((code,qty,due,last,budget))
            held[k] = remaining
        nav.append(sum(cash)+value)
        exposure += value/nav[-1]
    dd = np.min(np.array(nav)/np.maximum.accumulate(nav)-1)
    return (nav[-1]-1,dd,exposure/(stop-start),turnover/2,fills,blocked,delayed,stale,sum(map(len,held)))


def single(g, all_rows):
    out = ['# 51 股单因子体检','',
           '符号为事前方向。原 IC 未调方向，后续列按事前方向。前后组均为多头，差值不代表可做空收益。单位 bp。独立口径只要求本因子有效，共同口径要求所有当前启用的研究因子齐全；已停用的 TPO/F3 不构成样本准入条件。','']
    for name,frame in [('独立',all_rows),('共同',g)]:
        out += ['## '+name,'','|序|因子|股票日|有标签|原 IC|方向 IC|日 ICIR|正 IC 日%|前组|后组|差|差99%区间|前组最差日|前/后缺标签|',
                '|---|'+'---:|'*13]
        for i,k in enumerate(COLS):
            subset = frame.dropna(subset=[k])
            subset = subset[subset.groupby('date').code.transform('size')>=30]
            x,t,b,ic = tails(subset, -subset[k] if '-'+k in FACTORS else subset[k])
            a,z = tail_mean(t),tail_mean(b)
            delta = a-z
            raw = -ic if '-'+k in FACTORS else ic
            out.append(f'|{i+1}|{k}|{len(x)}|{x.y.count()}|{raw.mean():.4f}|{ic.mean():.4f}|{ic.mean()/ic.std():.3f}|{100*(ic.dropna()>0).mean():.1f}|{a.mean()*1e4:.1f}|{z.mean()*1e4:.1f}|{delta.mean()*1e4:.1f}|{interval(delta)}|{a.min()*1e4:.1f}|{t.y.isna().sum()}/{b.y.isna().sum()}|')
    corr = g.groupby('date')[COLS].corr(method='spearman').groupby(level=1).mean().loc[COLS,COLS]
    out += ['','## 原始值逐日 Spearman 等日均值（编号同上）','','|编号|'+'|'.join(map(str,range(1,len(COLS)+1)))+'|','|---|'+'---:|'*len(COLS)]
    for i,row in enumerate(corr.values):
        out.append(f'|{i+1}|'+ '|'.join(f'{a:.3f}' for a in row)+'|')
    return out

def compare(g,bars):
    start, stop = int(g.i.min()), int(g.i.max())+5
    assert stop-start==g.date.nunique()+4
    trend = g.groupby('date').trend.first()
    details, paths = {}, {}
    variants = scores(g)
    execution_keys = ['M0','M1','M2','M6','M7','A','B','C','D']
    if ENABLE_RANGE_PROFILE_STRATEGY_EXPERIMENTS:
        execution_keys.extend(['M8','M9'])
    for key in execution_keys:
        variants[key+'fixed'] = variants[key]
    for key,score in variants.items():
        x,t,_,ic = tails(g,score,key.endswith('fixed'))
        active = trend if key=='C' else pd.Series(True,index=trend.index)
        assert set(t.date)==set(active[active].index)
        w = pd.Series(np.where(trend,1.,.5),index=trend.index) if key=='D' else 1.
        y = tail_mean(t).reindex(trend.index).where(active,0.)*w
        net = tail_mean(t,'net5').reindex(trend.index).where(active,0.)*w
        details[key] = y
        paths[key] = (x,t,ic,y,net,simulate(t,bars,start,stop,key=='D'))
    header = ['|方案|池均|信号日|IC|净收益bp|净残差bp|基准|配对日|增量bp|99%区间|趋势bp|其他bp|缺标签/槽位|',
              '|---|'+'---:|'*12]
    nav = ['','## 分仓执行压力测试','','|方案|累计%|最大回撤%|收盘仓位%|单边换手倍|买成|拒买含缺价|延卖股日|缺价持仓股日|期末持仓笔|',
           '|---|'+'---:|'*9]
    costs = ['','## 往返成本敏感性（分仓累计收益%）','','|方案|10bp|20bp|30bp|40bp|','|---|---:|---:|---:|---:|']
    monthly = ['','## 分月前组净残差 bp（按信号月）','','|方案|'+'|'.join(str(i) for i in range(1,13))+'|','|---|'+'---:|'*12]
    for key,(x,t,ic,y,net,stats) in paths.items():
        ref = {'M7':'M6','M8':'M7','M9':'M7','H':'L','L':'M6','B':'A','C':'A','D':'A','rounded1':'rounded0',
               'M7fixed':'M6','M8fixed':'M7fixed','M9fixed':'M7fixed'}.get(key,'M5' if key.startswith('F2drop') else 'M1' if key.startswith('M1drop') else 'M0')
        d = y-details[ref]
        paired = d.notna()
        pair_y, pair_net = y[paired],net[paired]
        pair_trend = trend.reindex(pair_y.index)
        header.append(f'|{key}|{len(x)/x.date.nunique():.1f}|{x.date.nunique()}|{ic.mean():.4f}|{pair_net.mean()*1e4:.1f}|{pair_y.mean()*1e4:.1f}|{ref}|{d.count()}|{d.mean()*1e4:.1f}|{interval(d)}|{pair_y[pair_trend].mean()*1e4:.1f}|{pair_y[~pair_trend].mean()*1e4:.1f}|{t.y.isna().sum()}/{len(t)}|')
        ret,dd,exp,to,*counts = stats
        if key in ('M0','M1','M2','M6','M7','M8','M9','A','B','C','D'):
            returns = [simulate(t,bars,start,stop,key=='D',bp/10000)[0] for bp in (10,20,30,40)]
            costs.append(f'|{key}|'+ '|'.join(f'{v*100:.2f}' for v in returns)+'|')
        nav.append(f'|{key}|{ret*100:.2f}|{dd*100:.2f}|{exp*100:.1f}|{to:.1f}|'+ '|'.join(map(str,counts))+'|')
        monthly.append(f'|{key}|'+ '|'.join(f'{v*1e4:.1f}' for v in y.groupby(y.index.str[5:7]).mean())+'|')
    def select(keys):
        return [s for s in header+nav+costs+monthly if not s.startswith('|') or s.startswith(('|方案','|---')) or s.split('|')[1] in keys]
    # Reproduce the previous report's outcome screen to explain the baseline drift.
    legacy = []
    for key in ('M0','M1'):
        x,t,_,_,_,_ = paths[key]
        allowed = t.y.notna() & ~t.blocked.fillna(True) & ~t.exit_delay.fillna(True)
        ly = t.y.where(allowed)
        ln = t.net5.where(allowed)
        legacy_y = t.assign(legacy=ly).groupby('date').legacy.mean()
        legacy_net = t.assign(legacy=ln).groupby('date').legacy.mean()
        ref_t = paths['M0'][1] if key=='M1' else t
        ref_allowed = ref_t.y.notna() & ~ref_t.blocked.fillna(True) & ~ref_t.exit_delay.fillna(True)
        ref_y = ref_t.assign(legacy=ref_t.y.where(ref_allowed)).groupby('date').legacy.mean()
        pair = legacy_y.notna() & ref_y.notna()
        delta = legacy_y-ref_y
        legacy.append(f'|{key}|{pair.sum()}|{legacy_net[pair].mean()*1e4:.1f}|{legacy_y[pair].mean()*1e4:.1f}|{delta[pair].mean()*1e4:.1f}|{interval(delta)}|')
    return select(set(paths)-set('ABCD')),select(['M0','A','B','C','D']),legacy


def run(frame):
    all_rows,bars,days = enrich(frame)
    g = all_rows.dropna(subset=COLS)
    g = g[g.groupby('date').code.transform('size')>=30]
    assert days[-1]==END
    common = f"""
## 研究边界与复现

运行 python -m scripts.research_portfolio_audit。复用 portfolio51_family_ablation.panel 和原任务 9860b4087b54。BaoStock 单股同批前复权锚定 {END}，股、元。{g.date.min()} 至 {g.date.max()}，{g.date.nunique()} 个信号日，{len(all_rows)} 行中共同有效 {len(g)}，其中缺五日标签 {g.y.isna().sum()} 行。名单事后选择、复权后锚、历史 ST 与接收时间未证，结果只用于探索，不能作独立样本外证据。

至少30股共同截面，收盘排序取前/后10%向上取整，同分全留。五日标签为次日开盘至第5日收盘减20bp，再扣60日历史 Beta 乘沪深300同期收益。IC 按有标签股票逐日计算，再等日平均。五日表按标价衡量信号，保留涨跌幅触线样本，组内有任一端点缺价则整组该日收益未知，比较取双方可用交集。与旧表剔除触线交易的口径有差异。99%区间使用同日期配对、10日循环区块5000次，未校正多重检验。

分仓表为另一套执行敏感性分析。五份初始等本金轮转，仅用当份可用现金。次开涨幅≥9.5%或无价不买、不补位，第5日收跌≥9.5%或无连续报价则持有到可退出。缺价按上次可见价暂估并计数，期末未平按市值，卖出扣本金20bp。单边换手为双向成交额除以前日净值后累计折半。阈值是前复权代理，无法证明真实封板、停牌、滑点与可成交性。分仓净值不扣指数。"""
    one = single(g,all_rows)
    two,four,legacy = compare(g,bars)
    reports = {'single':one,'stages':['# 两阶段与等权对照','',
        'M0 原六项。M1/M2 分别把 F2/F1 配到1/7。M3 为20日收益与低风险块各半。M4/M5 为 F1/F2 单独。M6 为两者各半。L 加20日均成交额≥5000万元，H 再排除三日内至少两次高开低走（高开≥0.8%、开收≤−0.5%、收盘位置≤45%）。M7 再剔除 ATR 或波动率原始分位>90%。TPO 与日线均匀价位分摊的 F3 硬过滤已停用：日线 OHLC 无法恢复真实成交量分布，历史 M8/M9 仅归档，不再作为新实验候选。风险分位以原池为准，精选在过滤后池内重排。过滤后少于30股不产生信号。fixed 用过滤前人数算槽位。drop1–6 从 M0 删除对应编号，F2drop1–4 从 M5 删除体检编号8–11，M1drop1–4 在 M1 内删除对应 F2 子项。','',
        '### 旧标签筛选复现对照','','旧报告在算信号收益前丢弃次日开盘涨幅≥9.5%或第五日收盘跌幅≤9.5%的整只标签。本轮信号表保留实际五日价格标签，执行表再模拟买不到与延迟卖出。以下按旧规则仅用于解释两张表不可直接比较。','','|模型|共同有效日|净收益bp|净残差bp|M0配对增量bp|增量99%区间|','|---|---:|---:|---:|---:|---:|',*legacy,'','',*two],
        'regime':['# F4 整块门控对照','',
        f'趋势 {g.groupby("date").trend.first().sum()} 日，沪深300 ADX14≥25 且20日波动率近252窗分位<90%，其余状态不等于下跌。M0 原六项，A 为旧1/7门控，B 在非趋势期反转全部四项动量，低风险两项不变。C 非趋势期不新开，D 非趋势期新仓减半。C 的 IC 仅统计开仓日，收益含空仓零回报。D 的 IC 与 M0 相同。','',*four]}
    reports['stages'].insert(3,'日线 TPO/F3 硬过滤（历史 M8/M9）已停用，不再调参或参与策略过滤；旧结果保留为历史记录。rounded0/1 将 M0/M1 排序分四舍五入到12位检验边界同分。M1drop1–4 在 M1 内仅去掉 F2 的对应一项。')
    for name,lines in reports.items():
        (OUT/f'P0_51_{name}_20261212.md').write_text('\n'.join(lines)+common+'\n',encoding='utf8')


if __name__=='__main__':
    run(pd.DataFrame(panel()))
