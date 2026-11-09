"""Replay existing Lumo P3 B0/B1 daily forecasts on a frozen Qlib-layout sample.

Retrospective smoke test only: no Qlib training, provider, database or service.
"""
from __future__ import annotations
import argparse, hashlib, json, os, random, struct, sys
from pathlib import Path
PROJECT_ROOT=Path(os.environ.get('LUMO_PROJECT_ROOT',Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0,str(PROJECT_ROOT))
from analysis.daily_forecast_service import DailyForecastService
from research.c6_forecast_quality_eval import evaluate_frozen_run


def sha_bytes(b: bytes) -> str: return hashlib.sha256(b).hexdigest()
def sha_file(p: Path) -> str: return sha_bytes(p.read_bytes())
def decode_series(raw: bytes, calendar_len: int):
    if len(raw)<4 or (len(raw)-4)%4: raise ValueError('bad_binary_length')
    offset_f=struct.unpack('<f',raw[:4])[0]; offset=int(offset_f)
    if offset_f!=offset or offset<0: raise ValueError('bad_calendar_offset')
    vals=struct.unpack('<'+'f'*((len(raw)-4)//4),raw[4:])
    if offset+len(vals)>calendar_len: raise ValueError('calendar_overflow')
    return (float('nan'),)*offset+vals+(float('nan'),)*(calendar_len-offset-len(vals)),offset

def select_sample(active: list[str], count: int, seed: int) -> list[str]:
    universe=sorted(set(active))
    if count<1 or len(universe)<count: raise ValueError('sample_count_invalid_or_universe_too_small')
    return sorted(random.Random(seed).sample(universe,count))

def read_series(root: Path, code: str, field: str, cal_len: int):
    path=root/'features'/code/f'{field}.day.bin'
    vals,offset=decode_series(path.read_bytes(),cal_len)
    return vals,path,offset

def canonical(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--data-root',required=True,type=Path)
    ap.add_argument('--date',default='2024-01-02')
    ap.add_argument('--seed',type=int,default=20261102)
    ap.add_argument('--count',type=int,default=100)
    ap.add_argument('--output-dir',required=True,type=Path)
    args=ap.parse_args(); data=args.data_root; output=args.output_dir
    if output.exists(): raise SystemExit('output dir exists; use a fresh directory')
    calendar_path=data/'calendars/day.txt'; instrument_path=data/'instruments/csi300.txt'
    calendar=calendar_path.read_text(encoding='ascii').splitlines()
    if args.date not in calendar: raise SystemExit('session_missing')
    t=calendar.index(args.date)
    if t<20 or t+3>=len(calendar): raise SystemExit('insufficient_history_or_forward_labels')
    active=[]
    for line in instrument_path.read_text(encoding='ascii').splitlines():
        fields=line.split()
        if len(fields)>=3 and fields[1]<=args.date<=fields[2]: active.append(fields[0])
    active=sorted(set(active))
    selected=select_sample(active,args.count,args.seed)
    target_dates=[calendar[t+h] for h in (1,2,3)]
    service=DailyForecastService(); model_runs={}; all_hashes={
        'calendars/day.txt':sha_file(calendar_path),'instruments/csi300.txt':sha_file(instrument_path)}
    per_model_rows={'B0':[],'B1':[]}
    for code in selected:
        arrays={}; offsets={}
        for field in ('open','high','low','close'):
            values,path,offset=read_series(data,code,field,len(calendar))
            arrays[field]=values; offsets[field]=offset
            all_hashes[path.relative_to(data).as_posix()]=sha_file(path)
        if len(set(offsets.values()))!=1: raise ValueError(f'field_offset_mismatch:{code}')
        records=[]
        for i in range(t-20,t+1):
            bar={field:arrays[field][i] for field in ('open','high','low','close')}
            if any(not isinstance(v,(int,float)) or not (v==v and abs(v)!=float('inf')) for v in bar.values()):
                raise ValueError(f'missing_or_nonfinite_history:{code}:{calendar[i]}')
            records.append({'date':calendar[i],**bar})
        input_contract={'schema_version':'lumo-quant-input-v1','frequency':'1d','analysis_allowed':True,
            'data_status':'available','completeness':'complete','provisional':False,'code':code,
            'source':'pinned-local-public-qlib-layout','price_adjustment':'raw','last_bar_at':args.date,
            'data_as_of':args.date,'record_count':len(records),'input_hash':sha_bytes(canonical(records))}
        snapshot={'code':code,'input_contract':input_contract,'records':records}
        actuals={str(h):(arrays['close'][t+h]/arrays['close'][t]-1)*100 for h in (1,2,3)}
        if any(not (arrays['close'][t+h]>0 and arrays['close'][t]>0) for h in (1,2,3)):
            raise ValueError(f'label_close_invalid:{code}')
        for model in ('B0','B1'):
            pred=service.predict(snapshot,model,request_id=f'f4-{args.date}-{args.seed}-{code}-{model}',
                generated_at=args.date+'T15:05:00+08:00',target_dates=target_dates,
                calendar_confirmed=True,calendar_ref={'source':'local Qlib calendar','sha256':sha_file(calendar_path)})
            per_model_rows[model].append({'security_id':code,'prediction_session':args.date,
                'forecast_generated_at':pred['generated_at'],'input_sha256':input_contract['input_hash'],
                'predicted_return_pct':{str(h):pred['horizon_results'][h-1]['point_return']*100 for h in (1,2,3)},
                'actual_raw_close_return_pct':actuals})
            evaluation={str(h):{'status':'scored','predicted_pct':pred['horizon_results'][h-1]['point_return']*100,
                'actual_pct':actuals[str(h)]} for h in (1,2,3)}
            model_runs.setdefault(model,[]).append({'code':code,'anchor_at':args.date+'T15:00:00+08:00',
                'as_of':pred['generated_at'],'evaluation':evaluation})
    # Freeze the complete 300-member eligible frame and the deterministic 100/300 selection mapping.
    selected_set=set(selected)
    frame=[{'security_id':code,'prediction_session':args.date,
            'selection_state':'requested' if code in selected_set else 'not_selected_by_seed'} for code in active]
    results={}
    for model in ('B0','B1'):
        run={'date':args.date,'model_version':'p3-'+model.lower()+'-retrospective-replay',
             'sample':[{'code':code} for code in selected],
             'snapshots':[{'code':row['code'],'anchor_at':row['anchor_at'],'as_of':row['as_of'],
                           'evaluation':row['evaluation']} for row in model_runs[model]]}
        results[model]=evaluate_frozen_run(run,('1','2','3'))
    dataset_root=data.parents[1]
    archive=dataset_root/'cn_data.zip'; manifest=dataset_root/'manifest.json'
    hashes={
        'experiment_kind':'retrospective_p3_daily_replay_on_qlib_layout',
        'status':'EXPLORATORY_NOT_C6_ACCEPTANCE',
        'sample_session':args.date,'target_sessions':target_dates,'sample_seed':args.seed,
        'eligible_universe_denominator':len(active),'requested_candidate_denominator':len(selected),
        'not_selected_from_universe':len(active)-len(selected),'exclusion_denominator':0,
        'eligible_frame_sha256':sha_bytes(canonical(frame)),
        'requested_sample_sha256':sha_bytes(canonical([r for r in frame if r['selection_state']=='requested'])),
        'source_archive_sha256':sha_file(archive) if archive.exists() else None,
        'dataset_manifest_sha256':sha_file(manifest) if manifest.exists() else None,
        'source_file_hashes':all_hashes,'source_file_count':len(all_hashes),
        'lumo_daily_service_sha256':sha_file(PROJECT_ROOT/'analysis/daily_forecast_service.py'),
        'quality_evaluator_sha256':sha_file(PROJECT_ROOT/'research/c6_forecast_quality_eval.py'),
        'price_basis':'raw close/high/low/open; no corporate-action adjustment',
        'forecast_origin':'retrospective replay at 15:05 Asia/Shanghai after sample-session close; not an archived contemporaneous forecast',
        'eligible_frame':frame,'requested_sample':selected,'forecast_rows':per_model_rows,
        'metrics':results,'qlib_candidate':'not_run',
        'limitations':['Single forecast date; no uncertainty interval estimated.',
            'Source OHLC adjustment/action lineage and PIT availability are not independently certified.',
            'Labels use raw close and omit corporate-action corrections.',
            'B0 is the existing zero-drift Lumo baseline; B1 is the existing Lumo P3 drift forecast.',
            'No learned Qlib candidate or original contemporaneous daily forecast snapshot was evaluated.']}
    output.mkdir(parents=True)
    out=output/'f4_daily_replay.json'; out.write_text(json.dumps(hashes,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print('F4_DAILY_REPLAY_PROBE_PASS')
    print(f"eligible_universe={len(active)} requested={len(selected)} excluded_from_sample={len(active)-len(selected)} source_files={len(all_hashes)}")
    for model,result in results.items():
        for h,m in result['horizons'].items(): print(f"{model}_h{h} scored={m['scored_denominator']}/{m['requested_denominator']} mae_pp={m['mae_pp']:.6f} zero_mae_pp={m['zero_return_baseline_mae_pp']:.6f}")
    print('result_sha256='+sha_file(out))

if __name__=='__main__': main()
