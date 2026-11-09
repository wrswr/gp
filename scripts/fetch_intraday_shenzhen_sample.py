"""Resume a reproducible Shenzhen main-board sample without altering annual evidence."""
from __future__ import annotations

import concurrent.futures
import json
import multiprocessing
import random
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import backtest_intraday_universe_year as collector

OUT = ROOT / "runtime/research/intraday_calibration_v2"


def init_worker() -> None:
    socket.setdefaulttimeout(30)
    collector.RUN_DIR = OUT
    collector._init_worker("2025-10-20", "2026-10-19")


def main() -> None:
    universe = json.loads((collector.RUN_DIR / "universe.json").read_text(encoding="utf-8-sig"))
    rows = [row for row in universe if row["code"].startswith("sz.") and row.get("ipo_date", "") < "2025-10-20"]
    random.Random(20261020).shuffle(rows)
    rows = rows[:160]
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "shenzhen_download_manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"seed": 20261020, "sample": rows, "results": {}}
    pending = [row for row in rows if manifest["results"].get(row["code"], {}).get("status") != "ok"]
    # Explicit batches avoid Python 3.11's max_tasks_per_child pool hang when
    # both workers retire while queued futures are still pending.
    for start in range(0, len(pending), 16):
        with concurrent.futures.ProcessPoolExecutor(max_workers=2, initializer=init_worker) as pool:
            futures = {pool.submit(collector._fetch_one, row): row for row in pending[start:start+16]}
            for future in concurrent.futures.as_completed(futures):
                row = futures[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = {"code": row["code"], "status": "error", "error": str(exc)}
                manifest["results"][row["code"]] = result
                collector._atomic_json(path, manifest)
                count = len(manifest["results"])
                if count % 10 == 0 or result["status"] != "ok":
                    print(f"downloaded {count}/{len(rows)}; last={row['code']} {result['status']}", flush=True)
    print("COMPLETE", sum(row["status"] == "ok" for row in manifest["results"].values()), flush=True)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
