import json,pathlib,hashlib
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
root=pathlib.Path("/prices/data/csi300/constituents")
calendar_path=pathlib.Path("/calendar.csv")
fore=json.loads(pathlib.Path("/forecasts.json").read_text(encoding="utf-8"))
rows=fore["rows"]
cal=pd.read_csv(calendar_path)
calendar=sorted(pd.to_datetime(cal["date"],errors="coerce").dropna().dt.strftime("%Y-%m-%d").unique())
cidx={d:i for i,d in enumerate(calendar)}
allbars={}
files=sorted(root.glob("*/prices_daily.csv"))
price_dates=[]; source_rows=0; duplicate_keys=0; bad_quality=0
for f in files:
    d=pd.read_csv(f,usecols=["date","symbol","close","normalized_adj_close","has_ohlcv","quality_flag"])
    source_rows+=len(d)
    d["date"]=pd.to_datetime(d["date"],errors="coerce").dt.strftime("%Y-%m-%d")
    duplicate_keys+=int(d.duplicated(["date","symbol"]).sum())
    bad_quality+=int((~d["has_ohlcv"].fillna(False).astype(bool) | d["quality_flag"].notna()).sum())
    for rec in d.itertuples(index=False):
        if rec.date and rec.symbol:
            allbars[(str(rec.symbol),str(rec.date))]={"close":float(rec.close) if pd.notna(rec.close) else None,"adj":float(rec.normalized_adj_close) if pd.notna(rec.normalized_adj_close) else None,"ok":bool(rec.has_ohlcv) and pd.isna(rec.quality_flag)}
            price_dates.append(str(rec.date))
unique_dates=sorted(set(price_dates))
symbols={sym for sym,_ in allbars}
def instrument_symbol(s):
    ticker,exchange=s.split(".")
    return exchange+ticker
# Audit PIT availability, maturity and derive a full-universe one-session label.
requested=len(rows); asof_present=0; missing_asof=0; raw_score=[]; adj_score=[]
horizon_counts={str(h):{"requested":requested,"matured_raw":0,"matured_adjusted":0,"missing_security_price":0,"missing_calendar":0} for h in (1,2,3)}
scored=[]
for r in rows:
    sym=instrument_symbol(r["instrument"]); day=r["date"]; bar=allbars.get((sym,day))
    if bar and bar["ok"] and bar["close"] and bar["adj"]:
        asof_present+=1
    else:
        missing_asof+=1
    if day not in cidx: 
        for h in (1,2,3): horizon_counts[str(h)]["missing_calendar"]+=1
        continue
    for h in (1,2,3):
        j=cidx[day]+h
        if j>=len(calendar):
            horizon_counts[str(h)]["missing_calendar"]+=1; continue
        target=calendar[j]
        future=allbars.get((sym,target))
        if not future or not future["ok"]:
            horizon_counts[str(h)]["missing_security_price"]+=1; continue
        if not bar or not bar["ok"]:
            horizon_counts[str(h)]["missing_security_price"]+=1; continue
        raw_ret=future["close"]/bar["close"]-1 if bar["close"] else None
        adj_ret=future["adj"]/bar["adj"]-1 if bar["adj"] else None
        if raw_ret is not None: horizon_counts[str(h)]["matured_raw"]+=1
        if adj_ret is not None: horizon_counts[str(h)]["matured_adjusted"]+=1
        if h==1 and raw_ret is not None and adj_ret is not None:
            scored.append({"date":day,"symbol":sym,"instrument":r["instrument"],"raw_return":raw_ret,"adj_return":adj_ret,"qlib_prediction_z":float(r["qlib_prediction_z"]),"lumo_b1_prediction_z":float(r["lumo_b1_prediction_z"]),"stored_actual_z":float(r["actual_z"])})
# Rebuild the one-session cross-sectional standardized label from all source members per forecast date.
dates=sorted({x["date"] for x in rows})
recon={}
for day in dates:
    if day not in cidx or cidx[day]+1>=len(calendar): continue
    next_day=calendar[cidx[day]+1]
    vals=[]
    for sym in symbols:
        a=allbars.get((sym,day)); b=allbars.get((sym,next_day))
        if a and b and a["ok"] and b["ok"] and a["adj"] and b["adj"]:
            vals.append((sym,b["adj"]/a["adj"]-1))
    if len(vals)<2: continue
    arr=np.asarray([v for _,v in vals],dtype=float); mu=float(arr.mean()); sd=float(arr.std(ddof=0))
    arr1=float(arr.std(ddof=1))
    for sym,v in vals:
        recon[(day,sym)]={"z_pop":(v-mu)/sd if sd else 0.0,"z_sample":(v-mu)/arr1 if arr1 else 0.0,"universe_n":len(vals)}
matched=[(x,recon.get((x["date"],x["symbol"]))) for x in scored]
matched=[(x,y) for x,y in matched if y]
def err(key):
    dif=np.asarray([y[key]-x["stored_actual_z"] for x,y in matched],dtype=float)
    return {"n":int(len(dif)),"mae":float(np.mean(np.abs(dif))) if len(dif) else None,"max_abs":float(np.max(np.abs(dif))) if len(dif) else None}
def model_stats(pred_key,label_key):
    per=[]
    for day in dates:
        subset=[(x,recon.get((x["date"],x["symbol"]))) for x in scored if x["date"]==day]
        subset=[(x,y) for x,y in subset if y]
        if len(subset)>=10:
            p=np.asarray([x[pred_key] for x,y in subset]); y=np.asarray([y[label_key] for x,y in subset])
            per.append({"date":day,"n":len(p),"spearman":float(pd.Series(p).corr(pd.Series(y),method="spearman")),"directional_accuracy":float(np.mean(np.sign(p)==np.sign(y)))})
    return {"date_count":len(per),"mean_daily_spearman":float(np.mean([x["spearman"] for x in per])) if per else None,"mean_daily_directional_accuracy":float(np.mean([x["directional_accuracy"] for x in per])) if per else None,"per_date":per}
report={"schema":"c6-f4-pit-data-reconciliation-v1","status":"exploratory_dataset_reconciliation_not_formal_acceptance","source":{"repository":"https://github.com/AndyLongest/HistoricalIndexPrices","commit":"bdb5c01084b314a94edfad155547d9373d0d8191","manifest_sha256":"2f9434c263e14a522c83dee094ba8d4708052fb528502efc5bca6ec4b75dfd0f","calendar_file":"data/csi300/index_prices_daily.csv","price_file_count":len(files),"source_rows":source_rows,"unique_symbols":len(symbols),"duplicate_symbol_date_keys":duplicate_keys,"bad_quality_rows_in_source":bad_quality,"calendar_dates":len(calendar),"calendar_first":calendar[0],"calendar_last":calendar[-1],"price_min_date":min(unique_dates),"price_max_date":max(unique_dates)},"input":{"forecast_file_sha256":hashlib.sha256(pathlib.Path("/forecasts.json").read_bytes()).hexdigest(),"requested_rows":requested,"unique_instruments":len({r["instrument"] for r in rows}),"dates":dates},"pit":{"asof_present":asof_present,"missing_asof":missing_asof,"by_horizon":horizon_counts},"label_reproduction":{"rows_with_q1_reconstructed_label":len(matched),"population_zscore_vs_stored_actual_z":err("z_pop"),"sample_zscore_vs_stored_actual_z":err("z_sample")},"q1_forecast_rank_metrics_vs_reconstructed_adjusted_return":{"qlib":model_stats("qlib_prediction_z","z_pop"),"lumo_p3_b1":model_stats("lumo_b1_prediction_z","z_pop")},"limits":["Source README says CSI300 prices were reconstructed by reversing Qlib normalized fields; this is not independent corporate-action lineage.","Historical membership intervals are reconstructed by the repository, not an official CSI index history feed; use only as internal exploratory evidence.","Forecasts are retrospective model/service replays, not contemporaneously archived Lumo daily forecasts.","Only January 2024 and a one-session Qlib model are in the prediction input; horizons 2/3 report label availability only, not forecast accuracy.","The repository has no declared license in GitHub repository metadata; do not productize or redistribute without rights review."]}
out=pathlib.Path("/out/csv_pit_reconciliation.json")
out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print("PIT_CSV_RECONCILIATION_OK",json.dumps({"file_count":len(files),"source_rows":source_rows,"requested":requested,"asof_present":asof_present,"horizons":horizon_counts,"label_reproduction":report["label_reproduction"],"qlib_mean_ic":report["q1_forecast_rank_metrics_vs_reconstructed_adjusted_return"]["qlib"]["mean_daily_spearman"],"lumo_mean_ic":report["q1_forecast_rank_metrics_vs_reconstructed_adjusted_return"]["lumo_p3_b1"]["mean_daily_spearman"]},sort_keys=True))
