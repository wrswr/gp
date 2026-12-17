"""Isolated tests for chart-only rank evidence. All ledger rows are synthetic."""
from contextlib import contextmanager
import sqlite3
import pytest
from webui.services import chart_rank_evidence as svc

DAY="2020-12-14"
CUT="2020-12-14T18:00:00+08:00"
GEN="2020-12-14T17:00:00+08:00"
RECV="2020-12-14T16:00:00+08:00"
SHA="a"*64
OBS="2020-12-14T16:30:00+08:00"
RAW_REF={"batch_id":"raw0", "source":"fixture", "trade_date":DAY,
         "received_at":RECV, "payload_sha256":"b"*64,
         "verification":"same_day_raw_price_anchor_match"}

@pytest.fixture
def ledger(monkeypatch):
    conn=sqlite3.connect(":memory:")
    conn.row_factory=sqlite3.Row
    conn.execute("""CREATE TABLE forward_prediction_ledger (
        code TEXT,signal_date TEXT,model_id TEXT,model_version TEXT,generated_at TEXT,
        anchor_close REAL,raw_score REAL,rank_percentile REAL,input_batch_id TEXT,
        input_received_at TEXT,input_adjustment_contract_id TEXT,
        input_adjustment_anchor_date TEXT,input_payload_sha256 TEXT,
        input_anchor_ref_json TEXT,risk_flags_json TEXT,observation_cutoff_at TEXT,
        pool_snapshot_id TEXT,pool_member_count INTEGER)""")
    @contextmanager
    def ro():
        yield conn
    monkeypatch.setattr(svc,"readonly_conn",ro)
    monkeypatch.setattr(svc,"_calendar_open_status",lambda c,d: True)
    monkeypatch.setattr(svc,"_load_latest_verified_qfq",lambda *a,**k: (
        {"600171":[{"date":DAY,"close":22.29}]},
        {"600171":{"batch_id":"b0","payload_sha256":SHA,"adjustment_anchor_date":DAY,
                    "adjustment_contract_id":"c0","received_at":RECV,"anchor_ref":RAW_REF}}))
    def populate(n=5):
        import json
        from analysis.forward_ledger import _pool_snapshot_digest
        conn.execute("DELETE FROM forward_prediction_ledger")
        codes = ["600171" if i==0 else str(600200+i) for i in range(n)]
        members = [{"code":code,"batch_id":"b"+str(i),"received_at":RECV,
                    "adjustment_contract_id":"c"+str(i),"adjustment_anchor_date":DAY,
                    "payload_sha256":SHA,"anchor_ref":RAW_REF} for i,code in enumerate(codes)]
        pool = _pool_snapshot_digest(DAY, OBS, members)
        for i in range(n):
            conn.execute("INSERT INTO forward_prediction_ledger VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (codes[i],DAY,svc.M1_MODEL_ID,svc.M1_MODEL_VERSION,
                 GEN,22.29,float(i),round(100*(i+.5)/n,2),"b"+str(i),RECV,"c"+str(i),DAY,SHA,
                 json.dumps(RAW_REF),json.dumps({"chg_3d_pct":1,"vol_20d_pct":2,"liquidity_ok":True}),OBS,pool,n))
    populate()
    yield conn,populate
    conn.close()

def read():
    return svc.read_chart_m1_rank("600171",DAY,CUT,"b0",SHA)

def test_valid_and_ties(ledger):
    c,_=ledger
    assert read()["rank_percentile"]==10
    c.execute("UPDATE forward_prediction_ledger SET raw_score=0,rank_percentile=20 WHERE raw_score=1 OR code='600171'")
    assert read()["status"]=="available"

@pytest.mark.parametrize("n",[2,4])
def test_partial_cohort(ledger,n):
    ledger[1](n)
    assert read()["reason"]=="cohort_unverified"

@pytest.mark.parametrize("sql,reason",[
    ("UPDATE forward_prediction_ledger SET rank_percentile=99 WHERE code='600171'","cohort_percentile_mismatch"),
    ("UPDATE forward_prediction_ledger SET input_received_at='2020-12-14T17:01:00+08:00' WHERE code='600171'","cohort_lineage_incomplete"),
    ("UPDATE forward_prediction_ledger SET generated_at='2020-12-14T17:10:00+08:00' WHERE code='600171'","cohort_generation_unverified"),
    ("UPDATE forward_prediction_ledger SET generated_at='2020-12-14T14:00:00+08:00'","cohort_generation_unverified"),
    ("UPDATE forward_prediction_ledger SET input_payload_sha256='bad' WHERE code='600171'","cohort_lineage_incomplete"),
    ("UPDATE forward_prediction_ledger SET anchor_close=23.22 WHERE code='600171'","rank_input_mismatch"),
    ("UPDATE forward_prediction_ledger SET input_batch_id='different' WHERE code='600171'","cohort_pool_digest_mismatch"),
    ("UPDATE forward_prediction_ledger SET signal_date='2020-12-11' WHERE code='600171'","cohort_unverified"),
])
def test_bad_evidence(ledger,sql,reason):
    ledger[0].execute(sql)
    assert read()["reason"]==reason

def test_duplicate_member(ledger):
    c,_=ledger
    c.execute("INSERT INTO forward_prediction_ledger SELECT * FROM forward_prediction_ledger WHERE code='600171'")
    assert read()["status"]=="unavailable"


def test_legacy_schema_blocks_without_migration(ledger):
    c,_=ledger
    c.execute("DROP TABLE forward_prediction_ledger")
    c.execute("CREATE TABLE forward_prediction_ledger (code TEXT, signal_date TEXT)")
    assert read()["reason"]=="ledger_lineage_schema_unavailable"


@pytest.mark.parametrize("value,status", [
    (None,"missing"), ('{}',"partial"), ('not-json',"invalid"),
    ('{"chg_3d_pct":NaN,"vol_20d_pct":2,"liquidity_ok":true}',"invalid"),
    ('{"chg_3d_pct":1,"vol_20d_pct":-1,"liquidity_ok":true}',"invalid"),
    ('{"chg_3d_pct":true,"vol_20d_pct":2,"liquidity_ok":"false"}',"invalid"),
    ('{"chg_3d_pct":1,"vol_20d_pct":2,"liquidity_ok":false}',"recorded_only"),
])
def test_risk_features_do_not_invalidate_rank(ledger, value, status):
    ledger[0].execute("UPDATE forward_prediction_ledger SET risk_flags_json=? WHERE code='600171'", (value,))
    result = read()
    assert result["status"] == "available" and result["rank_percentile"] == 10
    assert result["recorded_risk_features"]["status"] == status
    assert result["full_risk_evidence_status"] == "not_frozen_in_ledger"


def test_rank_without_risk_column_and_raw_anchor_mismatch(ledger):
    conn, _ = ledger
    conn.execute("ALTER TABLE forward_prediction_ledger DROP COLUMN risk_flags_json")
    assert read()["status"] == "available"
    conn.execute("UPDATE forward_prediction_ledger SET input_anchor_ref_json='{}' WHERE code='600171'")
    assert read()["reason"] == "cohort_anchor_evidence_invalid"


def test_profile_reuses_original_distribution():
    from analysis.chip_distribution import compute_chip_distribution
    bars=[{"open":20+i*.01,"high":20.2+i*.01,"low":19.8+i*.01,
           "close":20.05+i*.01,"volume":100+i} for i in range(120)]
    normal=compute_chip_distribution(bars)
    detailed=compute_chip_distribution(bars,include_profile=True)
    profile=detailed.pop("profile")
    assert detailed==normal
    assert len(profile)==60
    assert sum(b["weight"] for b in profile)==pytest.approx(1)
    peak=max(profile,key=lambda b:b["weight"])["price"]
    assert peak==pytest.approx(normal["peak_price"],abs=.0001)
