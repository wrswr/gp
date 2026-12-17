from pathlib import Path
import os
import json,csv,sqlite3,subprocess,collections
base=Path(os.environ.get("LUMO_REPLAY_DIR",Path(__file__).resolve().parent))
raw=[json.loads(x) for x in (base/"replay_output/replay_input.jsonl").read_text(encoding="utf8").splitlines()]
module=Path(__file__).resolve().parent/"lumo_conditional_scenarios.js"
node="const fs=require('fs');const api=require(process.argv[1]);const rows=fs.readFileSync(process.argv[2],'utf8').trim().split('\\n').map(JSON.parse);for(const r of rows){const v=api.calculate({bars:r.bars,day:r.day,rank:r.rank,chartEvidence:r.chartEvidence,risk:r.risk});console.log(JSON.stringify({main:v.main,missing:v.missing,defense:v.defense,warnings:v.warnings||[],contributions:v.contributions.map(x=>({key:x.key,score:x.score,detail:x.detail})),conflicts:v.conflicts}));}"
proc=subprocess.run(["node","-e",node,str(module),str(base/"replay_output/replay_input.jsonl")],capture_output=True,text=True,encoding="utf8",check=True)
scenarios=[json.loads(x) for x in proc.stdout.splitlines()]
assert len(scenarios)==len(raw)==510
db=sqlite3.connect(Path(os.environ.get("LUMO_DATA_DB",r"E:/lumo-trade/runtime/data/lumo_data.sqlite")).resolve().as_uri()+"?mode=ro",uri=True)
db.row_factory=sqlite3.Row; db.execute("pragma query_only=on")
old={}
for r in db.execute("select signal_date,code,model_id,generated_at,anchor_close,raw_score,rank_percentile from forward_prediction_ledger where signal_date between '2026-12-01' and '2026-12-14'"):
 old[(r["signal_date"],r["code"],r["model_id"])]=dict(r)
db.close()
jobs=sqlite3.connect(Path(os.environ.get("LUMO_JOBS_DB",r"E:/lumo-trade/runtime/data/webui_jobs.sqlite")).resolve().as_uri()+"?mode=ro",uri=True)
jobs.execute("pragma query_only=on")
job=jobs.execute("select started_at,finished_at,params_json,result_json from webui_jobs where id=?",("10249af1edac",)).fetchone()
job_params=json.loads(job[2]); job_data=json.loads(job[3])
job_rows={r["code"]:r for r in job_data["stocks"]}
jobs.close()
def compact_observations(items):
 groups={}
 for item in items:
  c=item.get("contract") or {}
  key=tuple(str(x or "") for x in (item.get("source"),c.get("adjustment_mode"),
      c.get("basis_reference_status"),c.get("basis_reference"),item.get("contract_status"),item.get("fetch_status")))
  g=groups.setdefault(key,{"source":key[0],"adjustment_mode":key[1],"basis_reference_status":key[2],
      "basis_reference":key[3],"contract_status":key[4],"fetch_status":key[5],"count":0,
      "received_at_min":None,"received_at_max":None,"batch_examples":[]})
  g["count"]+=1
  t=item.get("received_at")
  if t:
   if not g["received_at_min"] or t<g["received_at_min"]:g["received_at_min"]=t
   if not g["received_at_max"] or t>g["received_at_max"]:g["received_at_max"]=t
  if len(g["batch_examples"])<2:g["batch_examples"].append(item.get("batch_id"))
 return list(groups.values())
rows=[]; stats=collections.defaultdict(collections.Counter)
for r,s in zip(raw,scenarios):
 day,code=r["day"],r["code"]
 jr=job_rows.get(code,{}) if day=="2026-12-14" else {}
 prov=jr.get("market_data_provenance") or {}
 obs=prov.get("latest_bar_observation") or {}
 b0=old.get((day,code,"B0"))
 m1=old.get((day,code,"M1_3f"))
 # Legacy entries without input lineage cannot be certified as prospective signals.
 row={"day":day,"code":code,"cutoff":r["cutoff"],"cutoff_kind":r["cutoff_kind"],
 "input_status":r["input_status"],"input_batch":r["input_batch"],"input_received_at":r["input_received_at"],
 "source":r["source"],"candidate_anchor_date":r.get("candidate_anchor_date"),
 "candidate_source":r.get("candidate_source"),"target_day_observations":json.dumps(compact_observations(r.get("target_day_observations",[])),ensure_ascii=False),
 "rank_status":r["rank_status"],"legacy_m1_present":bool(m1),
 "legacy_m1_generated_at":m1["generated_at"] if m1 else None,"legacy_m1_percentile":m1["rank_percentile"] if m1 else None,
 "legacy_m1_used":r["rank"] is not None,"legacy_b0_present":bool(b0),
 "legacy_b0_generated_at":b0["generated_at"] if b0 else None,
 "legacy_b0_direction_scored":False,"new_conditional_main":s["main"],
 "new_missing":"/".join(s["missing"]),
 "risk_status":"legacy_job_no_frozen_cutoff_not_used" if jr else "no_frozen_review",
 "legacy_job_id":"10249af1edac" if jr else None,"legacy_job_started_at":job[0] if jr else None,
 "legacy_job_finished_at":job[1] if jr else None,"legacy_job_risk":jr.get("risk"),
 "legacy_job_risk_band":jr.get("risk_band"),"legacy_job_risk_factors":json.dumps(jr.get("risk_factors",[]),ensure_ascii=False) if jr else None,
 "legacy_job_price_batch":obs.get("batch_id"),"legacy_job_price_received_at":obs.get("received_at"),
 "legacy_job_cutoff":job_params.get("pit_feature_cutoff_at") if jr else None,
 "defense":s["defense"],"conflicts":"/".join(s["conflicts"]),
 "contributions":json.dumps(s["contributions"],ensure_ascii=False),
 "warnings":json.dumps(s["warnings"],ensure_ascii=False),"posthoc_batch":r["posthoc_batch"]}
 for h in ("1","2","3"):
  v=r["labels"][h]; row["t"+h+"_date"]=v["date"]; row["t"+h+"_status"]=v["status"]; row["t"+h+"_return_pct"]=round(100*v["return"],4) if v["return"] is not None else None
 rows.append(row)
 st=stats[day]; st["expected"]+=1; st["input_verified"]+=r["input_status"]=="verified"
 st["rank_verified"]+=r["rank"] is not None; st["main"]+=s["main"] is not None
 st["legacy_m1"]+=bool(m1); st["legacy_b0"]+=bool(b0)
 st["legacy_m1_rejected"]+=bool(m1) and r["rank"] is None
 st["reason_"+r["input_status"]]+=1
 for h in ("1","2","3"): st["t"+h+"_"+r["labels"][h]["status"]]+=1
out=base/"replay_output"
with (out/"P0_conditional_replay_20261215.csv").open("w",encoding="utf-8-sig",newline="") as f:
 w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
(out/"replay_summary.json").write_text(json.dumps({"days":dict(stats),"focus":[r for r in rows if r["code"] in ("600171","002617","600460","600576")]},ensure_ascii=False,indent=2),encoding="utf8")
print(json.dumps(dict(stats),ensure_ascii=True))
