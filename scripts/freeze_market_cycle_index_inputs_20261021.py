"""Freeze two-index OHLC input rows for the preregistered cycle audit."""
import hashlib, json, sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime/research/market_cycle_index_audit_20261021"
PREREG_PATH = OUT / "preregistration.json"
DB = ROOT / "runtime/data/lumo_data.sqlite"
prereg = json.loads(PREREG_PATH.read_text(encoding="utf-8"))
assert prereg["status"] == "preregistered_before_outcome_scoring" and prereg["scored"] is False
code_path = ROOT / "analysis/market_regime.py"
code_hash = hashlib.sha256(code_path.read_bytes()).hexdigest().upper()
assert code_hash == prereg["rule"]["implementation_sha256"], "Regime code changed after preregistration"
uri = DB.resolve().as_uri() + "?mode=ro"
conn = sqlite3.connect(uri, uri=True, timeout=5)
conn.execute("BEGIN")
rows = conn.execute("""SELECT ts_code, trade_date, open, high, low, close, pre_close, pct_chg
                      FROM market_daily WHERE ts_code IN ('000300.SH','000852.SH')
                      ORDER BY trade_date, ts_code""").fetchall()
conn.close()
frame = pd.DataFrame(rows, columns=["ts_code","trade_date","open","high","low","close","pre_close","pct_chg"])
assert len(frame) > 0 and frame["ts_code"].nunique() == 2
assert not frame.duplicated(["ts_code","trade_date"]).any(), "Duplicate index-date key"
for col in ("open","high","low","close"):
    frame[col] = pd.to_numeric(frame[col], errors="coerce")
assert frame[["open","high","low","close"]].notna().all().all()
assert (frame[["open","high","low","close"]] > 0).all().all()
assert (frame["high"] >= frame[["open","close","low"]].max(axis=1)).all()
assert (frame["low"] <= frame[["open","close","high"]].min(axis=1)).all()
date_sets = {code: set(group["trade_date"]) for code, group in frame.groupby("ts_code")}
assert date_sets["000300.SH"] == date_sets["000852.SH"], "Index calendars differ"
OUT.mkdir(parents=True, exist_ok=True)
data_path = OUT / "frozen_index_ohlc.csv"
frame.to_csv(data_path, index=False, lineterminator="\n")
sha = hashlib.sha256(data_path.read_bytes()).hexdigest().upper()
db_sha = hashlib.sha256(DB.read_bytes()).hexdigest().upper()
manifest = {"study_id": prereg["study_id"], "frozen_at": _cn_now().astimezone().isoformat(timespec="seconds"),
            "source_database": str(DB), "database_sha256_at_freeze": db_sha,
            "registered_database_sha256": prereg["data"]["database_sha256_at_registration"],
            "selected_table": "market_daily", "indices": sorted(frame["ts_code"].unique().tolist()),
            "rows": len(frame), "rows_per_index": frame.groupby("ts_code").size().to_dict(),
            "date_count": int(frame["trade_date"].nunique()), "date_range": [str(frame.trade_date.min()), str(frame.trade_date.max())],
            "ohlc_integrity": "passed", "unique_index_date_keys": True,
            "file": data_path.name, "file_sha256": sha, "regime_code_sha256": code_hash,
            "outcome_scoring_performed": False}
(OUT / "frozen_input_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(manifest, ensure_ascii=False, indent=2))
