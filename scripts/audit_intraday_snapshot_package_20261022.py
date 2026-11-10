import csv, datetime as dt, hashlib, json, math, os, pathlib, statistics
from collections import Counter, defaultdict

ROOT = pathlib.Path(os.environ.get('LUMO_RESEARCH_ROOT', pathlib.Path(__file__).resolve().parents[1]))
DATA = ROOT / 'lab_tmp/data/intraday_readonly_snapshot_20261022'
SNAP_PATH = DATA / 'intraday_forecast_snapshot.jsonl'
SAMPLE_PATH = DATA / 'intraday_prediction_sample.jsonl'
MODEL_PATH = ROOT / 'lab_tmp/models/frozen_mainboard_v2.json'
OUT = ROOT / 'lab_tmp/results/intraday_snapshot_audit_20261022'
OUT.mkdir(parents=True, exist_ok=True)
CLASSES = ('DOWN', 'NEUTRAL', 'UP')

def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
def stamp_key(value):
    return str(value or '')[:19].replace('T', ' ')
def exchange(x):
    return 'sz' if float(x.get('shenzhen') or 0) >= .5 else 'sh'
def actual_class(change, band):
    return 2 if change > band else 0 if change < -band else 1
def pred_class(prob):
    return max(range(3), key=lambda i: prob[i])
def metrics(rows):
    n=len(rows); cm=[[0]*3 for _ in range(3)]; pcm=[[0]*3 for _ in range(3)]
    actual=Counter(); predicted=Counter(); prior_predicted=Counter(); brier=prior_brier=0.0; dir_emit=dir_hits=0
    point_errors=[]; zero_errors=[]
    for r in rows:
        a,p,b=r['actual'],r['pred'],r['prior_pred']; cm[a][p]+=1;pcm[a][b]+=1
        actual[CLASSES[a]]+=1;predicted[CLASSES[p]]+=1;prior_predicted[CLASSES[b]]+=1
        brier+=r['brier'];prior_brier+=r['prior_brier']
        if p!=1: dir_emit+=1;dir_hits+=int(p==a)
        if r.get('point_error') is not None:
            point_errors.append(r['point_error']);zero_errors.append(r['zero_error'])
    n_correct=sum(cm[i][i] for i in range(3)); prior_correct=sum(pcm[i][i] for i in range(3))
    actual_non_neutral=sum(actual[c] for c in ('DOWN','UP'))
    res={'n':n,'dates':sorted({r['date'] for r in rows}),'stocks':len({r['code'] for r in rows}),
         'actual':{c:actual[c] for c in CLASSES},'predicted_argmax':{c:predicted[c] for c in CLASSES},
         'prior_argmax':{c:prior_predicted[c] for c in CLASSES},
         'confusion_actual_rows_predicted_columns':cm,'prior_confusion_actual_rows_predicted_columns':pcm,
         'accuracy':n_correct/n if n else None,'prior_argmax_accuracy':prior_correct/n if n else None,
         'precision':{CLASSES[i]:(cm[i][i]/sum(cm[j][i] for j in range(3)) if sum(cm[j][i] for j in range(3)) else None) for i in range(3)},
         'direction_shadow_coverage':dir_emit/n if n else None,
         'direction_shadow_precision_on_emitted':dir_hits/dir_emit if dir_emit else None,
         'direction_shadow_accuracy_on_actual_non_neutral':dir_hits/actual_non_neutral if actual_non_neutral else None,
         'official_direction_output_counts':dict(Counter(r['official_direction'] for r in rows)),
         'official_direction_output_coverage':sum(r['official_direction']!='uncertain' for r in rows)/n if n else None,
         'brier':brier/n if n else None,'exchange_prior_brier':prior_brier/n if n else None,
         'relative_brier_improvement_pct':(1-brier/prior_brier)*100 if n and prior_brier else None,
         'point_prediction_coverage':len(point_errors)/n if n else None,
         'point_mae_pp':sum(point_errors)/len(point_errors) if point_errors else None,
         'zero_change_mae_pp':sum(zero_errors)/len(zero_errors) if zero_errors else None}
    return res,cm

snapshots=read_jsonl(SNAP_PATH); samples=read_jsonl(SAMPLE_PATH); model=json.loads(MODEL_PATH.read_text(encoding='utf-8'))
current_snap={}
for r in snapshots:
    if str(r.get('model_version','')).startswith('mainboard-calibrated-forest-v2'):
        current_snap[(r.get('code'),stamp_key(r.get('anchor_bar_at')))]=r
by_h=defaultdict(list); by_stock=[]; stored_brier_diff={}
for s in samples:
    x=s.get('features_json') or {}; labs=s.get('labels_json') or {}
    for h in ('5','15','30','60'):
        y=labs.get(h)
        if y is None: continue
        sr=current_snap.get((s.get('code'),stamp_key(s.get('anchor_bar_at'))))
        if not sr: continue
        forecast=(sr.get('predictions_json') or {}).get(h) or {}; prob=forecast.get('probability')
        if not isinstance(prob,dict) or any(k not in prob for k in ('down','neutral','up')): continue
        band=max(.03,float(x.get('tick_pct') or 0)*.5,float(x.get('volatility_12') or 0)*math.sqrt(int(h)/5)*.15)
        a=actual_class(float(y),band); p=[float(prob[k]) for k in ('down','neutral','up')]
        prior_spec=model['horizons'][h]
        prior=[float(v) for v in prior_spec.get('prior_by_exchange',{}).get(exchange(x),prior_spec['prior'])]
        one=[int(i==a) for i in range(3)]
        eval_item=(sr.get('evaluation_json') or {}).get(h) or {}
        stored=eval_item.get('brier')
        brier=sum((p[i]-one[i])**2 for i in range(3))
        if stored is not None: stored_brier_diff.setdefault(h,[]).append(abs(float(stored)-brier))
        pred=(sr.get('predictions_json') or {}).get(h) or {}
        by_h[h].append({'date':s.get('trade_date'),'code':s.get('code'),'actual':a,'pred':pred_class(p),
            'prior_pred':pred_class(prior),'brier':brier,'prior_brier':sum((prior[i]-one[i])**2 for i in range(3)),
            'official_direction':str(pred.get('direction') or 'uncertain').lower(),
            'point_error':abs(float(pred['change_pct'])-float(y)) if pred.get('change_pct') is not None else None,
            'zero_error':abs(float(y))})

b0_summary={};
for h,rows in sorted(by_h.items(),key=lambda kv:int(kv[0])):
    m,_=metrics(rows); m['stored_brier_absdiff_max']=max(stored_brier_diff.get(h,[0]))
    m['sample_rows_with_label']=len(rows);m['note']='descriptive, one viewed date; not confirmatory'
    b0_summary[h]=m
    groups=defaultdict(list)
    for r in rows: groups[r['code']].append(r)
    for code,items in sorted(groups.items()):
        sm,_=metrics(items)
        by_stock.append({'model':'mainboard-calibrated-forest-v2','date':items[0]['date'],'horizon_minutes':int(h),'code':code,**sm})

# Legacy point model: honor the journal's fallback neutral band (1e-9) because its snapshots lack neutral_band_pct.
legacy=defaultdict(list); legacy_summary={}
for r in snapshots:
    if r.get('model_version')!='five-minute-drift-v4': continue
    for h in ('15','30','60'):
        ev=(r.get('evaluation_json') or {}).get(h) or {}
        if ev.get('status')!='scored' or ev.get('actual_change_pct') is None or ev.get('predicted_change_pct') is None: continue
        y=float(ev['actual_change_pct']); pred=float(ev['predicted_change_pct']); a=actual_class(y,1e-9);p=actual_class(pred,1e-9)
        legacy[h].append({'date':r.get('trade_date'),'code':r.get('code'),'actual':a,'pred':p,'actual_pct':y,'predicted_pct':pred,
             'abs_error':abs(pred-y),'zero_error':abs(y),'direction_hit':ev.get('direction_hit')})
for h,rows in sorted(legacy.items(),key=lambda kv:int(kv[0])):
    n=len(rows); cm=[[0]*3 for _ in range(3)]; ac=Counter();pc=Counter()
    for z in rows:cm[z['actual']][z['pred']]+=1;ac[CLASSES[z['actual']]]+=1;pc[CLASSES[z['pred']]]+=1
    actual_non=sum(ac[c] for c in ('DOWN','UP')); emitted=sum(pc[c] for c in ('DOWN','UP'))
    hits=sum(cm[i][i] for i in range(3)); directional_hits=cm[0][0]+cm[2][2]
    directional_pred_correct=directional_hits
    emitted_directional_actual=cm[0][0]+cm[0][2]+cm[2][0]+cm[2][2]
    true_emitted_directional=cm[0][0]+cm[2][2]
    info={'n_scored':n,'date_count':len({z['date'] for z in rows}),'stocks':len({z['code'] for z in rows}),
       'actual':{c:ac[c] for c in CLASSES},'predicted':{c:pc[c] for c in CLASSES},
       'confusion_actual_rows_predicted_columns':cm,'three_class_accuracy':hits/n if n else None,
       'majority_actual_class_accuracy_in_sample':max(ac.values())/n if n else None,
       'always_neutral_zero_baseline_accuracy':ac['NEUTRAL']/n if n else None,
       'directional_actual_n':actual_non,'direction_hits_on_directional_actual_including_neutral_predictions_as_misses':directional_hits/actual_non if actual_non else None,
       'directional_prediction_n':emitted,'directional_prediction_coverage':emitted/n if n else None,
       'direction_precision_including_neutral_false_directions':true_emitted_directional/emitted if emitted else None,
       'actual_directional_coverage':emitted_directional_actual/actual_non if actual_non else None,
       'model_neutral_prediction_n':pc['NEUTRAL'],'model_neutral_misclassified_actual_direction_rate':(cm[0][1]+cm[2][1])/pc['NEUTRAL'] if pc['NEUTRAL'] else None,
       'point_mae_pp':sum(z['abs_error'] for z in rows)/n,'zero_change_mae_pp':sum(z['zero_error'] for z in rows)/n,
       'point_rmse_pp':math.sqrt(sum(z['abs_error']**2 for z in rows)/n),'zero_change_rmse_pp':math.sqrt(sum(z['zero_error']**2 for z in rows)/n),
       'legacy_persisted_direction_hit_rate_all_scored':sum(z['direction_hit'] is True for z in rows)/n if n else None,
       'neutral_band':'1e-9 pp (journal fallback for old point forecasts; exact-zero neutral only)',
       'note':'exploratory legacy model, one viewed date; not a current-model or confirmatory result'}
    legacy_summary[h]=info
    groups=defaultdict(list)
    for z in rows:groups[z['code']].append(z)
    for code,items in sorted(groups.items()):
        by_stock.append({'model':'five-minute-drift-v4','date':items[0]['date'],'horizon_minutes':int(h),'code':code,
          'n_scored':len(items),'actual':{c:sum(z['actual']==i for z in items) for i,c in enumerate(CLASSES)},
          'predicted':{c:sum(z['pred']==i for z in items) for i,c in enumerate(CLASSES)},
          'confusion_actual_rows_predicted_columns':None,
          'three_class_accuracy':sum(z['actual']==z['pred'] for z in items)/len(items),
          'point_mae_pp':sum(z['abs_error'] for z in items)/len(items),'zero_change_mae_pp':sum(z['zero_error'] for z in items)/len(items)})

model_distribution=Counter((r.get('trade_date'),r.get('model_version')) for r in snapshots)
date_stats={}
for (day,version),rs in sorted(((k,[r for r in snapshots if (r.get('trade_date'),r.get('model_version'))==k]) for k in model_distribution)):
    date_stats[f'{day}|{version}']={'rows':len(rs),'codes':len({r.get('code') for r in rs})}
# Availability and time alignment for all current-model scored forecasts.
current_alignment={'target_equals_actual':0,'target_actual_pairs':0,'return_formula_matches_anchor_price':0,'return_formula_n':0,'point_available_rows':0,'direction_states':Counter()}
for r in snapshots:
    if not str(r.get('model_version','')).startswith('mainboard-calibrated-forest-v2'):continue
    for h,e in (r.get('evaluation_json') or {}).items():
        pred=(r.get('predictions_json') or {}).get(h) or {}
        if e.get('status')!='scored':continue
        current_alignment['point_available_rows']+=int(pred.get('change_pct') is not None)
        current_alignment['direction_states'][str(pred.get('direction') or 'uncertain').lower()]+=1
        if pred.get('target_at') and e.get('actual_at'):
            current_alignment['target_actual_pairs']+=1
            current_alignment['target_equals_actual']+=int(stamp_key(pred['target_at'])==stamp_key(e['actual_at']))
        if e.get('actual_price') is not None and r.get('anchor_price'):
            current_alignment['return_formula_n']+=1
            raw=(float(e['actual_price'])/float(r['anchor_price'])-1)*100
            current_alignment['return_formula_matches_anchor_price']+=int(abs(raw-float(e.get('actual_change_pct') or 0))<=.0002)
current_alignment['direction_states']=dict(current_alignment['direction_states'])

current_alignment['direction_states']=dict(current_alignment['direction_states'])
direction_diagnostics={}
for h in ('5','15','30','60'):
    values=[]
    for sample in samples:
        if (sample.get('labels_json') or {}).get(h) is None: continue
        snap=current_snap.get((sample.get('code'),stamp_key(sample.get('anchor_bar_at'))))
        if not snap: continue
        forecast=(snap.get('predictions_json') or {}).get(h) or {}; prob=forecast.get('probability') or {}
        if not all(k in prob for k in ('down','neutral','up')): continue
        down,neutral,up=(float(prob[k]) for k in ('down','neutral','up'))
        values.append({'pmax':max(down,neutral,up),'signed_margin':up-down,'abs_margin':abs(up-down),
            'neutral_band_pct':forecast.get('neutral_band_pct'),'stored_direction':str(forecast.get('direction') or 'uncertain').lower()})
    def describe(key):
        xs=sorted(float(v[key]) for v in values if v.get(key) is not None)
        if not xs: return None
        return {'min':xs[0],'median':statistics.median(xs),'p90':xs[int((len(xs)-1)*.9)],'max':xs[-1]}
    threshold=float(model['horizons'][h]['direction_cutoff'])
    qualified=sum((v['signed_margin']>=.1 and v['pmax']>=threshold) or
                  (v['signed_margin']<=-.1 and v['pmax']>=threshold) for v in values)
    direction_diagnostics[h]={'n':len(values),'direction_cutoff':threshold,'required_abs_up_minus_down_margin':.1,
       'pmax':describe('pmax'),'signed_p_up_minus_p_down':describe('signed_margin'),
       'absolute_p_up_minus_p_down':describe('abs_margin'),'neutral_band_pct':describe('neutral_band_pct'),
       'pmax_below_cutoff_n':sum(v['pmax']<threshold for v in values),
       'abs_margin_below_0_1_n':sum(v['abs_margin']<.1 for v in values),
       'raw_direction_criterion_qualified_n':qualified,
       'stored_direction_counts':dict(Counter(v['stored_direction'] for v in values)),
       'direction_approved_by_exchange':model['horizons'][h].get('direction_approved_by_exchange'),
       'operational_abstention_reason':'all rows fail Pmax >= cutoff; SH/SZ approval gate is also false and would force uncertain even if probability passed'}

meta={'generated_at':'2026-10-22 Asia/Shanghai','purpose':'isolated exploratory audit of already viewed exported snapshots only',
 'input_files':{str(p):{'sha256':sha(p),'bytes':p.stat().st_size} for p in (SNAP_PATH,SAMPLE_PATH,MODEL_PATH)},
 'frozen_model':{'model_version':model.get('model_version'),'artifact_id':model.get('artifact_id'),'sha256':sha(MODEL_PATH),
   'feature_version':model.get('feature_version'),'evaluation_through':model.get('evaluation_through'),'features':model.get('features'),
   'direction_approved_by_exchange':{h:model['horizons'][h].get('direction_approved_by_exchange') for h in ('5','15','30','60')},
   'prior_type':'model artifact prior_by_exchange; compared as a fixed pre-existing simple baseline, not B1 slot prior'},
 'snapshot_package':{'forecast_rows':len(snapshots),'dates':sorted({r.get('trade_date') for r in snapshots}),
   'codes':len({r.get('code') for r in snapshots}),'by_date_and_model':date_stats,
   'evaluation_status_counts':{f'{h}|{status}':count for (h,status),count in Counter((h,e.get('status')) for r in snapshots for h,e in (r.get('evaluation_json') or {}).items()).items()},
   'evaluation_point_observations':current_alignment,'direction_diagnostics':direction_diagnostics},
 'feature_label_package':{'rows':len(samples),'dates':sorted({r.get('trade_date') for r in samples}),
   'codes':len({r.get('code') for r in samples}),'labelled_rows_by_horizon':{h:sum((r.get('labels_json') or {}).get(h) is not None for r in samples) for h in ('5','15','30','60')},
   'label_maturity_values':dict(Counter(r.get('label_maturity') or 'missing' for r in samples)),
   'point_availability':'all current-model forecasts have point_available=false / change_pct null in the matched scored sample'},
 'exploratory_current_model_vs_exchange_prior':b0_summary,
 'legacy_point_forecast_diagnostics':legacy_summary,
 'confirmatory_gate':{'status':'NO-GO / insufficient legal, PIT, temporal and maturity evidence','eligible_confirmatory_paired_samples':0,
   'descriptive_paired_rows_by_horizon':{h:m['n'] for h,m in b0_summary.items()},
   'blockers':['feature-label sample has one trading date only (2026-10-20), so no date-grouped rolling train/test folds or date-block confidence interval',
      'these forecasts, labels and legacy evaluation windows were previously viewed; cannot be called blind/OOS',
      'row label_maturity is unknown_not_persisted and the export lacks a verified complete_through watermark/source-provenance per target bar',
      'lab has no full source-complete continuous 5-minute OHLCV history; four-stock BaoStock probe is only a small probe and its data-use/training rights are not confirmed',
      'historical training-label rows for a new B-MAJ/B1 prior are absent; B1 exchange-by-slot cannot be fit without test leakage',
      'no execution prices/fills or frozen fee/slippage/T+1 execution contract; cost-adjusted returns cannot be calculated'],
   'required_for_retest':['at least 60 consecutive unseen trading days after model evaluation_through, in verified source-complete 5m bars with provider and use rights',
      'PIT bar availability/decision cutoff timestamps, target exact time and maturity ledger for each stock/horizon',
      'frozen historical security eligibility/status/universe and survivorship handling',
      'training-period labels to fit B-MAJ and B1 without touching test labels',
      'frozen execution/cost assumptions and quotes/fills only if measuring returns']}}

# Export per-stock diagnostics, with JSON columns kept self-contained.
with (OUT/'by_stock_horizon.csv').open('w',encoding='utf-8-sig',newline='') as f:
    fields=sorted({k for row in by_stock for k in row})
    w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
    for row in by_stock:w.writerow({k:(json.dumps(v,ensure_ascii=False,separators=(',',':')) if isinstance(v,(dict,list)) else v) for k,v in row.items()})
(OUT/'manifest.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'out':str(OUT),'forecast_rows':len(snapshots),'sample_rows':len(samples),'current':b0_summary,'legacy':legacy_summary,'gate':meta['confirmatory_gate']},ensure_ascii=False,indent=2))

