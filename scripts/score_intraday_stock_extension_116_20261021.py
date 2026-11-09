"""Score a frozen historical 116-stock extension; no tuning or production writes."""
from __future__ import annotations
import datetime as dt, hashlib, json, sys, time
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'runtime/research/intraday_stock_extension_116_20261021'
sys.path.insert(0,str(ROOT))
from scripts import run_intraday_regime_transfer_20261021 as runner
from scripts import score_intraday_history_extension_20261021 as prior_scorer
from scripts.fetch_intraday_history_extension_20261021 import validate_one

def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest().upper()
def main():
 rp=OUT/'preregistration.json'; mp=OUT/'download_manifest.json'; ap=OUT/'download_session_audit.json'; up=OUT/'universe.json'; amp=OUT/'preregistration_amendment_before_scoring.json'
 reg=json.loads(rp.read_text(encoding='utf-8')); man=json.loads(mp.read_text(encoding='utf-8')); audit=json.loads(ap.read_text(encoding='utf-8')); universe=json.loads(up.read_text(encoding='utf-8'))
 amendment=json.loads(amp.read_text(encoding='utf-8'))
 rh=sha(rp); uh=sha(up)
 if amendment.get('parent_preregistration_sha256')!=rh or amendment.get('test_labels_or_metrics_viewed_before_amendment') is not False: raise RuntimeError('Pre-scoring amendment is not bound to the frozen preregistration')
 reg['analysis_start']=amendment['additions']['analysis_start']; reg['amendment_before_scoring']={'price_head':amendment['additions']['price_head']}
 if audit.get('initial_preregistration_sha256')!=rh or man.get('preregistration_sha256_at_start')!=rh: raise RuntimeError('Preregistration SHA mismatch')
 if audit.get('frozen_universe_sha256')!=uh or man.get('frozen_universe_sha256')!=uh: raise RuntimeError('Frozen universe SHA mismatch')
 if len(universe)!=116 or man.get('workers')!=1 or man.get('live_market_quotes_used') is not False: raise RuntimeError('Historical sample/serial-download guard failed')
 codes={r['code'] for r in universe}; results=man.get('results',{})
 if set(results)!=codes or any(results[c].get('status')!='ok' for c in codes): raise RuntimeError('The preregistered 116-stock sample is incomplete or has failures')
 if man.get('completed_count')!=116 or man.get('error_count')!=0: raise RuntimeError('Manifest completion count is not 116/116')
 started=time.monotonic(); integrity={}
 for row in universe:
  code=row['code']; path=OUT/'bars'/f"{code.replace('.','_')}.csv.gz"
  integrity[code]=validate_one(code,path,results[code])
  if integrity[code]['sha256']!=sha(path): raise RuntimeError(f'Unstable bar hash for {code}')
 bi={'verified_at':dt.datetime.now().astimezone().isoformat(),'valid_codes':len(integrity),'failed_codes':[],'per_code':integrity,'validation':'gzip/CSV header, code, timestamp order, numeric finiteness, OHLCV bounds, row count/boundaries and SHA-256'}
 (OUT/'bar_integrity.json').write_text(json.dumps(bi,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 runner.OUT=OUT; runner.SEED=int(reg['sampling_seed']); runner.CAPS=reg['sampling_caps_per_stock_per_split']; runner.ALPHAS=tuple(reg['alpha_grid'])
 arrays=runner.prepare_dataset(reg,man,universe)
 feature_manifest=json.loads((OUT/'feature_manifest.json').read_text(encoding='utf-8'))
 base=runner.score(arrays,reg)
 base['secondary_model_families']=prior_scorer.score_secondary_models(arrays,reg)
 adeq_cfg=reg['sample_adequacy']['per_fold_minimums']; adequacy={}
 for name,fold in base['folds'].items():
  row=fold.get('horizons',{}).get('5',{})
  if row.get('status')!='scored': adequacy[name]={'pass':False,'reason':'primary horizon missing/unscored'}; continue
  checks={'test_rows':row['n_test']>=adeq_cfg['test_rows'],'test_sessions':row['test_sessions']>=adeq_cfg['test_sessions'],'test_stocks':row['test_stocks']>=adeq_cfg['test_stocks'],'stock_holdout_stocks':row['test_stock_holdout_count']>=adeq_cfg['stock_holdout_stocks'],'test_rows_per_exchange':min(row['test_exchange_counts'].values())>=adeq_cfg['test_rows_per_exchange'],'stocks_per_exchange':min(row['test_exchange_stock_counts'].values())>=adeq_cfg['stocks_per_exchange']}
  adequacy[name]={'pass':all(checks.values()),'checks':checks,'test_rows':row['n_test'],'test_sessions':row['test_sessions'],'test_stocks':row['test_stocks'],'stock_holdout_stocks':row['test_stock_holdout_count'],'exchange_rows':row['test_exchange_counts'],'exchange_stocks':row['test_exchange_stock_counts']}
 summary=base['horizon_summaries'].get('5',{}); changes=summary.get('fold_brier_improvement_relative_pct',[]); ci=summary.get('paired_daily_block_bootstrap',{}).get('ci95',[None,None])
 brier_pass=bool(summary and summary.get('brier_improvement_relative_pct',0)>0 and ci[0] is not None and ci[0]>0 and len(changes)==3 and all(v>0 for v in changes) and not any(v < -2 for v in changes))
 adequate_pass=len(adequacy)==3 and all(v.get('pass') for v in adequacy.values())
 base['primary_decision']={'pass':bool(brier_pass and adequate_pass),'decision_label':'pre-registered 116-stock chronological +5m Brier gate','brier_fold_conditions_pass':brier_pass,'sample_adequacy_pass':adequate_pass,'sample_adequacy_by_fold':adequacy,'pooled_brier_ci95':ci,'fold_improvement_relative_pct':changes,'pass_rule':reg['pass_rule'],'interpretation':'Historical probability-score diagnostic only; not a profitability or live-deployment claim.'}
 base['experiment']=reg['study_id']; base['live_data_used']=False; base['preregistration_sha256_at_scoring']=rh; base['preregistration_amendment_sha256']=sha(amp); base['universe_sha256']=uh; base['bar_integrity_sha256']=sha(OUT/'bar_integrity.json'); base['bar_download_manifest_sha256']=sha(mp); base['feature_manifest_sha256']=sha(OUT/'feature_manifest.json'); base['prior_pilot_codes_excluded']=reg['sample_selection']['prior_outcome_exposed_codes_excluded']; base['stocks_by_exchange']=reg['sample_selection']['by_exchange']; base['calendar_date_holdout']=False; base['registered_at']=reg['registered_at']; base['pre_score_amendment_registered_at']=amendment['registered_at']; base['data_and_score_runtime_seconds']=round(time.monotonic()-started,2)
 base['protocol_amendment_status']='Exact independent preregistration and SHA were persisted before the first data request; historical dates overlap the previously reported four-stock pilot, but the 116 scored security labels were not previously inspected. Not a date-independent or fully blind confirmation.'
 base['production_model_sha256_matches_feature_preparation']=feature_manifest['production_model_sha256_before']==base['production_model_sha256_before']
 if not base['production_model_sha256_matches_feature_preparation'] or base['production_model_changed']: raise RuntimeError('Production model changed during research-only scoring')
 (OUT/'results.json').write_text(json.dumps(base,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
 write_report(base,reg)
 print('PRIMARY_DECISION',json.dumps(base['primary_decision'],ensure_ascii=False),flush=True)
 print('PRODUCTION_MODEL_UNCHANGED',True,flush=True)
 return 0

def write_report(result,reg):
 s=result['horizon_summaries'].get('5',{}); d=result['primary_decision']; folds=result['folds']; ci=d['pooled_brier_ci95']
 lines=['# 沪深主板 5 分钟历史扩展：116 只未评分证券','',f"**主门槛：{'通过' if d['pass'] else '未通过/不充分'}。** 这只是固定历史日期与固定证券集合上的概率评分诊断，不证明净收益、买卖点或未来有效。",'', '## 样本与预注册边界','',f"- BaoStock 历史 5m OHLCV，{reg['raw_start']} 至 {reg['raw_end']}，不复权、单连接串行；没有实时行情。",f"- 样本固定为既有 120 只平衡沪深代码，减去此前标签已查看的四只沪市 pilot 股票，共 116 只（沪 56、深 60）。无按结果、表现或数据完整性删股。",'- 只评分 2021H2、2022H2、2023H2 三个顺序测试折；用此前数据训练并用测试前半年校准。数据接口在 2020 年前无可用记录，因此不评分缺训练期的 2020H2。',"- 日期与此前四股试验重叠，但本次 116 只证券在 2020–2023 的标签此前未评分；这是旧日期的未评分证券扩展，不是未见日期盲测。模型配方在这些年份之后形成。",'- 固定 ExtraTrees 为唯一主模型；固定 HGB、LogisticRegression 为结构诊断，不能按本次结果选冠军或晋级生产。',f"- 预注册 SHA-256 `{result['preregistration_sha256_at_scoring']}`；证券清单 SHA-256 `{result['universe_sha256']}`。",'','## +5 分钟主结果','','| 测试折 | 标签 | 交易日 | 股票/留出 | 候选 Brier | 频率基线 | 相对改善 | 候选准确率 | 基线准确率 | 校准 ECE 下/平/涨 (候选 vs 基线) | 样本门槛 |','|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|']
 for name,f in folds.items():
  r=f.get('horizons',{}).get('5',{})
  if r.get('status')!='scored': lines.append(f'| {name} | — | — | — | — | — | — | — | — | — | 未评分 |'); continue
  ce=r['candidate'].get('classwise_probability_ece',{}); be=r['frequency_prior'].get('classwise_probability_ece',{})
  ece='; '.join(f"{k[0]} {ce.get(k,float('nan')):.4f}/{be.get(k,float('nan')):.4f}" for k in ('down','neutral','up'))
  gate='通过' if d['sample_adequacy_by_fold'][name]['pass'] else '不足'
  lines.append(f"| {name} | {r['n_test']:,} | {r['test_sessions']} | {r['test_stocks']}/{r['test_stock_holdout_count']} | {r['candidate']['brier']:.5f} | {r['frequency_prior']['brier']:.5f} | {r['brier_improvement_relative_pct']:+.2f}% | {r['candidate']['accuracy']:.2%} | {r['frequency_prior']['accuracy']:.2%} | {ece} | {gate} |")
 if s:
  lines += ['',f"合并 Brier 相对改善 **{s['brier_improvement_relative_pct']:+.2f}%**；固定 3 交易日块 95% 区间 **[{ci[0]:+.6f}, {ci[1]:+.6f}]**；达标折 {sum(x>0 for x in d['fold_improvement_relative_pct'])}/3。",'', '## 方式切换诊断','','| 固定模型 | 相对频率基线 Brier 改善 | 95% 区间 | 各折 |','|---|---:|---:|---|']
  for name,row in result.get('secondary_model_families',{}).items():
   ci2=row['paired_daily_block_bootstrap']['ci95']; fs=', '.join(f"{fn} {v['brier_improvement_relative_pct']:+.2f}%" for fn,v in row['folds'].items() if v.get('status')=='scored'); lines.append(f"| {name} | {row['pooled_relative_brier_improvement_pct']:+.2f}% | [{ci2[0]:+.6f}, {ci2[1]:+.6f}] | {fs} |")
 lines += ['', '## 限制与决策','',f"- 分类点位回归 MAE 改善 {s.get('price_head',{}).get('mae_improvement_relative_pct',float('nan')):+.2f}%；各折价格头收缩系数 {s.get('price_head',{}).get('fold_shrinkage',[])}。概率分数不能替代方向精度、价格误差和可交易收益。",'- 主结论只按预注册 ExtraTrees 与三折条件判定。即使某辅助模型表现更好，也只是提出下一项冻结方案的线索；同一历史数据已解封，不做后验替换。','- 当前数据没有历史盘口/主动成交方向字段；不包含费用、点差、滑点、停牌/涨跌停执行、T+1 或组合回撤。生产模型文件保持不变。','']
 (OUT/'report.md').write_text('\n'.join(lines),encoding='utf-8')
if __name__=='__main__': raise SystemExit(main())
