import json,pathlib,hashlib
import numpy as np
import pandas as pd
root=pathlib.Path("/prices")
rows=json.loads(pathlib.Path("/forecasts.json").read_text(encoding="utf-8"))["rows"]
calendar=sorted(pd.to_datetime(pd.read_csv("/calendar.csv")["date"],errors="coerce").dropna().dt.strftime("%Y-%m-%d").unique())
ci={d:i for i,d in enumerate(calendar)}
bars={}; files=sorted((root/"constituents").glob("*/prices_daily.csv"))
for f in files:
 d=pd.read_csv(f,usecols=["date","symbol","close","normalized_adj_close","has_ohlcv","quality_flag"])
 d=d[d["has_ohlcv"].fillna(False).astype(bool)&d["quality_flag"].isna()]
 for r in d.itertuples(index=False):
  bars[(str(r.symbol),str(r.date))]={"close":float(r.close),"adj":float(r.normalized_adj_close)}
dates=sorted({r["date"] for r in rows})
labels={}; full_counts={}
for d in dates:
 if d not in ci or ci[d]+2>=len(calendar): continue
 t1,t2=calendar[ci[d]+1],calendar[ci[d]+2]
 pairs=[]
 for (sym,day),a in bars.items():
  if day!=t1: continue
  b=bars.get((sym,t2))
  if b and a["adj"]>0 and b["adj"]>0:
   pairs.append((sym,b["adj"]/a["adj"]-1))
 if len(pairs)<2: continue
 vals=np.asarray([v for _,v in pairs],dtype=float); mean=float(vals.mean()); sd0=float(vals.std(ddof=0)); sd1=float(vals.std(ddof=1))
 full_counts[d]=len(pairs)
 for sym,v in pairs:
  labels[(d,sym)]={"raw":v,"z0":(v-mean)/sd0 if sd0 else 0.0,"z1":(v-mean)/sd1 if sd1 else 0.0}
matched=[]
missing=0; missing_asof=0; maturity={str(h):0 for h in (1,2,3)}
for r in rows:
 ticker,exchange=r["instrument"].split("."); sym=exchange+ticker
 if (sym,r["date"]) not in bars: missing_asof+=1
 y=labels.get((r["date"],sym))
 if not y: missing+=1; continue
 i=ci[r["date"]]
 for h in (1,2,3):
  maturity[str(h)]+=int(i+h<len(calendar) and (sym,calendar[i]) in bars and (sym,calendar[i+h]) in bars)
 matched.append({"prediction":float(r["qlib_prediction_z"]),"lumo":float(r["lumo_b1_prediction_z"]),"actual_stored":float(r["actual_z"]),"actual_rebuilt":y["z0"],"actual_sample_z":y["z1"],"date":r["date"],"symbol":sym})
def errors(predkey,actualkey):
 p=np.asarray([x[predkey] for x in matched]); y=np.asarray([x[actualkey] for x in matched]); e=p-y
 mask=(p!=0)&(y!=0)
 return {"n":len(p),"mae":float(np.mean(np.abs(e))),"rmse":float(np.sqrt(np.mean(e*e))),"directional_accuracy":float(np.mean(np.sign(p[mask])==np.sign(y[mask]))),"directional_rows":int(mask.sum())}
def label_diff(key):
 e=np.asarray([x[key]-x["actual_stored"] for x in matched])
 return {"n":len(e),"mae":float(np.mean(np.abs(e))),"max_abs":float(np.max(np.abs(e)))}
def daily_ic(predkey):
 vals=[]
 for day in dates:
  d=[x for x in matched if x["date"]==day]
  if len(d)<10: continue
  p=pd.Series([x[predkey] for x in d]); y=pd.Series([x["actual_rebuilt"] for x in d])
  vals.append(float(p.corr(y,method="spearman")))
 return {"dates":len(vals),"mean_daily_spearman":float(np.mean(vals)) if vals else None,"per_date":vals}
result={"schema":"c6-f4-pit-data-reconciliation-v2","status":"exploratory_dataset_reconciliation_not_formal_acceptance","source":{"repository":"https://github.com/AndyLongest/HistoricalIndexPrices","commit":"bdb5c01084b314a94edfad155547d9373d0d8191","full_csv_manifest_sha256":"2f9434c263e14a522c83dee094ba8d4708052fb528502efc5bca6ec4b75dfd0f","constituent_price_files":len(files),"calendar_dates":len(calendar),"historical_price_rows":773160,"dates":dates,"universe_count_by_target_date":full_counts},"input":{"forecast_artifact_sha256":hashlib.sha256(pathlib.Path("/forecasts.json").read_bytes()).hexdigest(),"requested_rows":len(rows),"unique_sample_instruments":len({r["instrument"] for r in rows}),"missing_asof_price_or_membership":missing_asof},"label_contract":{"formula":"Ref($close, -2)/Ref($close, -1)-1","meaning":"one-session return from first future session close (t+1) to second future session close (t+2), not from forecast-date close to next close","mature_label_coverage":{"requested":len(rows),"reconstructed":len(matched),"missing":missing},"maturity_presence_by_close_horizon_from_forecast_date":maturity,"population_zscore_vs_frozen_label":label_diff("actual_rebuilt"),"sample_zscore_vs_frozen_label":label_diff("actual_sample_z")},"same_row_metrics_recomputed_from_frozen_label":{"qlib":errors("prediction","actual_stored"),"lumo_p3_b1":errors("lumo","actual_stored"),"zero_return_mae":float(np.mean(np.abs([x["actual_stored"] for x in matched]))),"qlib_mean_daily_rank_ic":daily_ic("prediction"),"lumo_p3_mean_daily_rank_ic":daily_ic("lumo")},"limits":["The source README says CSI300 prices are reconstructed by reversing Qlib normalized fields; adjustment and event lineage are not independently certified.","Point-in-time membership intervals are reconstructed by the repository and are not an official CSI index archive.","Forecasts are retrospective replays, not contemporaneously archived Lumo daily predictions.","Only January 2024 and a one-session Qlib label are present; 2/3-session forecast performance is not evaluated.","Repository API reports no declared repository license; do not redistribute or productize without rights review."]}
pathlib.Path("/out/csv_pit_reconciliation_v2.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print("PIT_CSV_RECONCILIATION_V2_OK",json.dumps({"files":len(files),"requested":len(rows),"missing_asof":missing_asof,"reconstructed":len(matched),"missing_labels":missing,"coverage_by_horizon":maturity,"label_reproduction":result["label_contract"]["population_zscore_vs_frozen_label"],"qlib_metrics":result["same_row_metrics_recomputed_from_frozen_label"]["qlib"],"lumo_metrics":result["same_row_metrics_recomputed_from_frozen_label"]["lumo_p3_b1"]},sort_keys=True))
