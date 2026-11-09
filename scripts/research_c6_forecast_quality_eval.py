"""Recompute forecast metrics from a frozen local JSON snapshot run."""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from research.c6_forecast_quality_eval import evaluate_frozen_run


def sha256_file(path: Path) -> str:
    digest=hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda:handle.read(1024*1024),b''):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    if args.output.resolve() == args.input.resolve():
        parser.error('output must not overwrite input')
    if args.output.exists():
        parser.error('output already exists; choose a fresh evidence path')
    raw=args.input.read_bytes()
    run=json.loads(raw.decode('utf-8'))
    result=evaluate_frozen_run(run)
    result['source_sha256']=hashlib.sha256(raw).hexdigest()
    result['evaluator_sha256']=sha256_file(Path(__file__).resolve().parents[1]/'research'/'c6_forecast_quality_eval.py')
    result['runner_sha256']=sha256_file(Path(__file__).resolve())
    result['source_baseline_crosscheck']='not_requested'
    if isinstance(run.get('summary'),dict):
        for horizon,metrics in result['horizons'].items():
            legacy=run['summary'].get(horizon)
            if not isinstance(legacy,dict):
                raise SystemExit(f'legacy summary missing horizon {horizon}')
            checks={
                'requested_denominator':legacy.get('forecasts'),
                'scored_denominator':legacy.get('scored'),
            }
            if any(metrics[k]!=v for k,v in checks.items()):
                raise SystemExit(f'denominator mismatch at horizon {horizon}: {checks}')
            if not isinstance(legacy.get('mae_pp'),(int,float)) or abs(metrics['mae_pp']-float(legacy['mae_pp']))>0.000051:
                raise SystemExit(f'MAE crosscheck mismatch at horizon {horizon}')
        result['source_baseline_crosscheck']='matched requested/scored denominators and rounded legacy MAE for every horizon'
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('F4_METRICS_RECOMPUTED_NOT_ACCEPTED')
    print('effect_status='+result['effect_status'])
    print('acceptance_status='+result['acceptance_status'])
    print('input_sha256='+result['source_sha256'])
    print('requested_snapshots='+str(result['requested_snapshot_denominator']))
    print('source_crosscheck='+result['source_baseline_crosscheck'])
    for h,m in result['horizons'].items():
        def metric(value):
            return f"{value:.6f}" if isinstance(value, (int, float)) else "n/a"
        print(f"horizon_{h}m scored={m['scored_denominator']}/{m['requested_denominator']} coverage={metric(m['coverage'])} mae_pp={metric(m['mae_pp'])} zero_mae_pp={metric(m['zero_return_baseline_mae_pp'])}")
    return 0

if __name__=='__main__':
    raise SystemExit(main())
