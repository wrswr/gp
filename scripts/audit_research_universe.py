"""Read-only capacity audit. Never treats a present-day roster as historical membership."""
import json
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd

from scripts.portfolio51_family_ablation import ROOT, db


def audit(c, anchor):
    dates = [r[0] for r in c.execute(
        "select cal_date from trade_calendar where is_open=1 and cal_date between '20250101' and ? order by cal_date",
        (anchor.replace('-', ''),))]
    days = pd.to_datetime(dates).strftime('%Y-%m-%d')
    eligible = np.zeros(len(days), dtype=int)
    seen = set()
    complete = 0
    for code, batch, meta in c.execute("""
        select code,batch_id,adjustment_contract_json from ohlcv_observation_batch
        where source='baostock' and frequency='1d' and fetch_status='success'
        and adjustment_contract_status='known' and row_count>400
        and provider_contract_version='baostock-qfq-reconciled-v1'
        and observed_end like ? and (code like '60%' or code like '00%')
        order by code, received_at desc, batch_id""", (anchor+'%',)):
        m = json.loads(meta)
        p = m['parameters']
        if code in seen or not (m['adjustment_mode']=='qfq' and m['basis_reference_status']=='known'
                and m['basis_reference']=='front_adjusted_as_of_'+anchor and p['volume_unit']=='shares'
                and p['amount_unit']=='CNY' and p['verification']=='baostock-qfq-reconciled-v1'):
            continue
        seen.add(code)
        bars = list(c.execute("select substr(ts,1,10),open,high,low,close,volume,amount from ohlcv_observation_bar where batch_id=?", (batch,)))
        data = pd.DataFrame(bars, columns=['d','o','h','l','c','v','a']).set_index('d').reindex(days)
        o,h,l,cl,v,a = data.to_numpy(dtype=float).T
        valid = (np.isfinite(data.to_numpy(dtype=float)).all(axis=1) & (l>0) & (v>0) & (a>0)
                 & (l<=np.minimum(o,cl)) & (h>=np.maximum(o,cl)))
        ready = np.convolve(valid.astype(int),np.ones(61),mode='full')[:len(days)]==61
        liquid = np.convolve(np.where(valid,a,0),np.ones(20)/20,mode='full')[:len(days)]>=5e7
        complete += int(ready[-1])
        eligible += ready & liquid
    n = eligible[(days>='2026-01-22') & (days<=days[-6])]
    return f'|{anchor}|{len(seen)}|{complete}|{eligible[-1]}|{len(n)}|{n.min()}|{sum(n>=300)}|{sum(n>=500)}|'


if __name__=='__main__':
    with closing(db('lumo_data.sqlite')) as c:
        rows = [audit(c,d) for d in ['2026-11-27','2026-12-03','2026-12-10','2026-12-11']]
    path = ROOT/'runtime/research/knowledge_graph/research.sqlite3'
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True, timeout=15.0)) as c:
        print(c.execute('pragma table_info(research_record)').fetchall())
    print(*rows,sep='\n')
