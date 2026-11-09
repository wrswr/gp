"""Download and replay one year of 5-minute Shanghai/Shenzhen main-board bars.

The collector uses BaoStock's public historical-minute endpoint and stores one
compressed CSV per security so interrupted downloads can be resumed safely.
The replay stage is implemented separately so collection can continue while the
analysis code is built and reviewed.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import csv
import datetime as dt
import gzip
import io
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
START_DATE = "2025-10-20"
END_DATE = "2026-10-19"
RUN_ID = "mainboard_5m_20251020_20261019"
RUN_DIR = ROOT / "runtime" / "research" / RUN_ID
BAR_FIELDS = "date,time,code,open,high,low,close,volume,amount"
MAINBOARD = re.compile(r"(?:sh\.(?:600|601|603|605)|sz\.(?:000|001|002|003))\d{3}$")
PAGE_SIZE = 20000
BAOSTOCK_SOCKET_TIMEOUT_SECONDS = 180


def _configure_socket_timeout() -> None:
    """Bound BaoStock socket reads so a stalled response cannot hang a run forever."""
    import socket

    # This collector is a dedicated CLI process. Setting the default before
    # BaoStock creates its socket also bounds login and reconnect reads.
    socket.setdefaulttimeout(BAOSTOCK_SOCKET_TIMEOUT_SECONDS)


def _configure_page_size() -> None:
    # BaoStock defaults to 2,000 rows per response. One year of 5m bars is
    # about 11.6k rows, so a 20k page avoids repeated round trips.
    from baostock.common import contants
    contants.BAOSTOCK_PER_PAGE_COUNT = PAGE_SIZE


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _suppress_stdout():
    return contextlib.redirect_stdout(io.StringIO())


def _fetch_universe() -> list[dict[str, str]]:
    import baostock as bs

    _configure_socket_timeout()
    with _suppress_stdout():
        login = bs.login()
    if login.error_code != "0":
        raise RuntimeError(f"BaoStock 登录失败: {login.error_code} {login.error_msg}")
    try:
        result = bs.query_stock_basic()
        universe: list[dict[str, str]] = []
        while result.error_code == "0" and result.next():
            code, name, ipo_date, out_date, security_type, status = result.get_row_data()
            if MAINBOARD.fullmatch(code) and security_type == "1" and status == "1" and "ST" not in name.upper():
                universe.append({"code": code, "name": name, "ipo_date": ipo_date, "out_date": out_date})
        if result.error_code != "0":
            raise RuntimeError(f"BaoStock 股票列表失败: {result.error_code} {result.error_msg}")
        return sorted(universe, key=lambda row: row["code"])
    finally:
        with _suppress_stdout():
            bs.logout()


def _init_worker(start_date: str, end_date: str, run_dir: str | None = None) -> None:
    global _BS, _START_DATE, _END_DATE, RUN_DIR
    import baostock as bs

    _configure_page_size()
    _configure_socket_timeout()
    _BS = bs
    _START_DATE = start_date
    _END_DATE = end_date
    # Windows spawn starts a fresh interpreter; parent-only RUN_DIR overrides
    # are not inherited unless the destination is passed explicitly.
    if run_dir is not None:
        RUN_DIR = Path(run_dir)
    with _suppress_stdout():
        login = _BS.login()
    if login.error_code != "0":
        raise RuntimeError(f"BaoStock worker 登录失败: {login.error_code} {login.error_msg}")


def _fetch_one(row: dict[str, str]) -> dict[str, Any]:
    """Fetch one stock, retry transient errors, then atomically publish gzip CSV."""
    import baostock as bs

    code = row["code"]
    destination = RUN_DIR / "bars" / f"{code.replace('.', '_')}.csv.gz"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(destination.suffix + f".{os.getpid()}.tmp")
    last_error = ""
    for attempt in range(1, 4):
        try:
            # Keep a modest per-connection pause; the provider is shared public
            # infrastructure, so concurrency is deliberately capped at two.
            time.sleep(random.uniform(0.12, 0.28))
            result = _BS.query_history_k_data_plus(
                code, BAR_FIELDS, start_date=_START_DATE, end_date=_END_DATE,
                frequency="5", adjustflag="3",
            )
            if result.error_code != "0":
                raise RuntimeError(f"{result.error_code}: {result.error_msg}")
            count = 0
            first = last = None
            with gzip.open(temp, "wt", encoding="utf-8", newline="", compresslevel=3) as handle:
                writer = csv.writer(handle)
                writer.writerow(("date", "time", "code", "open", "high", "low", "close", "volume", "amount"))
                while result.next():
                    values = result.get_row_data()
                    writer.writerow(values)
                    count += 1
                    if first is None:
                        first = values[0] + " " + values[1]
                    last = values[0] + " " + values[1]
            if count == 0:
                raise RuntimeError("API 返回空记录")
            temp.replace(destination)
            return {"code": code, "name": row["name"], "status": "ok", "rows": count,
                    "first": first, "last": last, "file": str(destination)}
        except Exception as exc:
            last_error = str(exc)
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            if attempt < 3:
                time.sleep(attempt * 1.5 + random.random())
                # Reconnect if the data service dropped its single session.
                try:
                    with _suppress_stdout():
                        _BS.logout()
                    time.sleep(0.5)
                    with _suppress_stdout():
                        login = _BS.login()
                    if login.error_code != "0":
                        last_error = f"{last_error}; reconnect failed: {login.error_code} {login.error_msg}"
                except Exception:
                    pass
    return {"code": code, "name": row["name"], "status": "error", "rows": 0, "error": last_error}


def fetch(workers: int, limit: int = 0) -> int:
    if workers != 1:
        raise ValueError("BaoStock 官方访问规则禁止并发连接；历史数据采集必须使用 workers=1")
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    universe_path = RUN_DIR / "universe.json"
    manifest_path = RUN_DIR / "download_manifest.json"
    if universe_path.exists():
        universe = json.loads(universe_path.read_text(encoding="utf-8"))
    else:
        universe = _fetch_universe()
    # Apply the user's requested ST exclusion even to a cached universe.
    universe = [row for row in universe if "ST" not in str(row.get("name") or "").upper()]
    # Avoid rewriting a cached frozen universe when the ST filter did not alter it.
    if not universe_path.exists() or universe != json.loads(universe_path.read_text(encoding="utf-8")):
        _atomic_json(universe_path, universe)
    old = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    universe_codes = {row["code"] for row in universe}
    results: dict[str, dict[str, Any]] = {
        code: value for code, value in old.get("results", {}).items() if code in universe_codes
    }
    todo = []
    for row in universe:
        previous = results.get(row["code"], {})
        path = RUN_DIR / "bars" / f"{row['code'].replace('.', '_')}.csv.gz"
        if previous.get("status") == "ok" and path.exists() and path.stat().st_size > 32:
            continue
        todo.append(row)
    manifest = {
        "run_id": RUN_ID, "source": "BaoStock query_history_k_data_plus frequency=5 adjustflag=3",
        "start_date": START_DATE, "end_date": END_DATE,
        "universe_definition": "当前上市普通股票；沪深主板 600/601/603/605/000/001/002/003；排除科创、创业、北交所、指数及 ST/*ST 股票",
        "universe_count": len(universe), "workers": workers, "started_at": old.get("started_at", dt.datetime.now().astimezone().isoformat()),
        "results": results,
    }
    _atomic_json(manifest_path, manifest)
    if limit > 0:
        todo = todo[:limit]
    print(f"股票池 {len(universe)} 只（已排除 ST/*ST）；已完成 {len(universe)-len(todo)}；本轮待取 {len(todo)}；BaoStock 单连接串行模式", flush=True)
    if todo:
        done = 0
        def record(item: dict[str, Any]) -> None:
            nonlocal done
            results[item["code"]] = item
            done += 1
            if done % 10 == 0 or done == len(todo):
                manifest["results"] = results
                manifest["updated_at"] = dt.datetime.now().astimezone().isoformat()
                _atomic_json(manifest_path, manifest)
                ok = sum(1 for value in results.values() if value.get("status") == "ok")
                errors = len(results) - ok
                rows = sum(int(value.get("rows") or 0) for value in results.values())
                print(f"完成 {done}/{len(todo)}；成功 {ok}；失败 {errors}；累计K线 {rows:,}；最近 {item['code']} {item.get('status')} {item.get('rows', 0)}", flush=True)

        if workers > 1:
            # Defensive unreachable branch: fetch() rejects all parallel
            # connections to comply with BaoStock's published access rules.
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=workers, initializer=_init_worker,
                initargs=(START_DATE, END_DATE, str(RUN_DIR.resolve())),
            ) as pool:
                futures = {pool.submit(_fetch_one, row): row for row in todo}
                for future in concurrent.futures.as_completed(futures):
                    row = futures[future]
                    try:
                        item = future.result()
                    except Exception as exc:
                        item = {"code": row["code"], "name": row["name"], "status": "error", "rows": 0, "error": str(exc)}
                    record(item)
        else:
            import baostock as bs
            global _BS, _START_DATE, _END_DATE
            _configure_page_size()
            _configure_socket_timeout()
            _BS, _START_DATE, _END_DATE = bs, START_DATE, END_DATE
            with _suppress_stdout():
                login = bs.login()
            if login.error_code != "0":
                raise RuntimeError(f"BaoStock 登录失败: {login.error_code} {login.error_msg}")
            try:
                for row in todo:
                    try:
                        item = _fetch_one(row)
                    except Exception as exc:
                        item = {"code": row["code"], "name": row["name"], "status": "error", "rows": 0, "error": str(exc)}
                    record(item)
            finally:
                with _suppress_stdout():
                    bs.logout()
    ok_items = [item for item in results.values() if item.get("status") == "ok"]
    errors = [item for item in results.values() if item.get("status") != "ok"]
    manifest.update({
        "finished_at": dt.datetime.now().astimezone().isoformat(),
        "completed_count": len(ok_items), "error_count": len(errors),
        "total_bars": sum(int(item.get("rows") or 0) for item in ok_items),
    })
    _atomic_json(manifest_path, manifest)
    return 0 if not errors else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("fetch", "replay"))
    parser.add_argument("--workers", type=int, default=1,
                        help="BaoStock 官方规则禁止并发连接；仅支持 1 个串行 worker")
    parser.add_argument("--limit", type=int, default=0, help="Limit this fetch invocation for a small connection smoke test")
    args = parser.parse_args()
    if args.command == "fetch":
        return fetch(args.workers, limit=max(0, args.limit))
    raise NotImplementedError("replay implementation is being added while the resumable collector runs")


if __name__ == "__main__":
    raise SystemExit(main())
