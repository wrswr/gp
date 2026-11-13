"""Reproducible real-source audit of scheduler.run_once; uses isolated control files."""
from __future__ import annotations
import argparse
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
CODES = [
    '600519.SH', '600036.SH', '601318.SH', '600900.SH', '002129.SZ',
    '600276.SH', '600887.SH', '601888.SH', '601166.SH', '600030.SH',
    '000001.SZ', '000333.SZ', '000651.SZ', '000858.SZ', '000568.SZ',
    '002415.SZ', '002594.SZ', '002230.SZ', '000725.SZ', '002475.SZ',
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True)
    parser.add_argument('--day', default='20261112')
    parser.add_argument('--batch', type=int, choices=range(1, 5), required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve() / f'batch-{args.batch}'
    root.mkdir(parents=True, exist_ok=False)
    for key, name in [('EOD_CONTROL_STATE_PATH', 'control.json'), ('EOD_ROSTER_PATH', 'roster.json'),
                      ('EOD_OUTPUT_ROOT', 'snapshots'), ('EOD_REQUEST_LEDGER_PATH', 'requests.jsonl')]:
        os.environ[key] = str(root / name)
    os.environ['EOD_COLLECTION_SOURCES'] = 'eastmoney,sina,pingan_terminal'
    os.environ['TUSHARE_ENABLED'] = '0'
    logging.basicConfig(level=logging.INFO)
    from data_store.eod_control_state import write_control, write_expected_roster
    from scripts.eod_collector_scheduler import run_once
    codes = CODES[(args.batch - 1) * 5:args.batch * 5]
    write_control(True)
    write_expected_roster([{'ts_code': code, 'status': 'unknown'} for code in codes])
    conn = sqlite3.connect(os.environ['KRONOS_SQLITE_PATH'], timeout=10)
    conn.row_factory = sqlite3.Row
    def local():
        return {code: [dict(row) for row in conn.execute(
            'SELECT * FROM market_daily WHERE ts_code=? AND trade_date=?', (code, args.day))]
            for code in codes}
    before = local()
    started = time.monotonic()
    result = run_once(args.day)
    elapsed = round(time.monotonic() - started, 3)
    after = local()
    conn.close()
    rows = json.loads(Path(result['raw_path']).read_text(encoding='utf-8')) if result.get('raw_path') else []
    raw_by_code = {row['ts_code']: row for row in rows}
    record = result.get('request_record') or {}
    summary = {
        'day': args.day, 'codes': codes, 'elapsed_seconds': elapsed,
        'status': result.get('status'), 'missing_codes': [c for c in codes if c not in raw_by_code],
        'selected_sources': {c: row.get('source_id') for c, row in raw_by_code.items()},
        'missing_fields': {c: [field for field in ('open','high','low','close','volume','amount','pct_chg','pre_close')
                               if row.get(field) is None] for c,row in raw_by_code.items()},
        'before': before, 'after': after, 'cache_write': result.get('cache_write'),
        'source_details': result.get('source_details'), 'result': result,
    }
    (root / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: summary[k] for k in ('codes','elapsed_seconds','status','missing_codes',
                                             'selected_sources','missing_fields','cache_write','source_details')},
                     ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
