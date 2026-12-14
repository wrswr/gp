"""TTM from explicitly year-to-date performance reports; no missing-period imputation."""
from datetime import datetime
import math

def calculate_ytd_ttm(records):
    out = {k: None for k in ('revenue_ttm','net_profit_ttm','revenue_yoy_calc','net_profit_yoy_calc')}
    periods = {}
    for row in records:
        try:
            d = datetime.fromisoformat(str(row['REPORTDATE'])[:10]).date()
            periods.setdefault(d.isoformat(), row)
        except (KeyError, ValueError, TypeError):
            continue
    if not periods:
        return dict(out, yoy_calc_note='缺少有效报告期')
    latest = max(periods)
    year, suffix = int(latest[:4]), latest[4:]
    def value(date, field):
        try:
            v = float(periods[date][field])
            return v if math.isfinite(v) else None
        except (KeyError, TypeError, ValueError):
            return None
    def ttm(y, field):
        current = value(f'{y}{suffix}', field)
        if suffix == '-12-31':
            return current
        annual = value(f'{y-1}-12-31', field)
        previous = value(f'{y-1}{suffix}', field)
        if any(v is None for v in (current, annual, previous)):
            return None
        return current + annual - previous
    for name, field in (('revenue','TOTAL_OPERATE_INCOME'),('net_profit','PARENT_NETPROFIT')):
        current, previous = ttm(year,field), ttm(year-1,field)
        if current is not None:
            out[name+'_ttm'] = round(current/1e8,2)
        if current is not None and previous not in (None,0):
            out[name+'_yoy_calc'] = round((current-previous)/abs(previous)*100,2)
    return dict(out, yoy_calc_note='累计口径：本期累计+上年全年-上年同期；缺期不估算')
