"""Minimal 1-table forward shadow prediction ledger (B0 + M1.0 3-factor baseline).

Design principles (Lumo Trade v2.0):
- Single SQLite table `forward_prediction_ledger` (no 5-table warehouse bloat).
- Strictly append-only & idempotent on `(signal_date, code, model_id, model_version)`:
  re-running on the same day NEVER overwrites an existing forward prediction.
- Pure verified local QFQ daily bars (`baostock-qfq-reconciled-v1`): zero external
  network calls, zero dependency on flaky Eastmoney 502 or paid moneyflow APIs.
- Records predictions BEFORE risk filtering alongside compact risk flags and
  objective market breadth/regime state (`bull` / `neutral` / `bear`).
- Backfills `Y1 (C_{t+3}/C_t - 1)`, `Y2 (C_{exit}/O_{t+1} - 1)`, `Y3_25bps`,
  `Y3_40bps`, `MAE`, `MFE`, `exit_delay_days`, and `pool_excess` only after
  target bars mature. One-word limit-down / zero-volume exits defer rather than drop.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_DB_PATH = "/data/user/data/lumo_data.sqlite"
B0_MODEL_ID = "B0"
B0_MODEL_VERSION = "b0-zero-v1"
M1_MODEL_ID = "M1_3f"
M1_MODEL_VERSION = "m1-3f-mom20_5-lowvol20-vr5_20-v1"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS forward_prediction_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_date TEXT NOT NULL,
    code TEXT NOT NULL,
    model_id TEXT NOT NULL,
    model_version TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    anchor_close REAL NOT NULL,
    raw_score REAL,
    rank_percentile REAL,
    top10_flag INTEGER NOT NULL DEFAULT 0,
    market_regime TEXT NOT NULL DEFAULT 'unknown',
    market_above_ma20_pct REAL,
    risk_flags_json TEXT,
    input_batch_id TEXT,
    input_received_at TEXT,
    input_adjustment_contract_id TEXT,
    input_adjustment_anchor_date TEXT,
    input_payload_sha256 TEXT,
    input_anchor_ref_json TEXT,
    outcome_batch_id TEXT,
    outcome_received_at TEXT,
    outcome_adjustment_contract_id TEXT,
    outcome_payload_sha256 TEXT,
    outcome_anchor_ref_json TEXT,
    fill_status TEXT NOT NULL DEFAULT 'pending',
    entry_date TEXT,
    entry_price REAL,
    exit_date TEXT,
    exit_price REAL,
    exit_delay_days INTEGER,
    y1_close_3d REAL,
    y2_gross REAL,
    y3_25bps REAL,
    y3_40bps REAL,
    mae_3d REAL,
    mfe_3d REAL,
    pool_excess REAL,
    matured_at TEXT,
    UNIQUE(signal_date, code, model_id, model_version)
);
CREATE INDEX IF NOT EXISTS idx_fpl_signal_model
    ON forward_prediction_ledger (signal_date, model_id);
CREATE INDEX IF NOT EXISTS idx_fpl_fill_status
    ON forward_prediction_ledger (fill_status, signal_date);
"""


def _connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


_SCHEMA_INITIALIZED: set[str] = set()


def ensure_ledger_schema(db_path: str | Path = DEFAULT_DB_PATH) -> None:
    key = str(Path(db_path).resolve())
    if key in _SCHEMA_INITIALIZED:
        return
    conn = _connect(db_path)
    try:
        conn.executescript(_SCHEMA_SQL)
        existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(forward_prediction_ledger)")}
        for column, ddl in (
            ("input_batch_id", "TEXT"),
            ("input_received_at", "TEXT"),
            ("input_adjustment_contract_id", "TEXT"),
            ("input_adjustment_anchor_date", "TEXT"),
            ("input_payload_sha256", "TEXT"),
            ("input_anchor_ref_json", "TEXT"),
            ("outcome_batch_id", "TEXT"),
            ("outcome_received_at", "TEXT"),
            ("outcome_adjustment_contract_id", "TEXT"),
            ("outcome_payload_sha256", "TEXT"),
            ("outcome_anchor_ref_json", "TEXT"),
        ):
            if column not in existing:
                conn.execute(f"ALTER TABLE forward_prediction_ledger ADD COLUMN {column} {ddl}")
        conn.commit()
        _SCHEMA_INITIALIZED.add(key)
    finally:
        conn.close()


def _rank(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda x: x[1])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def _aware_utc(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _local_day(value: Any) -> str | None:
    parsed = _aware_utc(value)
    return parsed.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() if parsed else None


def _calendar_open_status(conn: sqlite3.Connection, day: str) -> bool | None:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trade_calendar'"
    ).fetchone()
    if not exists:
        return None
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(trade_calendar)")}
    if not {"cal_date", "is_open"}.issubset(columns):
        return None
    compact = str(day).replace("-", "")
    row = conn.execute(
        "SELECT is_open FROM trade_calendar WHERE replace(cal_date, '-', '') IN (?, ?) LIMIT 1",
        (compact, str(day)),
    ).fetchone()
    return bool(row[0]) if row else None


def _valid_sha256(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _verified_qfq_contract(row: sqlite3.Row) -> tuple[dict[str, Any], str] | None:
    try:
        contract = json.loads(str(row["adjustment_contract_json"] or "{}"))
    except (TypeError, ValueError):
        return None
    if not isinstance(contract, dict):
        return None
    params = contract.get("parameters") if isinstance(contract.get("parameters"), dict) else {}
    anchor = str(params.get("adjustment_anchor_date") or "")[:10]
    if (contract.get("adjustment_mode") != "qfq"
            or contract.get("basis_reference_status") != "known"
            or not anchor
            or contract.get("basis_reference") != f"front_adjusted_as_of_{anchor}"
            or params.get("included_completed_session") != anchor
            or params.get("frequency") != "1d"):
        return None
    source = str(row["source"] or "").strip().lower()
    version = str(row["provider_contract_version"] or "").strip()
    if (source == "baostock" and version == "baostock-qfq-reconciled-v1"
            and contract.get("provider") == "baostock"
            and params.get("verification") == "baostock-qfq-reconciled-v1"
            and params.get("adjustflag") == "2"
            and params.get("amount_unit") == "CNY"
            and params.get("volume_unit") == "shares"):
        return contract, anchor
    if (source == "tencent"
            and contract.get("provider") == "tencent_ifzq_qfqday_range"
            and version in {
                "tencent-ifzq-qfqday-range-anchored-v1",
                "tencent-ifzq-qfqday-range-reconciled-v1",
                "tencent-qfq-range-same-day-raw-anchor-v1",
            }
            and params.get("verification") == "tencent-qfq-range-same-day-raw-anchor-v1"
            and params.get("fq") == "qfq"
            and params.get("current_review_only") is True
            and params.get("raw_anchor_price_match") is True
            and params.get("raw_anchor_trade_date") == anchor
            and params.get("raw_anchor_source_id") in {"sina", "tushare", "baostock"}):
        turnover_source = str(params.get("raw_turnover_source_id") or "").lower()
        turnover_contracts = {
            "baostock": ("baostock_daily_raw", "baostock-daily-raw-v1"),
            "sohu": ("sohu_daily_raw", "sohu-hisHq-daily-raw-v1"),
            "tushare": ("tushare_daily_raw", "tushare-daily-raw-v1"),
        }
        turnover_expected = turnover_contracts.get(turnover_source)
        turnover_ok = bool(
            turnover_expected
            and params.get("volume_source") == turnover_expected[0]
            and params.get("amount_source") == turnover_expected[0]
            and params.get("raw_turnover_provider_contract_version") == turnover_expected[1]
            and str(params.get("raw_turnover_observed_end") or "")[:10] == anchor
            and int(params.get("raw_turnover_row_count") or 0) > 0
            and _valid_sha256(params.get("raw_turnover_payload_sha256"))
        )
        if turnover_ok:
            return contract, anchor
    return None


def _raw_anchor_reference(
    conn: sqlite3.Connection,
    *,
    code: str,
    day: str,
    qfq_bar: sqlite3.Row,
    contract: dict[str, Any],
    cutoff: datetime,
) -> dict[str, Any] | None:
    params = contract.get("parameters") if isinstance(contract.get("parameters"), dict) else {}
    explicit_batch = str(params.get("raw_anchor_batch_id") or "").strip()
    explicit_source = str(params.get("raw_anchor_source_id") or "").strip().lower()
    sql = """
        SELECT b.batch_id,b.source,b.received_at,b.payload_sha256,
               b.adjustment_contract_json,o.open,o.high,o.low,o.close,o.volume
        FROM ohlcv_observation_batch b
        JOIN ohlcv_observation_bar o ON o.batch_id=b.batch_id
        WHERE b.code=? AND b.frequency='1d' AND b.fetch_status='success'
          AND b.adjustment_contract_status='known'
          AND b.persist_status IN ('persisted','raw_only')
          AND json_extract(b.adjustment_contract_json,'$.adjustment_mode')='raw'
          AND json_extract(b.adjustment_contract_json,'$.basis_reference_status')='known'
          AND json_extract(b.adjustment_contract_json,'$.basis_reference')='unadjusted'
          AND substr(o.ts,1,10)=?
    """
    values: list[Any] = [code, day]
    if explicit_batch:
        sql += " AND b.batch_id=?"
        values.append(explicit_batch)
    elif explicit_source:
        sql += " AND lower(b.source)=?"
        values.append(explicit_source)
    sql += " ORDER BY b.received_at DESC,b.batch_id DESC LIMIT 20"
    rows = conn.execute(sql, values).fetchall()
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
    from data_store.daily_market_data_service import _rights_source

    for row in rows:
        received = _aware_utc(row["received_at"])
        if received is None or received > cutoff or not _valid_sha256(row["payload_sha256"]):
            continue
        try:
            raw_contract = json.loads(str(row["adjustment_contract_json"] or "{}"))
            source = str(row["source"] or "").lower()
            require_source_rights(_rights_source(source), "ohlcv", "current_review", frequency="1d")
        except (TypeError, ValueError, SourceRightsBlocked):
            continue
        if not isinstance(raw_contract, dict):
            continue
        try:
            price_matches = all(
                qfq_bar[field] is not None and row[field] is not None
                and math.isfinite(float(qfq_bar[field])) and math.isfinite(float(row[field]))
                and math.isclose(float(qfq_bar[field]), float(row[field]), rel_tol=0, abs_tol=0.001)
                for field in ("open", "high", "low", "close")
            )
            volume_matches = (
                qfq_bar["volume"] is not None and row["volume"] is not None
                and math.isfinite(float(qfq_bar["volume"])) and math.isfinite(float(row["volume"]))
                and abs(float(qfq_bar["volume"]) - float(row["volume"])) <= 100.01
            )
        except (TypeError, ValueError, OverflowError):
            continue
        if price_matches and volume_matches:
            return {
                "batch_id": str(row["batch_id"]), "source": source,
                "received_at": str(row["received_at"]),
                "payload_sha256": str(row["payload_sha256"]),
                "trade_date": day,
                "verification": "same_day_raw_price_anchor_match",
            }
    return None


def _load_latest_verified_qfq(
    conn: sqlite3.Connection,
    min_bars: int = 25,
    codes_filter: set[str] | None = None,
    tail_calendar_days: int | None = None,
    observation_cutoff_at: str | None = None,
    max_bar_date: str | None = None,
    return_refs: bool = False,
) -> dict[str, list[dict[str, Any]]] | tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Read one source/anchor batch per code under the exact PIT cutoff.

    ``raw_only`` means the immutable observation was not merged into canonical
    OHLCV; it is admitted here only after its QFQ contract, payload hash, unit
    declaration, receive time and same-day raw anchor all validate.
    """
    cutoff = _aware_utc(observation_cutoff_at) if observation_cutoff_at else None
    if observation_cutoff_at and cutoff is None:
        return ({}, {}) if return_refs else {}
    where = [
        "dataset='ohlcv'", "frequency='1d'", "fetch_status='success'",
        "persist_status IN ('persisted','raw_only')",
        "adjustment_contract_status='known'",
        "row_count >= ?",
        "json_extract(adjustment_contract_json,'$.adjustment_mode')='qfq'",
    ]
    params: list[Any] = [min_bars]
    if codes_filter:
        codes = sorted(str(code) for code in codes_filter)
        where.append(f"code IN ({','.join('?' for _ in codes)})")
        params.extend(codes)
    rows = conn.execute(
        f"""SELECT code,batch_id,source,provider_contract_version,received_at,
                   observed_start,observed_end,row_count,payload_sha256,
                   adjustment_contract_id,adjustment_contract_json
            FROM ohlcv_observation_batch WHERE {' AND '.join(where)}
            ORDER BY received_at DESC,batch_id DESC""",
        params,
    ).fetchall()
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
    from data_store.daily_market_data_service import _rights_source
    selected: dict[str, tuple[Any, dict[str, Any], datetime]] = {}
    for row in rows:
        code = str(row["code"])
        if code in selected:
            continue
        received = _aware_utc(row["received_at"])
        if received is None or (cutoff and received > cutoff):
            continue
        try:
            row_count = int(row["row_count"])
        except (TypeError, ValueError, OverflowError):
            continue
        if row_count < min_bars or not _valid_sha256(row["payload_sha256"]):
            continue
        observed_end = str(row["observed_end"] or "")[:10]
        if not observed_end or (max_bar_date and observed_end > str(max_bar_date)[:10]):
            continue
        verified = _verified_qfq_contract(row)
        if verified is None:
            continue
        contract, anchor = verified
        if observed_end != anchor or (max_bar_date and anchor > str(max_bar_date)[:10]):
            continue
        try:
            require_source_rights(_rights_source(str(row["source"])), "ohlcv", "current_review", frequency="1d")
        except SourceRightsBlocked:
            continue
        selected[code] = (row, contract, received)

    series: dict[str, list[dict[str, Any]]] = {}
    refs: dict[str, dict[str, Any]] = {}
    from datetime import date, timedelta
    for code, (header, contract, received) in selected.items():
        anchor = str((contract.get("parameters") or {}).get("adjustment_anchor_date") or "")[:10]
        bar_rows = conn.execute(
            """SELECT ts,open,high,low,close,volume,amount
                 FROM ohlcv_observation_bar WHERE batch_id=? ORDER BY ts""",
            (header["batch_id"],),
        ).fetchall()
        if len(bar_rows) != int(header["row_count"]):
            continue
        if not bar_rows or str(bar_rows[-1]["ts"])[:10] != anchor:
            continue
        if max_bar_date and any(str(bar["ts"])[:10] > str(max_bar_date)[:10] for bar in bar_rows):
            continue
        parsed_bars: list[dict[str, Any]] = []
        valid = True
        for bar in bar_rows:
            try:
                values = {key: float(bar[key]) for key in ("open", "high", "low", "close", "volume", "amount")}
            except (TypeError, ValueError, OverflowError):
                valid = False
                break
            if (not all(math.isfinite(value) for value in values.values())
                    or min(values[key] for key in ("open", "high", "low", "close")) <= 0
                    or values["volume"] < 0 or values["amount"] < 0
                    or values["low"] > min(values["open"], values["close"])
                    or values["high"] < max(values["open"], values["close"])):
                valid = False
                break
            day = str(bar["ts"])[:10]
            if max_bar_date and day > str(max_bar_date)[:10]:
                valid = False
                break
            parsed_bars.append({"date": day, **values})
        if not valid or len(parsed_bars) < min_bars:
            continue
        if tail_calendar_days is not None:
            tail_end = str(max_bar_date or _local_day(observation_cutoff_at) or anchor)[:10]
            try:
                lower_day = (date.fromisoformat(tail_end) - timedelta(days=tail_calendar_days)).isoformat()
            except ValueError:
                lower_day = None
            if lower_day:
                parsed_bars = [bar for bar in parsed_bars if bar["date"] >= lower_day]
        if len(parsed_bars) < min_bars:
            continue
        # Recompute the immutable batch digest from its persisted rows before
        # admitting the batch. This catches a changed/corrupt observation set.
        try:
            import pandas as pd
            from data_store.data_coverage_repo import payload_sha256
            # Hash the complete source batch, not the optional rolling tail.
            all_rows = [
                {
                    "timestamps": str(b["ts"])[:10],
                    **{key: float(b[key]) for key in ("open", "high", "low", "close", "volume", "amount")},
                }
                for b in bar_rows
            ]
            full_frame = pd.DataFrame(all_rows)
            digest = payload_sha256(full_frame)
        except Exception:
            continue
        if digest != str(header["payload_sha256"] or "").lower():
            continue
        # The selected QFQ batch must match a raw, unadjusted observation on
        # its own anchor date. This is validation only; the price series stays
        # wholly within this single QFQ batch.
        qfq_anchor_bar = next((b for b in bar_rows if str(b["ts"])[:10] == anchor), None)
        if qfq_anchor_bar is None:
            continue
        raw_ref = _raw_anchor_reference(
            conn, code=code, day=anchor, qfq_bar=qfq_anchor_bar,
            contract=contract, cutoff=cutoff or received,
        )
        if raw_ref is None:
            continue
        batch_id = str(header["batch_id"])
        series[code] = parsed_bars
        refs[code] = {
            "batch_id": batch_id,
            "source": str(header["source"]),
            "provider_contract_version": str(header["provider_contract_version"]),
            "received_at": str(header["received_at"]),
            "adjustment_contract_id": str(header["adjustment_contract_id"]),
            "adjustment_anchor_date": anchor,
            "payload_sha256": str(header["payload_sha256"]),
            "anchor_ref": raw_ref,
        }
    return (series, refs) if return_refs else series


def _assess_pool_market_regime(items: list[dict[str, Any]]) -> tuple[str, float]:
    """Objective pool-level market regime from MA20 breadth & 5d equal-weight return."""
    if not items:
        return "unknown", 0.0
    above_ma20 = sum(1 for it in items if it["close"] > it["ma20"])
    breadth_pct = round(100.0 * above_ma20 / len(items), 1)
    mean_ret_5d = sum(it["ret_5d"] for it in items) / len(items)
    if breadth_pct >= 60.0 and mean_ret_5d >= 0.005:
        return "bull", breadth_pct
    if breadth_pct <= 40.0 and mean_ret_5d <= -0.005:
        return "bear", breadth_pct
    return "neutral", breadth_pct


def record_forward_snapshot(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    signal_date: str | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Compute B0 + M1_3f on the latest common verified date and append idempotently."""
    ensure_ledger_schema(db_path)
    generated_at = now_iso or datetime.now(timezone.utc).isoformat()
    generated_dt = _aware_utc(generated_at)
    if generated_dt is None:
        return {"ok": False, "reason": "invalid_or_naive_generated_at", "inserted": 0}
    run_day = _local_day(generated_at)
    if not run_day:
        return {"ok": False, "reason": "invalid_generated_at", "inserted": 0}
    requested_signal_day = str(signal_date or run_day)[:10]
    if requested_signal_day != run_day:
        return {
            "ok": False, "reason": "retrospective_signal_date_not_allowed",
            "signal_date": requested_signal_day, "generated_local_date": run_day,
            "inserted": 0,
        }

    # Step 1: Read & compute entirely outside write transaction
    conn = _connect(db_path)
    try:
        calendar_status = _calendar_open_status(conn, requested_signal_day)
        if calendar_status is not True:
            return {
                "ok": False,
                "reason": "official_trade_calendar_missing" if calendar_status is None else "signal_date_not_open_session",
                "signal_date": requested_signal_day,
                "inserted": 0,
            }
        series, source_refs = _load_latest_verified_qfq(
            conn,
            min_bars=25,
            tail_calendar_days=90,
            observation_cutoff_at=generated_at,
            max_bar_date=requested_signal_day,
            return_refs=True,
        )
    finally:
        conn.close()

    if not series:
        return {"ok": False, "reason": "no_verified_qfq_series", "inserted": 0}

    # Determine target signal_date (default: latest date with >= 10 stocks)
    signal_date = requested_signal_day

    features: list[dict[str, Any]] = []
    for code, bars in series.items():
        # Find exact index of signal_date
        idx = None
        for i in range(len(bars) - 1, -1, -1):
            if bars[i]["date"] == signal_date:
                idx = i
                break
        ref = source_refs.get(code) or {}
        if idx is None or idx < 21:
            continue
        if str(ref.get("adjustment_anchor_date") or "") != signal_date:
            continue
        sl = bars[: idx + 1]
        closes = [b["close"] for b in sl]
        vols = [b["volume"] for b in sl]
        c = closes[-1]
        if c <= 0 or closes[-21] <= 0 or closes[-6] <= 0:
            continue
        mom_20_5 = closes[-6] / closes[-21] - 1.0
        ret_5d = c / closes[-6] - 1.0
        ma20 = sum(closes[-20:]) / 20.0
        rets_20 = [closes[k] / closes[k - 1] - 1.0 for k in range(len(closes) - 20, len(closes))]
        m_r = sum(rets_20) / 20.0
        vol_20d = math.sqrt(sum((r - m_r) ** 2 for r in rets_20) / 19.0)
        vol_ratio = (sum(vols[-5:]) / 5.0) / max(sum(vols[-20:]) / 20.0, 1e-6)
        avg_amt_20 = sum(sl[k]["amount"] for k in range(len(sl) - 20, len(sl))) / 20.0
        chg_3d = c / closes[-4] - 1.0

        features.append({
            "code": code,
            "source_ref": ref,
            "close": c,
            "ma20": ma20,
            "ret_5d": ret_5d,
            "mom_20_5": mom_20_5,
            "neg_vol_20d": -vol_20d,
            "vol_ratio": vol_ratio,
            "risk_flags": {
                "chg_3d_pct": round(chg_3d * 100.0, 2),
                "vol_20d_pct": round(vol_20d * 100.0, 2),
                "liquidity_ok": avg_amt_20 >= 5e7,
            },
        })

    if len(features) < 5:
        return {"ok": False, "reason": f"insufficient_cross_section:{len(features)}", "inserted": 0}

    market_regime, breadth_pct = _assess_pool_market_regime(features)
    n_f = len(features)
    for col in ("mom_20_5", "neg_vol_20d", "vol_ratio"):
        rk = _rank([f[col] for f in features])
        for f, rv in zip(features, rk):
            f[f"z_{col}"] = 2.0 * ((rv - 0.5) / n_f) - 1.0

    for f in features:
        f["m1_3f_score"] = round((f["z_mom_20_5"] + f["z_neg_vol_20d"] + f["z_vol_ratio"]) / 3.0, 6)

    score_ranks = _rank([f["m1_3f_score"] for f in features])
    for f, rv in zip(features, score_ranks):
        f["rank_pct"] = round(100.0 * (rv - 0.5) / n_f, 2)

    ordered_codes = {f["code"] for f in sorted(features, key=lambda x: x["m1_3f_score"], reverse=True)[:10]}

    rows_to_insert: list[tuple[Any, ...]] = []
    for f in features:
        rf_json = json.dumps(f["risk_flags"], ensure_ascii=False, separators=(",", ":"))
        # 1) B0 row
        rows_to_insert.append((
            signal_date, f["code"], B0_MODEL_ID, B0_MODEL_VERSION, generated_at,
            round(f["close"], 4), 0.0, None, 0,
            market_regime, breadth_pct, rf_json,
            f["source_ref"].get("batch_id"), f["source_ref"].get("received_at"),
            f["source_ref"].get("adjustment_contract_id"), f["source_ref"].get("adjustment_anchor_date"),
            f["source_ref"].get("payload_sha256"),
            json.dumps(f["source_ref"].get("anchor_ref") or {}, sort_keys=True, separators=(",", ":")),
        ))
        # 2) M1_3f row
        rows_to_insert.append((
            signal_date, f["code"], M1_MODEL_ID, M1_MODEL_VERSION, generated_at,
            round(f["close"], 4), f["m1_3f_score"], f["rank_pct"],
            1 if f["code"] in ordered_codes else 0,
            market_regime, breadth_pct, rf_json,
            f["source_ref"].get("batch_id"), f["source_ref"].get("received_at"),
            f["source_ref"].get("adjustment_contract_id"), f["source_ref"].get("adjustment_anchor_date"),
            f["source_ref"].get("payload_sha256"),
            json.dumps(f["source_ref"].get("anchor_ref") or {}, sort_keys=True, separators=(",", ":")),
        ))

    # Step 2: Single short write transaction (INSERT OR IGNORE -> append-only idempotent)
    conn = _connect(db_path)
    try:
        before = conn.total_changes
        conn.executemany(
            """
            INSERT OR IGNORE INTO forward_prediction_ledger (
                signal_date, code, model_id, model_version, generated_at,
                anchor_close, raw_score, rank_percentile, top10_flag,
                market_regime, market_above_ma20_pct, risk_flags_json,
                input_batch_id, input_received_at, input_adjustment_contract_id,
                input_adjustment_anchor_date, input_payload_sha256, input_anchor_ref_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        conn.commit()
        inserted = conn.total_changes - before
    finally:
        conn.close()

    return {
        "ok": True,
        "signal_date": signal_date,
        "stock_count": n_f,
        "market_regime": market_regime,
        "market_above_ma20_pct": breadth_pct,
        "attempted": len(rows_to_insert),
        "inserted": inserted,
    }


def backfill_matured_outcomes(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Backfill Y1/Y2/Y3_25bps/Y3_40bps/MAE/MFE/pool_excess for matured pending rows."""
    ensure_ledger_schema(db_path)
    matured_at = now_iso or datetime.now(timezone.utc).isoformat()
    matured_dt = _aware_utc(matured_at)
    matured_day = _local_day(matured_at)
    if matured_dt is None or matured_day is None:
        return {"ok": False, "reason": "invalid_or_naive_maturity_cutoff", "checked": 0, "matured": 0}

    conn = _connect(db_path)
    try:
        pending = conn.execute(
            """
            SELECT id, signal_date, code, model_id, anchor_close,
                   generated_at, input_batch_id, input_received_at,
                   input_payload_sha256
            FROM forward_prediction_ledger
            WHERE fill_status = 'pending'
            ORDER BY signal_date, code
            """
        ).fetchall()
        if not pending:
            return {"ok": True, "checked": 0, "matured": 0}
        eligible_pending = []
        unverified_input = 0
        for row in pending:
            generated = _aware_utc(row["generated_at"])
            received = _aware_utc(row["input_received_at"])
            if (not row["input_batch_id"] or not row["input_payload_sha256"]
                    or generated is None or received is None
                    or received > generated or generated >= matured_dt
                    or str(row["signal_date"]) > matured_day):
                unverified_input += 1
                continue
            eligible_pending.append(row)
        if not eligible_pending:
            return {
                "ok": True, "checked": len(pending), "matured": 0,
                "skipped_unverifiable_input": unverified_input,
            }
        pending_codes = {str(r["code"]) for r in eligible_pending}
        series, outcome_refs = _load_latest_verified_qfq(
            conn, min_bars=10, codes_filter=pending_codes, tail_calendar_days=60,
            observation_cutoff_at=matured_at, max_bar_date=matured_day, return_refs=True,
        )
    finally:
        conn.close()

    updates: list[tuple[Any, ...]] = []
    y2_by_date_code: dict[tuple[str, str], float] = {}
    dates_touched: set[str] = set()

    unresolved = 0
    for row in eligible_pending:
        code = str(row["code"])
        sig_date = str(row["signal_date"])
        bars = series.get(code)
        if not bars:
            unresolved += 1
            continue
        outcome_ref = outcome_refs.get(code) or {}
        t_idx = None
        for i, b in enumerate(bars):
            if b["date"] == sig_date:
                t_idx = i
                break
        if t_idx is None or t_idx + 3 >= len(bars):
            unresolved += 1
            continue

        prev_close = bars[t_idx]["close"]
        entry_bar = bars[t_idx + 1]
        if prev_close <= 0 or entry_bar["open"] <= 0:
            unresolved += 1
            continue

        if entry_bar["volume"] <= 0:
            updates.append((
                "skipped_zero_vol", entry_bar["date"], None, None, None, 0,
                None, None, None, None, None, None, matured_at,
                outcome_ref.get("batch_id"), outcome_ref.get("received_at"),
                outcome_ref.get("payload_sha256"), row["id"],
            ))
            continue

        open_ret = entry_bar["open"] / prev_close - 1.0
        is_one_word = abs(entry_bar["high"] - entry_bar["low"]) <= max(1e-4 * entry_bar["close"], 1e-6)
        if is_one_word and open_ret >= 0.095:
            updates.append((
                "skipped_limit_up", entry_bar["date"], None, None, None, 0,
                None, None, None, None, None, None, matured_at,
                outcome_ref.get("batch_id"), outcome_ref.get("received_at"),
                outcome_ref.get("payload_sha256"), row["id"],
            ))
            continue

        # Exit on T+3 or defer if one-word limit-down / zero-volume (never drop)
        exit_idx = t_idx + 3
        delay = 0
        while exit_idx < len(bars):
            eb = bars[exit_idx]
            eb_prev = bars[exit_idx - 1]["close"]
            eb_ret = (eb["close"] / eb_prev - 1.0) if eb_prev > 0 else 0.0
            eb_one_word = abs(eb["high"] - eb["low"]) <= max(1e-4 * eb["close"], 1e-6)
            if eb["volume"] > 0 and not (eb_one_word and eb_ret <= -0.095):
                break
            exit_idx += 1
            delay += 1

        if exit_idx >= len(bars):
            unresolved += 1
            continue  # Still waiting for exit bar

        entry_p = entry_bar["open"]
        exit_bar = bars[exit_idx]
        exit_p = exit_bar["close"]
        y1 = round(bars[t_idx + 3]["close"] / prev_close - 1.0, 6)
        y2 = round(exit_p / entry_p - 1.0, 6)
        y3_25 = round(y2 - 0.0025, 6)
        y3_40 = round(y2 - 0.0040, 6)
        mae = round(min(bars[k]["low"] for k in range(t_idx + 1, exit_idx + 1)) / entry_p - 1.0, 6)
        mfe = round(max(bars[k]["high"] for k in range(t_idx + 1, exit_idx + 1)) / entry_p - 1.0, 6)

        y2_by_date_code[(sig_date, code)] = y2
        dates_touched.add(sig_date)
        updates.append((
            "filled", entry_bar["date"], round(entry_p, 4), exit_bar["date"], round(exit_p, 4),
            delay, y1, y2, y3_25, y3_40, mae, mfe, matured_at,
            outcome_ref.get("batch_id"), outcome_ref.get("received_at"),
            outcome_ref.get("payload_sha256"), row["id"],
        ))

    if not updates:
        return {
            "ok": True, "checked": len(pending), "matured": 0,
            "skipped_unverifiable_input": unverified_input,
            "unresolved_pending": unresolved,
        }

    conn = _connect(db_path)
    try:
        conn.executemany(
            """
            UPDATE forward_prediction_ledger
            SET fill_status = ?, entry_date = ?, entry_price = ?, exit_date = ?, exit_price = ?,
                exit_delay_days = ?, y1_close_3d = ?, y2_gross = ?, y3_25bps = ?, y3_40bps = ?,
                mae_3d = ?, mfe_3d = ?, matured_at = ?, outcome_batch_id = ?,
                outcome_received_at = ?, outcome_payload_sha256 = ?
            WHERE id = ? AND fill_status = 'pending'
            """,
            updates,
        )
        # Recompute same-day equal-weight pool_excess for touched signal_dates
        for d in dates_touched:
            row_mean = conn.execute(
                """
                SELECT AVG(y2_gross) AS avg_y2
                FROM (
                    SELECT DISTINCT code, y2_gross
                    FROM forward_prediction_ledger
                    WHERE signal_date = ? AND fill_status = 'filled' AND y2_gross IS NOT NULL
                )
                """,
                (d,),
            ).fetchone()
            if row_mean and row_mean["avg_y2"] is not None:
                avg_y2 = float(row_mean["avg_y2"])
                conn.execute(
                    """
                    UPDATE forward_prediction_ledger
                    SET pool_excess = ROUND(y2_gross - ?, 6)
                    WHERE signal_date = ? AND fill_status = 'filled' AND y2_gross IS NOT NULL
                    """,
                    (avg_y2, d),
                )
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True, "checked": len(pending), "matured": len(updates),
        "skipped_unverifiable_input": unverified_input,
        "unresolved_pending": unresolved,
    }


def get_ledger_summary(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Read-only summary of the forward shadow ledger for UI & diagnostics."""
    ensure_ledger_schema(db_path)
    conn = _connect(db_path)
    try:
        overview = conn.execute(
            """
            SELECT
                COUNT(DISTINCT signal_date) AS signal_days,
                COUNT(*) AS total_rows,
                SUM(CASE WHEN fill_status = 'pending' THEN 1 ELSE 0 END) AS pending_rows,
                SUM(CASE WHEN fill_status = 'filled' THEN 1 ELSE 0 END) AS filled_rows,
                MAX(signal_date) AS latest_signal_date
            FROM forward_prediction_ledger
            """
        ).fetchone()

        latest_date = overview["latest_signal_date"] if overview else None
        latest_regime = "unknown"
        latest_breadth = None
        latest_top10: list[dict[str, Any]] = []

        if latest_date:
            reg_row = conn.execute(
                """
                SELECT market_regime, market_above_ma20_pct
                FROM forward_prediction_ledger
                WHERE signal_date = ?
                LIMIT 1
                """,
                (latest_date,),
            ).fetchone()
            if reg_row:
                latest_regime = str(reg_row["market_regime"] or "unknown")
                latest_breadth = reg_row["market_above_ma20_pct"]

            from analysis.mine_sweeper import get_blacklist_map, resolve_stock_names
            bl_map = get_blacklist_map(db_path)
            top_rows = conn.execute(
                """
                SELECT code, anchor_close, raw_score, rank_percentile, fill_status, y2_gross, y3_25bps, mae_3d
                FROM forward_prediction_ledger
                WHERE signal_date = ? AND model_id = ? AND top10_flag = 1
                ORDER BY raw_score DESC
                LIMIT 10
                """,
                (latest_date, M1_MODEL_ID),
            ).fetchall()
            name_map = resolve_stock_names([str(r["code"]) for r in top_rows], db_path=db_path)
            latest_top10 = [
                {
                    "code": str(r["code"]),
                    "name": name_map.get(str(r["code"]), ""),
                    "anchor_close": r["anchor_close"],
                    "raw_score": r["raw_score"],
                    "rank_percentile": r["rank_percentile"],
                    "fill_status": str(r["fill_status"]),
                    "y2_gross_pct": round(float(r["y2_gross"]) * 100.0, 2) if r["y2_gross"] is not None else None,
                    "y3_25bps_pct": round(float(r["y3_25bps"]) * 100.0, 2) if r["y3_25bps"] is not None else None,
                    "mae_3d_pct": round(float(r["mae_3d"]) * 100.0, 2) if r["mae_3d"] is not None else None,
                }
                for r in top_rows
                if str(r["code"]) not in bl_map
            ]

        m1_top10 = conn.execute(
            """
            SELECT
                COUNT(*) AS n,
                AVG(y2_gross) AS avg_y2,
                AVG(y3_25bps) AS avg_y3_25,
                AVG(y3_40bps) AS avg_y3_40,
                AVG(pool_excess) AS avg_excess,
                AVG(mae_3d) AS avg_mae
            FROM forward_prediction_ledger
            WHERE model_id = ? AND top10_flag = 1 AND fill_status = 'filled'
            """,
            (M1_MODEL_ID,),
        ).fetchone()

        b0_all = conn.execute(
            """
            SELECT
                COUNT(*) AS n,
                AVG(ABS(y1_close_3d)) AS mae_y1,
                AVG(y2_gross) AS avg_y2,
                AVG(mae_3d) AS avg_mae
            FROM forward_prediction_ledger
            WHERE model_id = ? AND fill_status = 'filled'
            """,
            (B0_MODEL_ID,),
        ).fetchone()
    finally:
        conn.close()

    regime_label_map = {
        "bull": "偏强（可积极跟踪）",
        "neutral": "震荡（精选结构）",
        "bear": "偏弱（防守/控仓）",
        "unknown": "未知",
    }
    return {
        "schema_version": "forward-ledger-v1",
        "promotion_status": "shadow_only_not_admitted",
        "disclaimer": "前瞻影子账本仅用于跟踪 B0 与 M1.0(3因子) 真实到期收益，未解锁正式推荐准入。",
        "signal_days": int(overview["signal_days"] or 0) if overview else 0,
        "total_rows": int(overview["total_rows"] or 0) if overview else 0,
        "pending_rows": int(overview["pending_rows"] or 0) if overview else 0,
        "filled_rows": int(overview["filled_rows"] or 0) if overview else 0,
        "latest_signal_date": latest_date,
        "market_regime": latest_regime,
        "market_regime_label": regime_label_map.get(latest_regime, "未知"),
        "market_above_ma20_pct": latest_breadth,
        "m1_top10_matured": {
            "n": int(m1_top10["n"] or 0) if m1_top10 else 0,
            "mean_y2_pct": round(float(m1_top10["avg_y2"]) * 100.0, 3) if m1_top10 and m1_top10["avg_y2"] is not None else None,
            "mean_y3_25bps_pct": round(float(m1_top10["avg_y3_25"]) * 100.0, 3) if m1_top10 and m1_top10["avg_y3_25"] is not None else None,
            "mean_y3_40bps_pct": round(float(m1_top10["avg_y3_40"]) * 100.0, 3) if m1_top10 and m1_top10["avg_y3_40"] is not None else None,
            "pool_excess_pct": round(float(m1_top10["avg_excess"]) * 100.0, 3) if m1_top10 and m1_top10["avg_excess"] is not None else None,
            "mean_mae_pct": round(float(m1_top10["avg_mae"]) * 100.0, 3) if m1_top10 and m1_top10["avg_mae"] is not None else None,
        },
        "b0_matured": {
            "n": int(b0_all["n"] or 0) if b0_all else 0,
            "mae_y1_pct": round(float(b0_all["mae_y1"]) * 100.0, 3) if b0_all and b0_all["mae_y1"] is not None else None,
            "mean_y2_pct": round(float(b0_all["avg_y2"]) * 100.0, 3) if b0_all and b0_all["avg_y2"] is not None else None,
            "mean_mae_pct": round(float(b0_all["avg_mae"]) * 100.0, 3) if b0_all and b0_all["avg_mae"] is not None else None,
        },
        "latest_top10": latest_top10,
    }


def _normalize_code_list(raw_codes: Any) -> list[str]:
    import re
    if isinstance(raw_codes, str):
        tokens = re.split(r"[\s,;，；]+", raw_codes.strip())
    elif isinstance(raw_codes, (list, tuple)):
        tokens = [str(x).strip() for x in raw_codes]
    else:
        tokens = []
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        digits = "".join(ch for ch in tok if ch.isdigit())
        if len(digits) == 6 and digits not in seen:
            seen.add(digits)
            out.append(digits)
    return out


def _compute_rsi14_simple(closes: list[float]) -> float:
    if len(closes) < 15:
        return 50.0
    gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(len(closes) - 14, len(closes))]
    losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(len(closes) - 14, len(closes))]
    ag = sum(gains) / 14.0
    al = sum(losses) / 14.0
    if al <= 1e-12:
        return 100.0 if ag > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + ag / al)


def evaluate_holding_rebalance(
    raw_codes: Any,
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    as_of_date: str | None = None,
    observation_cutoff_at: str | None = None,
) -> dict[str, Any]:
    """Evaluate holdings under the empirically validated Hold-Until-Unsuitable rule:
    Hold until ANY of 3 triggers fires:
      1) fade_blocked (退潮高风险)
      2) risk_score >= 75 (高规则风险)
      3) M1.0 rank_percentile < 50% (排名跌出前 50%)
    """
    from analysis.chip_distribution import compute_chip_distribution
    from analysis.factors.daily_structure import compute_daily_structure_factors
    from analysis.price_action_assessment import assess_daily_price_action
    from analysis.short_heat_assessment import assess_short_heat
    import pandas as pd

    ensure_ledger_schema(db_path)
    codes = _normalize_code_list(raw_codes)
    if not codes:
        return {
            "ok": True,
            "rule_contract": "hold-until-unsuitable-v1 (risk>=75 | shared_short_heat | same_day_m1_rank<50%)",
            "items": [],
            "hold_count": 0,
            "rebalance_count": 0,
            "missing_count": 0,
        }

    conn = _connect(db_path)
    try:
        cutoff_at = observation_cutoff_at or datetime.now(timezone.utc).isoformat()
        cutoff_dt = _aware_utc(cutoff_at)
        if cutoff_dt is None:
            return {
                "ok": False, "reason": "invalid_or_naive_observation_cutoff",
                "items": [], "hold_count": 0, "rebalance_count": 0,
                "missing_count": len(codes),
            }
        series, source_refs = _load_latest_verified_qfq(
            conn, min_bars=25, codes_filter=set(codes),
            observation_cutoff_at=cutoff_at, max_bar_date=as_of_date,
            return_refs=True,
        )
        target_day = str(as_of_date)[:10] if as_of_date else None
        if not target_day:
            latest_days = [bars[-1]["date"] for bars in series.values() if bars]
            target_day = min(latest_days) if latest_days else None
        if target_day:
            series = {
                code: [bar for bar in bars if bar["date"] <= target_day]
                for code, bars in series.items()
            }
            series = {
                code: bars if bars and bars[-1]["date"] == target_day else []
                for code, bars in series.items()
            }
        # Rank evidence is meaningful only for the same version and target-day
        # cohort. Never reuse a later or per-stock latest percentile.
        latest_ranks: dict[str, dict[str, Any]] = {}
        placeholders = ",".join("?" for _ in codes)
        rank_rows = []
        if target_day:
            rank_rows = conn.execute(
                f"""
                SELECT code, signal_date, raw_score, rank_percentile, generated_at
                FROM forward_prediction_ledger
                WHERE model_id = ? AND model_version = ? AND signal_date = ?
                  AND code IN ({placeholders})
                """,
                [M1_MODEL_ID, M1_MODEL_VERSION, target_day, *codes],
            ).fetchall()
        for r in rank_rows:
            rank_generated = _aware_utc(r["generated_at"])
            if rank_generated is None or rank_generated > cutoff_dt:
                continue
            latest_ranks[str(r["code"])] = {
                "signal_date": str(r["signal_date"]),
                "raw_score": r["raw_score"],
                "rank_percentile": float(r["rank_percentile"]) if r["rank_percentile"] is not None else None,
            }
    finally:
        conn.close()

    from analysis.mine_sweeper import evaluate_stock_mines, resolve_stock_names
    name_map = resolve_stock_names(codes, db_path=db_path)

    items: list[dict[str, Any]] = []
    for code in codes:
        stock_name = name_map.get(code, "")
        bars = series.get(code)
        if not bars or len(bars) < 25:
            items.append({
                "code": code,
                "name": stock_name,
                "action": "missing_data",
                "action_label": "数据待补",
                "tone": "warn",
                "as_of": None,
                "latest_close": None,
                "risk_score": None,
                "fade_blocked": None,
                "m1_rank_pct": latest_ranks.get(code, {}).get("rank_percentile"),
                "triggers": ["截止时点前缺少同目标日已核验前复权日线"],
            })
            continue

        sl = bars[-130:]
        closes = [b["close"] for b in sl]
        c = closes[-1]
        as_of = sl[-1]["date"]
        chg_3d = (c / closes[-4] - 1.0) * 100.0
        chg_5d = (c / closes[-6] - 1.0) * 100.0
        rsi = _compute_rsi14_simple(closes)
        streak = 0
        for k in range(len(closes) - 1, 0, -1):
            if closes[k] > closes[k - 1]:
                streak += 1
            else:
                break
        chase = (
            (40 if chg_3d >= 12 else 20 if chg_3d >= 7 else 0)
            + (30 if chg_5d >= 15 else 15 if chg_5d >= 10 else 0)
            + (25 if rsi >= 75 else 0)
        )
        pa = assess_daily_price_action(pd.DataFrame(sl[-20:]))
        pa_latest = (pa.get("latest") or {}) if isinstance(pa, dict) else {}
        struct = compute_daily_structure_factors(sl[-65:])
        svals = (struct.get("values") or {}) if isinstance(struct, dict) else {}
        cyq = compute_chip_distribution(sl[-125:])
        chg_1d = (c / closes[-2] - 1.0) * 100.0 if len(closes) >= 2 and closes[-2] > 0 else None
        shared_heat = assess_short_heat({
            "price_changes": {"change_1d": chg_1d, "change_3d": chg_3d},
            "details": {
                "momentum": {
                    "change_5d": chg_5d,
                    "consecutive_up_days": streak,
                    "close_strength": pa_latest.get("close_position"),
                    "upper_shadow_ratio": pa_latest.get("upper_shadow_ratio"),
                    "price_action": pa,
                },
                "technical": {
                    "rsi": rsi,
                    "volume_ratio": pa_latest.get("volume_ratio"),
                },
                "structure_factors": svals,
                "chip_distribution": cyq,
            },
        })
        struct_fade = (
            svals.get("resistance_low_vol_stall") is True
            or svals.get("top_structure_state") in ("left_passivation", "structure_confirmed")
        )
        chip_fade = bool(cyq.get("available") and cyq.get("distribution_fade_risk"))
        fade_blocked = bool(shared_heat.get("block_recommendation"))
        pa_adj = float(shared_heat.get("price_action_risk_adjustment") or 0.0)

        risk = 30.0
        if rsi >= 80:
            risk += 30.0
        elif rsi >= 70:
            risk += 15.0
        if chase >= 80:
            risk += 20.0
        elif chase >= 50:
            risk += 10.0
        if chg_3d >= 20:
            risk += 15.0
        elif chg_3d >= 12:
            risk += 8.0
        if streak >= 2:
            risk += 10.0
        if fade_blocked:
            risk += 18.0
        risk += min(15.0, pa_adj + (5.0 if struct_fade else 0.0) + (8.0 if chip_fade else 0.0))
        risk = round(max(0.0, min(100.0, risk)), 1)

        rank_info = latest_ranks.get(code) or {}
        m1_rank = rank_info.get("rank_percentile")

        source_ref = source_refs.get(code) or {}
        mine_bars = [{
            **bar,
            "_source_batch_id": source_ref.get("batch_id"),
            "_source_received_at": source_ref.get("received_at"),
            "_source_payload_sha256": source_ref.get("payload_sha256"),
            "_source_adjustment_contract_id": source_ref.get("adjustment_contract_id"),
        } for bar in sl[-20:]]
        mine = evaluate_stock_mines(
            code, bars=mine_bars, name=stock_name, db_path=db_path,
            as_of_date=target_day, observation_cutoff_at=cutoff_at,
        )

        triggers: list[str] = []
        if mine["blocked"]:
            triggers.extend(mine["blocked_reasons"])
        if fade_blocked:
            triggers.append("触发退潮高风险")
        if risk >= 75.0:
            triggers.append(f"规则风险分 {risk:.0f} >= 75")
        if m1_rank is not None and m1_rank < 50.0:
            triggers.append(f"M1.0 分位 {m1_rank:.1f}% < 50%")

        if mine["blocked"]:
            action = "rebalance"
            action_label = "建议调出（排雷拦截）"
            tone = "danger"
        elif triggers:
            action = "rebalance"
            action_label = "建议调仓"
            tone = "danger"
        else:
            action = "hold"
            action_label = "继续持有"
            tone = "ok"

        items.append({
            "code": code,
            "name": stock_name or mine.get("name", ""),
            "action": action,
            "action_label": action_label,
            "tone": tone,
            "as_of": as_of,
            "latest_close": round(c, 2),
            "risk_score": risk,
            "fade_blocked": fade_blocked,
            "short_heat_level": shared_heat.get("level"),
            "short_heat_rule": "short-heat-assessment-v1",
            "short_heat_evidence": shared_heat.get("fade_evidence") or [],
            "m1_rank_pct": round(m1_rank, 1) if m1_rank is not None else None,
            "m1_rank_date": rank_info.get("signal_date"),
            "mine_blocked": mine["blocked"],
            "mine_severity": mine["severity"],
            "mine_reasons": mine["reasons"],
            "triggers": triggers if triggers else (
                mine["warning_reasons"] if mine["warning_reasons"]
                else ["未触发排雷、退潮、高风险(>=75)或排名掉队(<50%)，可继续持有"]
            ),
        })

    return {
        "ok": True,
        "rule_contract": "hold-until-unsuitable-v1 (risk>=75 | shared_short_heat | same_day_m1_rank<50%)",
        "items": items,
        "hold_count": sum(1 for x in items if x["action"] == "hold"),
        "rebalance_count": sum(1 for x in items if x["action"] == "rebalance"),
        "missing_count": sum(1 for x in items if x["action"] == "missing_data"),
    }
