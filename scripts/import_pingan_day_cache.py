from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
if not (REPO / 'data_store').is_dir():
    REPO = Path('E:/lumo-trade')
DEFAULT_TERMINAL_ROOT = Path(r'E:\平安证券金融终端2.0')
DEFAULT_DB = REPO / 'runtime' / 'data' / 'lumo_data.sqlite'
DEFAULT_CONFIG = REPO / 'runtime' / 'config'
MAIN_PREFIXES = ('000','001','002','003','600','601','603','605')
ST_RE = re.compile(r'^(?:\*?ST|S\*ST|SST)', re.I)
CONTRACT = {
    'provider': 'pingan_terminal_hd1_local_cache',
    'adjustment_mode': 'raw',
    'basis_reference_status': 'known',
    'basis_reference': 'unadjusted',
    'parameters': {
        'format': 'hd1.0', 'parser_version': 'pingan-hd1-local-cache-v1',
        'price_unit': 'CNY', 'volume_unit': 'shares', 'amount_unit': 'CNY',
        'source_scope': 'local_development_only',
    },
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def decode_compact(raw: bytes) -> int:
    values = list(raw)
    exponent = values[3] // 16
    values[3] -= exponent * 16
    if exponent > 7:
        exponent = 8 - exponent
    return (10 ** exponent) * sum(value * (256 ** index) for index, value in enumerate(values))


def load_stock_names(terminal_root: Path) -> dict[str, str]:
    names: dict[str, str] = {}
    for filename in ('stockname_16_0.txt','stockname_32_0.txt'):
        path = terminal_root / 'stockname' / filename
        if not path.is_file():
            continue
        text = path.read_bytes().decode('gbk', errors='replace')
        for line in text.splitlines():
            match = re.match(r'^(\d{6})=([^|]*)\|', line)
            if match:
                names[match.group(1)] = match.group(2).strip()
    return names


def decode_day_file(path: Path) -> list[dict]:
    raw = path.read_bytes()
    if len(raw) < 128 or not raw.startswith(b'hd1.0'):
        raise ValueError('unexpected hd1.0 header or short file')
    bars: list[dict] = []
    # PingAn's observed local cache layout: rows are 56 bytes, spaced 168 bytes;
    # first row begins at offset 72 + 112. No network calls or UI automation.
    for offset in range(184, len(raw) - 55, 168):
        record = raw[offset:offset + 56]
        stamp = int.from_bytes(record[0:4], 'little')
        try:
            trade_date = datetime.strptime(str(stamp), '%Y%m%d').date().isoformat()
        except ValueError:
            continue
        open_, high, low, close = (decode_compact(record[i:i+4]) for i in (4,8,12,16))
        amount = decode_compact(record[20:24])
        volume = decode_compact(record[24:28])
        if not (open_ > 0 and high >= max(open_,close,low) and low <= min(open_,close,high)
                and volume >= 0 and amount >= 0):
            raise ValueError(f'invalid OHLCV at {trade_date}')
        if volume and not (low - 0.05 <= amount / volume <= high + 0.05):
            raise ValueError(f'amount/volume VWAP outside OHLC at {trade_date}')
        bars.append({'timestamps':trade_date,'open':open_,'high':high,'low':low,
                     'close':close,'volume':volume,'amount':amount})
    dates = [bar['timestamps'] for bar in bars]
    if dates != sorted(set(dates)):
        raise ValueError('duplicate or unsorted dates')
    return bars


def parse_terminal_cache(terminal_root: Path) -> tuple[dict[str,dict],dict]:
    names = load_stock_names(terminal_root)
    dirs = {'shase':terminal_root/'history'/'shase'/'day', 'sznse':terminal_root/'history'/'sznse'/'day'}
    excluded = Counter()
    parsed: dict[str,dict] = {}
    for market, directory in dirs.items():
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob('*.day')):
            code = path.stem
            if len(code) != 6 or not code.isdigit() or not code.startswith(MAIN_PREFIXES):
                excluded['out_of_scope_code'] += 1
                continue
            is_sh = code.startswith(('600','601','603','605'))
            if (market == 'shase') != is_sh:
                excluded['wrong_market_dir'] += 1
                continue
            name = names.get(code,'')
            if not name:
                excluded['missing_name'] += 1
                continue
            if ST_RE.match(re.sub(r'\s+','',name)):
                excluded['st_name'] += 1
                continue
            try:
                before = path.stat()
                bars = decode_day_file(path)
                digest = file_sha256(path)
                after = path.stat()
            except (OSError,ValueError):
                excluded['invalid_file'] += 1
                continue
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                excluded['file_changed_during_read'] += 1
                continue
            saved_at = datetime.fromtimestamp(after.st_mtime, ZoneInfo('Asia/Shanghai'))
            saved_date = saved_at.date().isoformat()
            # A live session can appear in the same file as completed sessions.
            # Its trading date alone does not establish a completed daily bar.
            retained = [
                bar for bar in bars
                if bar['timestamps'] < saved_date
                or (bar['timestamps'] == saved_date and saved_at.hour >= 15)
            ]
            excluded['uncompleted_rows_at_file_write'] += len(bars) - len(retained)
            bars = retained
            if not bars:
                excluded['empty'] += 1
                continue
            parsed[code] = {
                'name':name,'path':path,'sha256':digest,'bars':bars,
                'file_mtime':saved_at.astimezone(timezone.utc).isoformat(),
            }
    return parsed,dict(excluded)


def main() -> int:
    parser=argparse.ArgumentParser(description='Append PingAn local daily cache to Lumo dev immutable observations.')
    parser.add_argument('--terminal-root',type=Path,default=Path(os.getenv('PINGAN_TERMINAL_ROOT',str(DEFAULT_TERMINAL_ROOT))))
    parser.add_argument('--db',type=Path,default=DEFAULT_DB)
    parser.add_argument('--config-dir',type=Path,default=DEFAULT_CONFIG)
    parser.add_argument('--apply',action='store_true',help='Append raw-only observation batches; canonical OHLCV is never modified.')
    args=parser.parse_args()
    if not args.terminal_root.is_dir():
        raise SystemExit(f'PingAn terminal root missing: {args.terminal_root}')

    parsed,excluded=parse_terminal_cache(args.terminal_root)
    if not parsed:
        raise SystemExit('no valid in-scope PingAn daily cache files; nothing written')
    os.environ['KRONOS_SQLITE_PATH']=str(args.db)
    os.environ['KRONOS_CONFIG_DIR']=str(args.config_dir)
    sys.path.insert(0,str(REPO))
    import pandas as pd
    from data_store import data_coverage_repo
    from data_store.source_rights_gate import require_source_rights
    decision=require_source_rights('pingan_terminal','ohlcv','current_review',frequency='1d')
    if not decision.allowed:
        raise SystemExit(f'PingAn development current_review access blocked: {decision.reason_code}')
    contract,_=data_coverage_repo._normalise_contract('pingan_terminal',CONTRACT)
    prepared={}
    for code,item in parsed.items():
        frame=pd.DataFrame(item['bars'],columns=['timestamps','open','high','low','close','volume','amount'])
        frame['timestamps']=pd.to_datetime(frame['timestamps'])
        prepared[code]=(item,frame,data_coverage_repo.payload_sha256(frame))
    manifest_material='\n'.join(f"{code}|{item['sha256']}|{payload_hash}" for code,(item,_,payload_hash) in sorted(prepared.items())).encode('utf-8')
    manifest_hash=hashlib.sha256(manifest_material).hexdigest()
    db_uri='file:'+args.db.resolve().as_posix()+'?mode=ro'
    conn=sqlite3.connect(db_uri,uri=True, timeout=15.0)
    canonical_before=conn.execute("select count(*),sum(case when amount is null then 1 else 0 end) from ohlcv where frequency='1d'").fetchone()
    existing={(row[0],row[1]) for row in conn.execute("select code,payload_sha256 from ohlcv_observation_batch where source='pingan_terminal' and frequency='1d' and fetch_status='success'")}
    conn.close()
    new_codes=[code for code,(_,_,payload_hash) in prepared.items() if (code,payload_hash) not in existing]
    new_rows=sum(len(prepared[code][0]['bars']) for code in new_codes)
    summary={'mode':'apply' if args.apply else 'dry_run','source':'pingan_terminal','terminal_root':str(args.terminal_root),'source_manifest_sha256':manifest_hash,'securities':len(parsed),'rows':sum(len(x['bars']) for x in parsed.values()),'date_range':[min(x['bars'][0]['timestamps'] for x in parsed.values()),max(x['bars'][-1]['timestamps'] for x in parsed.values())],'excluded':excluded,'source_access_reason':decision.reason_code,'source_access_evidence_ref':decision.evidence_ref,'canonical_before':canonical_before,'existing_exact_batches':len(existing),'batches_to_append':len(new_codes),'rows_to_append':new_rows,'batches_to_skip':len(prepared)-len(new_codes)}
    if not args.apply:
        print(json.dumps(summary,ensure_ascii=False,indent=2))
        return 0

    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output_dir=REPO/'runtime'/'research'/'pingan_day_cache_import'/stamp
    output_dir.mkdir(parents=True,exist_ok=True)
    journal_path=output_dir/'import_journal.jsonl'
    report_path=output_dir/'import_report.json'
    imported=failed=imported_rows=0
    received=datetime.now(timezone.utc).isoformat()
    for index,code in enumerate(new_codes,1):
        item,frame,payload_hash=prepared[code]
        provider_payload=[{'source_file':str(item['path'].relative_to(args.terminal_root)),'source_file_sha256':item['sha256'],'source_file_mtime_utc':item['file_mtime'],'format':'hd1.0','parser_version':'pingan-hd1-local-cache-v1','name':item['name'],'row_count':len(item['bars']),'volume_unit':'shares','amount_unit':'CNY','manifest_sha256':manifest_hash}]
        try:
            batch_id=data_coverage_repo.record_observation_and_merge(
                code=code,frequency='1d',source='pingan_terminal',adjustment_contract=CONTRACT,
                requested_start=item['bars'][0]['timestamps'].replace('-',''),requested_end=item['bars'][-1]['timestamps'].replace('-',''),
                received_at=received,frame=frame,provider_payload=provider_payload,merge_canonical=False,
                provider_contract_version='pingan-hd1-local-cache-v1')
            event={'status':'imported','code':code,'name':item['name'],'batch_id':batch_id,'rows':len(item['bars']),'payload_sha256':payload_hash}
            imported+=1;imported_rows+=len(item['bars'])
        except Exception as exc:
            event={'status':'failed','code':code,'name':item['name'],'rows':len(item['bars']),'error_type':type(exc).__name__,'message':str(exc)[:300]}
            failed+=1
        with journal_path.open('a',encoding='utf-8',newline='\n') as journal:
            journal.write(json.dumps(event,ensure_ascii=False,sort_keys=True)+'\n')
        if index%100==0:
            print(f'progress={index}/{len(new_codes)} imported={imported} failed={failed}',flush=True)
    verify=sqlite3.connect(db_uri,uri=True, timeout=15.0)
    canonical_after=verify.execute("select count(*),sum(case when amount is null then 1 else 0 end) from ohlcv where frequency='1d'").fetchone()
    pingan_totals=verify.execute("select count(*),coalesce(sum(row_count),0),count(distinct code),sum(case when persist_status='raw_only' then 1 else 0 end),sum(case when adjustment_contract_status='known' then 1 else 0 end) from ohlcv_observation_batch where source='pingan_terminal' and frequency='1d' and fetch_status='success'").fetchone()
    verify.close()
    if canonical_before!=canonical_after:
        raise SystemExit(f'canonical OHLCV unexpectedly changed: before={canonical_before}; after={canonical_after}')
    result={**summary,'mode':'apply','imported_batches':imported,'imported_rows':imported_rows,'failed_batches':failed,'canonical_after':canonical_after,'pingan_stored_batches_rows_codes_rawonly_known':pingan_totals,'journal_path':str(journal_path),'finished_at_utc':datetime.now(timezone.utc).isoformat()}
    report_path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 1 if failed else 0


if __name__=='__main__':
    raise SystemExit(main())

