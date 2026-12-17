import csv, json, sqlite3, sys, math, datetime
from pathlib import Path
from analysis.forward_ledger import _load_latest_verified_qfq, read_verified_m1_cohort, m1_row_matches_price
from analysis.chip_distribution import compute_chip_distribution
from analysis.price_action_assessment import assess_daily_price_action
import pandas as pd
c=sqlite3.connect("file:/evidence.sqlite?mode=ro",uri=True)
c.row_factory=sqlite3.Row
c.execute("pragma query_only=on")
codes=sorted(json.loads(Path("/batch.json").read_text(encoding="utf8"))["review_evidence"])
days=[datetime.datetime.strptime(r[0],"%Y%m%d").date().isoformat() for r in c.execute(
 "select cal_date from trade_calendar where is_open=1 and cal_date between '20261201' and '20261214' order by cal_date")]
assert len(codes)==51 and len(days)==10
post,postrefs=_load_latest_verified_qfq(c,min_bars=25,codes_filter=set(codes),observation_cutoff_at="2026-12-14T23:59:59+08:00",max_bar_date="2026-12-14",return_refs=True)
headers={}
for r in c.execute("select batch_id,code,source,observed_end,received_at,adjustment_contract_status,adjustment_contract_json,persist_status,fetch_status from ohlcv_observation_batch where observed_end >= '2026-12-01' and observed_end < '2026-12-15'"):
 headers.setdefault((r["code"],str(r["observed_end"])[:10]),[]).append(dict(r))
out=Path("/out")
with (out/"replay_input.jsonl").open("w",encoding="utf8") as stream:
 for day in days:
  cut="2026-12-14T16:40:48.892895+08:00" if day=="2026-12-14" else day+"T23:59:59+08:00"
  cutdt=datetime.datetime.fromisoformat(cut)
  series,refs=_load_latest_verified_qfq(c,min_bars=25,codes_filter=set(codes),observation_cutoff_at=cut,max_bar_date=day,return_refs=True)
  cohort,rank_reason=read_verified_m1_cohort(c,day,cut)
  legacy={r["code"]:dict(r) for r in c.execute("select code,model_id,generated_at,rank_percentile,anchor_close from forward_prediction_ledger where signal_date=? and model_id='M1_3f'",(day,))}
  for code in codes:
   bars=series.get(code) or []
   if bars and bars[-1]["date"]!=day: bars=[]
   ref=refs.get(code) or {}
   row=cohort.get(code)
   rank=None
   if bars and row and m1_row_matches_price(row,ref,bars[-1]["close"],day):
    rank={"status":"available","signal_date":day,"rank_percentile":row["rank_percentile"],"pool_count":len(cohort),"pool_id":"verified-full-cohort"}
   hs=headers.get((code,day),[])
   if bars: reason="verified"
   elif not hs: reason="no_target_day_batch"
   elif all(datetime.datetime.fromisoformat(h["received_at"].replace("Z","+00:00"))>cutdt for h in hs): reason="received_after_cutoff"
   elif not any(h["adjustment_contract_status"]=="known" and h["fetch_status"]=="success" for h in hs): reason="contract_or_fetch_unverified"
   elif ref and str(ref.get("adjustment_anchor_date") or "")[:10] < day:
    reason="stale_verified_batch_no_verified_target_day"
   else: reason="target_day_contract_window_anchor_hash_or_rights_unverified"
   old=legacy.get(code)
   old_time=datetime.datetime.fromisoformat(old["generated_at"].replace("Z","+00:00")) if old else None
   legacy_valid=bool(old_time and old_time.tzinfo and old_time<=cutdt and old_time.astimezone(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()==day)
   future={b["date"]:b for b in post.get(code,[])}
   labels={}
   for h in (1,2,3):
    pos=days.index(day)+h
    target=days[pos] if pos<len(days) else None
    if not target: labels[str(h)]={"status":"not_mature_by_1214","date":None,"return":None}
    elif day not in future or target not in future: labels[str(h)]={"status":"posthoc_same_batch_missing","date":target,"return":None}
    else: labels[str(h)]={"status":"posthoc_same_qfq_batch","date":target,"return":future[target]["close"]/future[day]["close"]-1}
   evidence=None
   if bars:
    chips=compute_chip_distribution(bars[-120:],include_profile=True)
    pa=assess_daily_price_action(pd.DataFrame(bars[-120:]))
    evidence={"chips":chips if chips.get("available") else None,"price_action":pa if pa.get("available") else None}
   obj={"day":day,"code":code,"cutoff":cut,"cutoff_kind":"manifest_reference_not_job_proof" if day=="2026-12-14" else "hypothetical_end_of_day",
    "input_status":reason,"candidate_anchor_date":ref.get("adjustment_anchor_date"),
    "candidate_source":ref.get("source"),
    "target_day_observations":[{"batch_id":h["batch_id"],"source":h["source"],"received_at":h["received_at"],
      "persist_status":h["persist_status"],"fetch_status":h["fetch_status"],
      "contract_status":h["adjustment_contract_status"],
      "contract":json.loads(h["adjustment_contract_json"] or "{}")} for h in hs],
    "rank_status":"verified" if rank else (rank_reason or "rank_input_mismatch_or_missing"),
    "legacy_rank_present":bool(old),"legacy_rank_late_or_unverified":bool(old and (not legacy_valid or rank is None)),
    "input_batch":ref.get("batch_id"),"input_received_at":ref.get("received_at"),"source":ref.get("source"),
    "labels":labels,"posthoc_batch":(postrefs.get(code) or {}).get("batch_id"),
    "bars":bars[-120:],"rank":rank,"chartEvidence":evidence,"risk":None}
   stream.write(json.dumps(obj,ensure_ascii=True,allow_nan=False)+"\n")
  print("completed "+day+" verified="+str(len(series)),file=sys.stderr,flush=True)
c.close()
