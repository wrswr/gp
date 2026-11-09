import json,pathlib
import pandas as pd
root=pathlib.Path("/data")
files=sorted((root/"constituents").glob("*/prices_daily.parquet"))
rows=0; global_min=None; global_max=None; cols=None; per=[]
dupes=0
for f in files:
    d=pd.read_parquet(f)
    if "date" not in d.columns: raise SystemExit(f"date_missing:{f.name}:{list(d.columns)}")
    dates=pd.to_datetime(d["date"],errors="coerce")
    if dates.isna().any(): raise SystemExit(f"bad_dates:{f.name}")
    if d["date"].duplicated().any(): dupes+=int(d["date"].duplicated().sum())
    n=len(d); rows+=n; lo=str(dates.min().date()); hi=str(dates.max().date())
    global_min=lo if global_min is None or lo<global_min else global_min
    global_max=hi if global_max is None or hi>global_max else global_max
    cols=list(d.columns); per.append({"symbol":f.parent.name,"rows":n,"first":lo,"last":hi})
index=pd.read_parquet(root/"index_prices_daily.parquet")
idates=pd.to_datetime(index["date"],errors="coerce")
result={"schema":"c6-f4-github-pit-csi300-surface-audit-v1","data_source":"AndyLongest/HistoricalIndexPrices","constituent_parquet_files":len(files),"price_rows":rows,"first_price_date":global_min,"last_price_date":global_max,"duplicate_dates_within_security":dupes,"price_columns":cols,"index_rows":len(index),"index_first_date":str(idates.min().date()),"index_last_date":str(idates.max().date()),"membership_interpretation":"security files contain observations only during the repository's reconstructed index-membership periods; not an official CSI source feed","limits":["repository README states CSI300 prices were derived by reversing Qlib-normalized fields; independent source lineage/corporate-action verification is incomplete","not suitable as live or production market data","not a contemporaneous Lumo forecast artifact"],"sample_securities":per[:20]}
p=pathlib.Path("/out/dataset_surface_audit.json")
p.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print("PIT_DATA_SURFACE_AUDIT_OK",json.dumps({k:result[k] for k in ("constituent_parquet_files","price_rows","first_price_date","last_price_date","duplicate_dates_within_security","price_columns","index_rows")},ensure_ascii=False,sort_keys=True))
