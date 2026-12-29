"""Minimal 1-table forward shadow prediction ledger (B0 + M1.0 3-factor baseline).

Design principles (Lumo Trade v2.0):
- Single SQLite table `forward_prediction_ledger` (no 5-table warehouse bloat).
- Strictly append-only & idempotent on `(signal_date, code, model_id, model_version)`:
  re-running on the same day NEVER overwrites an existing forward prediction.
- Verified local QFQ daily bars (BaoStock or reconciled Tencent): zero external
  network calls, zero dependency on flaky Eastmoney 502 or paid moneyflow APIs.
- Records predictions BEFORE risk filtering alongside compact risk flags and
  objective market breadth/regime state (`bull` / `neutral` / `bear`).
- Backfills `Y1 (C_{t+3}/C_t - 1)`, `Y2 (C_{exit}/O_{t+1} - 1)`, `Y3_25bps`,
  `Y3_40bps`, `MAE`, `MFE`, `exit_delay_days`, and `pool_excess` only after
  target bars mature. One-word limit-down / zero-volume exits defer rather than drop.
"""
from __future__ import annotations

import json
import hashlib
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_DB_PATH = None


def _resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser()
    from data_store.connection import db_path as shared_db_path

    return shared_db_path()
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
    observation_cutoff_at TEXT,
    pool_snapshot_id TEXT,
    pool_member_count INTEGER,
    outcome_batch_id TEXT,
    outcome_received_at TEXT,
    outcome_adjustment_contract_id TEXT,
    outcome_adjustment_anchor_date TEXT,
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


def _connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_resolve_db_path(db_path)), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


_SCHEMA_INITIALIZED: set[str] = set()


class LedgerSchemaUnavailable(RuntimeError):
    """An existing ledger needs an explicit, reviewed compatibility migration."""


def _sqlite_busy(exc: sqlite3.Error) -> bool:
    """Only transient SQLite lock/busy errors are eligible for same-batch retry."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    message = str(exc).lower()
    return any(token in message for token in ("database is locked", "database is busy", "locked", "busy"))


_LEDGER_REQUIRED_COLUMNS = {
    "input_batch_id", "input_received_at", "input_adjustment_contract_id",
    "input_adjustment_anchor_date", "input_payload_sha256", "input_anchor_ref_json",
    "outcome_batch_id", "outcome_received_at", "outcome_adjustment_contract_id",
    "outcome_adjustment_anchor_date", "outcome_payload_sha256", "outcome_anchor_ref_json",
    "observation_cutoff_at", "pool_snapshot_id", "pool_member_count",
}


def ensure_ledger_schema(db_path: str | Path | None = None) -> None:
    db_path = _resolve_db_path(db_path)
    key = str(db_path.resolve())
    conn = _connect(db_path)
    try:
        existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(forward_prediction_ledger)")}
        if existing:
            missing = sorted(_LEDGER_REQUIRED_COLUMNS - existing)
            if missing:
                raise LedgerSchemaUnavailable("ledger_lineage_schema_unavailable:" + ",".join(missing))
        else:
            # Creating a brand-new ledger is allowed on an explicit write path.
            # Existing databases are never altered implicitly; use the standalone
            # migration script after its read-only preflight.
            try:
                conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA_SQL + "\nCOMMIT;")
            except Exception:
                conn.rollback()
                raise
            created = {str(row[1]) for row in conn.execute("PRAGMA table_info(forward_prediction_ledger)")}
            if not _LEDGER_REQUIRED_COLUMNS.issubset(created):
                raise LedgerSchemaUnavailable("ledger_schema_creation_incomplete")
        _SCHEMA_INITIALIZED.add(key)
    finally:
        conn.close()


def _pool_snapshot_digest(signal_date: str, observation_cutoff_at: str, members: list[dict[str, Any]]) -> str:
    """Digest exact same-cutoff membership and each member's frozen input ref."""
    cutoff = _aware_utc(observation_cutoff_at)
    if cutoff is None:
        raise ValueError("invalid_observation_cutoff")
    material = {
        "signal_date": str(signal_date)[:10],
        "observation_cutoff_at": cutoff.isoformat(),
        "members": sorted((
            {
                "code": str(item.get("code") or ""),
                "batch_id": str(item.get("input_batch_id") or item.get("batch_id") or ""),
                "received_at": (_aware_utc(item.get("input_received_at") or item.get("received_at")).isoformat()
                                if _aware_utc(item.get("input_received_at") or item.get("received_at")) else ""),
                "adjustment_contract_id": str(item.get("input_adjustment_contract_id") or item.get("adjustment_contract_id") or ""),
                "adjustment_anchor_date": str(item.get("input_adjustment_anchor_date") or item.get("adjustment_anchor_date") or ""),
                "payload_sha256": str(item.get("input_payload_sha256") or item.get("payload_sha256") or "").lower(),
                "anchor_ref": item.get("input_anchor_ref") or item.get("anchor_ref") or {},
            }
            for item in members
        ), key=lambda row: row["code"]),
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
            and (contract.get("provider") == "tencent_ifzq_qfqday_range"
                 or (contract.get("provider") == "tencent" and contract.get("source") == "tencent"
                     and version == "tencent-qfq-range-same-day-raw-anchor-v1"
                     and _valid_sha256(params.get("provider_response_sha256"))
                     and _valid_sha256(params.get("raw_anchor_payload_sha256"))
                     and params.get("raw_anchor_batch_id")))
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
        # The range adapter converts lots to shares and thousands of CNY to CNY.
        # Its version is distinct from the legacy raw-day contract.
        if (turnover_source == "tushare" and
                params.get("raw_turnover_provider_contract_version") == "tushare-pro-daily-range-v1"):
            received = _aware_utc(params.get("raw_turnover_received_at"))
            batch_time = _aware_utc(row["received_at"])
            if (not received or not batch_time or received > batch_time
                    or params.get("volume_unit") != "shares" or params.get("amount_unit") != "CNY"
                    or params.get("raw_turnover_endpoint") != "https://api.tushare.pro/daily"
                    or params.get("raw_turnover_row_count") != row["row_count"]
                    or not _valid_sha256(params.get("raw_turnover_response_sha256"))):
                return None
            turnover_expected = ("tushare_daily_raw", "tushare-pro-daily-range-v1")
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
        SELECT b.batch_id,b.dataset,b.frequency,b.source,b.received_at,b.payload_sha256,
               b.row_count,b.observed_start,b.observed_end,b.adjustment_contract_json,
               o.open,o.high,o.low,o.close,o.volume
        FROM ohlcv_observation_batch b
        JOIN ohlcv_observation_bar o ON o.batch_id=b.batch_id
        WHERE b.code=? AND b.dataset='ohlcv' AND b.frequency='1d' AND b.fetch_status='success'
          AND b.adjustment_contract_status='known'
          AND b.persist_status IN ('persisted','raw_only')
          AND json_extract(b.adjustment_contract_json,'$.adjustment_mode')='raw'
          AND json_extract(b.adjustment_contract_json,'$.basis_reference_status')='known'
          AND json_extract(b.adjustment_contract_json,'$.basis_reference')='unadjusted'
          AND julianday(b.received_at) <= julianday(?)
          AND substr(o.ts,1,10)=?
    """
    values: list[Any] = [code, cutoff.isoformat(), day]
    if explicit_batch:
        sql += " AND b.batch_id=?"
        values.append(explicit_batch)
    elif explicit_source:
        sql += " AND lower(b.source)=?"
        values.append(explicit_source)
    sql += " ORDER BY julianday(b.received_at) DESC,b.batch_id DESC LIMIT 20"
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
            row_count = int(row["row_count"])
            require_source_rights(_rights_source(source), "ohlcv", "current_review", frequency="1d")
        except (TypeError, ValueError, OverflowError, SourceRightsBlocked):
            continue
        if not isinstance(raw_contract, dict):
            continue
        raw_params = raw_contract.get("parameters") if isinstance(raw_contract.get("parameters"), dict) else {}
        raw_trade_day = str(raw_params.get("trade_date") or "").replace("-", "")[:8]
        if raw_trade_day and raw_trade_day != day.replace("-", ""):
            continue
        if str(row["dataset"]) != "ohlcv" or str(row["frequency"]) != "1d" or row_count < 1:
            continue
        # Validate the full immutable raw batch, not just the matching row.
        # A correctly shaped SHA string is not evidence that current content
        # still matches the archived digest.
        raw_rows = conn.execute(
            """SELECT ts,open,high,low,close,volume,amount
                 FROM ohlcv_observation_bar WHERE batch_id=? ORDER BY ts""",
            (row["batch_id"],),
        ).fetchall()
        if len(raw_rows) != row_count:
            continue
        try:
            import pandas as pd
            from data_store.data_coverage_repo import payload_sha256
            full_frame = pd.DataFrame([
                {
                    "timestamps": str(raw["ts"])[:10],
                    **{key: float(raw[key]) for key in ("open", "high", "low", "close", "volume", "amount")},
                }
                for raw in raw_rows
            ])
            digest = payload_sha256(full_frame)
        except (TypeError, ValueError, OverflowError, KeyError):
            continue
        if digest != str(row["payload_sha256"] or "").lower():
            continue
        raw_first = str(raw_rows[0]["ts"])[:10]
        raw_last = str(raw_rows[-1]["ts"])[:10]
        if (str(row["observed_start"] or "")[:10] != raw_first
                or str(row["observed_end"] or "")[:10] != raw_last):
            continue
        qfq_source = str((contract.get("parameters") or {}).get("raw_anchor_source_id") or "").lower()
        if qfq_source and source != qfq_source:
            continue
        anchor_row = next((raw for raw in raw_rows if str(raw["ts"])[:10] == day), None)
        if anchor_row is None:
            continue
        try:
            price_matches = all(
                qfq_bar[field] is not None and anchor_row[field] is not None
                and math.isfinite(float(qfq_bar[field])) and math.isfinite(float(anchor_row[field]))
                and math.isclose(float(qfq_bar[field]), float(anchor_row[field]), rel_tol=0, abs_tol=0.001)
                for field in ("open", "high", "low", "close")
            )
            volume_matches = (
                qfq_bar["volume"] is not None and anchor_row["volume"] is not None
                and math.isfinite(float(qfq_bar["volume"])) and math.isfinite(float(anchor_row["volume"]))
                and abs(float(qfq_bar["volume"]) - float(anchor_row["volume"])) <= 100.01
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


def _stored_input_ref_matches_current_verified_view(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
) -> bool:
    """Require the exact QFQ/raw-anchor pair originally frozen in the ledger."""
    generated_at = str(row["generated_at"] or "")
    code = str(row["code"] or "")
    signal_day = str(row["signal_date"] or "")[:10]
    if (not code or not signal_day
            or str(row["input_adjustment_anchor_date"] or "")[:10] != signal_day
            or not _valid_sha256(row["input_payload_sha256"])):
        return False
    try:
        anchor_ref = json.loads(str(row["input_anchor_ref_json"] or "{}"))
    except (TypeError, ValueError):
        return False
    if not isinstance(anchor_ref, dict):
        return False
    anchor_received = _aware_utc(anchor_ref.get("received_at"))
    generated = _aware_utc(generated_at)
    if (not anchor_ref.get("batch_id") or not anchor_ref.get("source")
            or anchor_ref.get("trade_date") != signal_day
            or anchor_ref.get("verification") != "same_day_raw_price_anchor_match"
            or not _valid_sha256(anchor_ref.get("payload_sha256"))
            or anchor_received is None or generated is None or anchor_received > generated):
        return False

    series, refs = _load_latest_verified_qfq(
        conn,
        min_bars=25,
        codes_filter={code},
        observation_cutoff_at=generated_at,
        max_bar_date=signal_day,
        return_refs=True,
    )
    bars = series.get(code) or []
    ref = refs.get(code) or {}
    return bool(
        bars and bars[-1]["date"] == signal_day
        and str(ref.get("batch_id") or "") == str(row["input_batch_id"] or "")
        and str(ref.get("received_at") or "") == str(row["input_received_at"] or "")
        and str(ref.get("adjustment_contract_id") or "") == str(row["input_adjustment_contract_id"] or "")
        and str(ref.get("adjustment_anchor_date") or "") == signal_day
        and str(ref.get("payload_sha256") or "").lower() == str(row["input_payload_sha256"] or "").lower()
        and (ref.get("anchor_ref") or {}) == anchor_ref
    )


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
    db_path: str | Path | None = None,
    *,
    signal_date: str | None = None,
    now_iso: str | None = None,
    observation_cutoff_at: str | None = None,
    expected_codes: list[str] | tuple[str, ...] | set[str] | None = None,
    require_complete_cohort: bool = False,
) -> dict[str, Any]:
    """Compute one B0/M1 cohort from a single frozen input cutoff.

    ``expected_codes`` is supplied only by an EOD manifest that passed identity
    and QFQ coverage checks. In that mode every member must be present; no
    partial cross-section is written. The observation cutoff may precede the
    generation time, but is shared by every member and persisted explicitly.
    """
    try:
        ensure_ledger_schema(db_path)
    except LedgerSchemaUnavailable as exc:
        return {"ok": False, "reason": "ledger_lineage_schema_unavailable",
                "detail": str(exc), "inserted": 0}
    except sqlite3.Error as exc:
        retryable = _sqlite_busy(exc)
        return {"ok": False,
                "reason": "forward_cohort_sqlite_busy" if retryable else "ledger_schema_read_failed",
                "error_type": type(exc).__name__, "retryable": retryable, "inserted": 0}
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
    generated_local = generated_dt.astimezone(ZoneInfo("Asia/Shanghai"))
    if generated_local.time().replace(tzinfo=None) < datetime.strptime("15:05", "%H:%M").time():
        return {"ok": False, "reason": "after_close_cutoff_not_reached",
                "signal_date": requested_signal_day, "inserted": 0}
    observation_cutoff = observation_cutoff_at or generated_at
    observation_dt = _aware_utc(observation_cutoff)
    if (observation_dt is None or observation_dt > generated_dt
            or _local_day(observation_cutoff) != requested_signal_day
            or observation_dt.astimezone(ZoneInfo("Asia/Shanghai")).time().replace(tzinfo=None)
                < datetime.strptime("15:05", "%H:%M").time()):
        return {"ok": False, "reason": "invalid_frozen_observation_cutoff",
                "signal_date": requested_signal_day, "inserted": 0}

    normalized_expected: set[str] | None = None
    qfq_codes_filter = None
    if expected_codes is not None:
        from data_store.stock_universe import normalize_stock_code, is_sh_sz_mainboard_code
        raw_codes = [normalize_stock_code(code) for code in expected_codes]
        if (not raw_codes or any(not code or not is_sh_sz_mainboard_code(code) for code in raw_codes)
                or len(raw_codes) != len(set(raw_codes))):
            return {"ok": False, "reason": "frozen_pool_invalid_or_duplicate",
                    "inserted": 0}
        normalized_expected = set(raw_codes)
        qfq_codes_filter = set(normalized_expected)
        qfq_codes_filter.update(
            code + (".SH" if code.startswith("6") else ".SZ")
            for code in normalized_expected
        )
    if require_complete_cohort and normalized_expected is None:
        return {"ok": False, "reason": "frozen_pool_required", "inserted": 0}

    # Step 1: Read & compute entirely outside write transaction
    try:
        conn = _connect(db_path)
    except sqlite3.Error as exc:
        retryable = _sqlite_busy(exc)
        return {"ok": False,
                "reason": "forward_cohort_sqlite_busy" if retryable else "forward_cohort_input_read_failed",
                "error_type": type(exc).__name__, "retryable": retryable, "inserted": 0}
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
            codes_filter=qfq_codes_filter,
            tail_calendar_days=90,
            observation_cutoff_at=observation_cutoff,
            max_bar_date=requested_signal_day,
            return_refs=True,
        )
    except sqlite3.Error as exc:
        retryable = _sqlite_busy(exc)
        return {"ok": False,
                "reason": "forward_cohort_sqlite_busy" if retryable else "forward_cohort_input_read_failed",
                "error_type": type(exc).__name__, "retryable": retryable, "inserted": 0}
    finally:
        conn.close()

    if not series:
        return {"ok": False, "reason": "no_verified_qfq_series", "inserted": 0}

    from data_store.stock_universe import normalize_stock_code
    normalized_series: dict[str, list[dict[str, Any]]] = {}
    normalized_refs: dict[str, dict[str, Any]] = {}
    for stored_code, bars in series.items():
        code = normalize_stock_code(stored_code)
        if not code or code in normalized_series:
            return {"ok": False, "reason": "qfq_code_normalization_conflict", "inserted": 0}
        normalized_series[code] = bars
        normalized_refs[code] = source_refs.get(stored_code) or {}
    series, source_refs = normalized_series, normalized_refs
    if normalized_expected is not None:
        exact_day_codes = {
            code for code, bars in series.items()
            if bars and bars[-1].get("date") == requested_signal_day
            and str((source_refs.get(code) or {}).get("adjustment_anchor_date") or "")[:10]
                == requested_signal_day
        }
        missing_exact_day = sorted(normalized_expected - exact_day_codes)
        if missing_exact_day:
            return {
                "ok": False, "reason": "frozen_pool_qfq_target_day_missing",
                "expected_count": len(normalized_expected), "observed_count": len(exact_day_codes),
                "missing_codes": missing_exact_day,
                "unexpected_codes": sorted(exact_day_codes - normalized_expected), "inserted": 0,
            }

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
    feature_codes = {str(item["code"]) for item in features}
    if normalized_expected is not None and feature_codes != normalized_expected:
        return {
            "ok": False, "reason": "frozen_pool_qfq_feature_coverage_mismatch",
            "expected_count": len(normalized_expected), "observed_count": len(feature_codes),
            "missing_codes": sorted(normalized_expected - feature_codes),
            "unexpected_codes": sorted(feature_codes - normalized_expected), "inserted": 0,
        }
    if require_complete_cohort and feature_codes != normalized_expected:
        return {"ok": False, "reason": "frozen_pool_cohort_incomplete", "inserted": 0}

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

    pool_snapshot_id = _pool_snapshot_digest(signal_date, observation_cutoff, [
        {
            "code": f["code"],
            "batch_id": f["source_ref"].get("batch_id"),
            "received_at": f["source_ref"].get("received_at"),
            "adjustment_contract_id": f["source_ref"].get("adjustment_contract_id"),
            "adjustment_anchor_date": f["source_ref"].get("adjustment_anchor_date"),
            "payload_sha256": f["source_ref"].get("payload_sha256"),
            "anchor_ref": f["source_ref"].get("anchor_ref") or {},
        }
        for f in features
    ])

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
            observation_cutoff, pool_snapshot_id, n_f,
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
            observation_cutoff, pool_snapshot_id, n_f,
        ))

    # Step 2: An all-or-nothing cohort transaction. A partial or different
    # same-day cohort is a conflict; it is never completed with INSERT OR IGNORE.
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """SELECT signal_date,code,model_id,model_version,generated_at,anchor_close,
                      raw_score,rank_percentile,top10_flag,market_regime,market_above_ma20_pct,
                      risk_flags_json,input_batch_id,input_received_at,input_adjustment_contract_id,
                      input_adjustment_anchor_date,input_payload_sha256,input_anchor_ref_json,
                      observation_cutoff_at,pool_snapshot_id,pool_member_count
               FROM forward_prediction_ledger
               WHERE signal_date=? AND model_version IN (?,?) AND model_id IN (?,?)""",
            (signal_date, B0_MODEL_VERSION, M1_MODEL_VERSION, B0_MODEL_ID, M1_MODEL_ID),
        ).fetchall()
        columns = (
            "signal_date", "code", "model_id", "model_version", "generated_at", "anchor_close",
            "raw_score", "rank_percentile", "top10_flag", "market_regime", "market_above_ma20_pct",
            "risk_flags_json", "input_batch_id", "input_received_at", "input_adjustment_contract_id",
            "input_adjustment_anchor_date", "input_payload_sha256", "input_anchor_ref_json",
            "observation_cutoff_at", "pool_snapshot_id", "pool_member_count",
        )
        if existing:
            desired = {(row[1], row[2], row[3]): row for row in rows_to_insert}
            found = {(str(row["code"]), str(row["model_id"]), str(row["model_version"])): row
                     for row in existing}
            compare_columns = tuple(column for column in columns if column != "generated_at")
            existing_generated = {_aware_utc(row["generated_at"]) for row in existing}
            exact = (set(found) == set(desired) and len(existing_generated) == 1
                     and None not in existing_generated and all(
                tuple(found[key][column] for column in compare_columns)
                == tuple(desired[key][columns.index(column)] for column in compare_columns)
                for key in desired
            ))
            if exact:
                conn.rollback()
                return {"ok": True, "signal_date": signal_date, "stock_count": n_f,
                        "pool_snapshot_id": pool_snapshot_id, "pool_member_count": n_f,
                        "market_regime": market_regime, "market_above_ma20_pct": breadth_pct,
                        "attempted": len(rows_to_insert), "inserted": 0, "idempotent": True,
                        "existing_generated_at": next(iter(existing_generated)).isoformat()}
            conn.rollback()
            return {"ok": False, "reason": "existing_forward_cohort_conflict",
                    "signal_date": signal_date, "inserted": 0}
        conn.executemany(
            """
            INSERT INTO forward_prediction_ledger (
                signal_date, code, model_id, model_version, generated_at,
                anchor_close, raw_score, rank_percentile, top10_flag,
                market_regime, market_above_ma20_pct, risk_flags_json,
                input_batch_id, input_received_at, input_adjustment_contract_id,
                input_adjustment_anchor_date, input_payload_sha256, input_anchor_ref_json,
                observation_cutoff_at, pool_snapshot_id, pool_member_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )
        conn.commit()
        inserted = len(rows_to_insert)
    except sqlite3.Error as exc:
        conn.rollback()
        transient_busy = _sqlite_busy(exc)
        return {"ok": False,
                "reason": "forward_cohort_sqlite_busy" if transient_busy else "forward_cohort_atomic_write_failed",
                "error_type": type(exc).__name__, "retryable": transient_busy, "inserted": 0}
    finally:
        conn.close()

    return {
        "ok": True,
        "signal_date": signal_date,
        "stock_count": n_f,
        "pool_snapshot_id": pool_snapshot_id,
        "pool_member_count": n_f,
        "observation_cutoff_at": observation_cutoff,
        "market_regime": market_regime,
        "market_above_ma20_pct": breadth_pct,
        "attempted": len(rows_to_insert),
        "inserted": inserted,
    }


def backfill_matured_outcomes(
    db_path: str | Path | None = None,
    *,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Backfill Y1/Y2/Y3_25bps/Y3_40bps/MAE/MFE/pool_excess for matured pending rows."""
    try:
        ensure_ledger_schema(db_path)
    except LedgerSchemaUnavailable as exc:
        return {"ok": False, "reason": "ledger_lineage_schema_unavailable",
                "detail": str(exc), "checked": 0, "matured": 0}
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
                   input_adjustment_contract_id, input_adjustment_anchor_date,
                   input_payload_sha256, input_anchor_ref_json
            FROM forward_prediction_ledger
            WHERE fill_status = 'pending'
            ORDER BY signal_date, code
            """
        ).fetchall()
        if not pending:
            return {"ok": True, "checked": 0, "matured": 0}
        eligible_pending = []
        unverified_input = 0
        verified_view_cache: dict[tuple[str, ...], bool] = {}
        for row in pending:
            generated = _aware_utc(row["generated_at"])
            received = _aware_utc(row["input_received_at"])
            if (not row["input_batch_id"] or not row["input_payload_sha256"]
                    or not row["input_adjustment_contract_id"]
                    or str(row["input_adjustment_anchor_date"] or "")[:10] != str(row["signal_date"] or "")[:10]
                    or generated is None or received is None
                    or received > generated or generated >= matured_dt
                    or _local_day(row["generated_at"]) != str(row["signal_date"] or "")[:10]
                    or str(row["signal_date"]) > matured_day):
                unverified_input += 1
                continue
            cache_key = (
                str(row["code"]), str(row["generated_at"]), str(row["input_batch_id"]),
                str(row["input_adjustment_contract_id"]), str(row["input_payload_sha256"]),
                str(row["input_anchor_ref_json"] or ""),
            )
            if cache_key not in verified_view_cache:
                verified_view_cache[cache_key] = _stored_input_ref_matches_current_verified_view(conn, row)
            if not verified_view_cache[cache_key]:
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
                outcome_ref.get("adjustment_contract_id"), outcome_ref.get("adjustment_anchor_date"),
                outcome_ref.get("payload_sha256"),
                json.dumps(outcome_ref.get("anchor_ref") or {}, sort_keys=True, separators=(",", ":")),
                row["id"],
            ))
            continue

        open_ret = entry_bar["open"] / prev_close - 1.0
        is_one_word = abs(entry_bar["high"] - entry_bar["low"]) <= max(1e-4 * entry_bar["close"], 1e-6)
        if is_one_word and open_ret >= 0.095:
            updates.append((
                "skipped_limit_up", entry_bar["date"], None, None, None, 0,
                None, None, None, None, None, None, matured_at,
                outcome_ref.get("batch_id"), outcome_ref.get("received_at"),
                outcome_ref.get("adjustment_contract_id"), outcome_ref.get("adjustment_anchor_date"),
                outcome_ref.get("payload_sha256"),
                json.dumps(outcome_ref.get("anchor_ref") or {}, sort_keys=True, separators=(",", ":")),
                row["id"],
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
            outcome_ref.get("adjustment_contract_id"), outcome_ref.get("adjustment_anchor_date"),
            outcome_ref.get("payload_sha256"),
            json.dumps(outcome_ref.get("anchor_ref") or {}, sort_keys=True, separators=(",", ":")),
            row["id"],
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
                outcome_received_at = ?, outcome_adjustment_contract_id = ?,
                outcome_adjustment_anchor_date = ?, outcome_payload_sha256 = ?,
                outcome_anchor_ref_json = ?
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


def get_ledger_summary(db_path: str | Path | None = None) -> dict[str, Any]:
    """Read-only summary of the forward shadow ledger for UI & diagnostics."""
    db_file = _resolve_db_path(db_path).resolve()
    if not db_file.is_file():
        return {"status": "unavailable", "reason": "ledger_not_initialized"}
    conn = sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(forward_prediction_ledger)")}
        if not existing:
            return {"status": "unavailable", "reason": "ledger_not_initialized"}
        missing = sorted(_LEDGER_REQUIRED_COLUMNS - existing)
        if missing:
            return {"status": "unavailable", "reason": "ledger_lineage_schema_unavailable",
                    "missing_columns": missing}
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
        latest_m1_date = conn.execute(
            "SELECT MAX(signal_date) FROM forward_prediction_ledger WHERE model_id=? AND model_version=?",
            (M1_MODEL_ID, M1_MODEL_VERSION)).fetchone()[0]
        from data_store.official_calendar import latest_completed_session
        completed_session = latest_completed_session()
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
                WHERE signal_date = ? AND model_id = ? AND model_version = ? AND top10_flag = 1
                ORDER BY raw_score DESC
                LIMIT 10
                """,
                (latest_m1_date, M1_MODEL_ID, M1_MODEL_VERSION),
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
        "latest_m1_signal_date": latest_m1_date,
        "completed_session": completed_session,
        "latest_m1_is_current": bool(latest_m1_date and latest_m1_date == completed_session),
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


def _recorded_risk_features(value):
    """Validate the three recorded features without claiming a frozen risk review.

    The cohort digest binds price references, not these values. They are
    diagnostics only and cannot establish risk clearance or invalidate a rank.
    """
    try:
        obj = json.loads(value) if isinstance(value, str) and value else None
    except (ValueError, TypeError):
        return {"status": "invalid", "values": {}, "invalid_fields": ["risk_flags_json"]}
    if obj is None:
        return {"status": "missing", "values": {}, "invalid_fields": []}
    if not isinstance(obj, dict):
        return {"status": "invalid", "values": {}, "invalid_fields": ["risk_flags_json"]}
    values, invalid, missing = {}, [], []
    for key in ("chg_3d_pct", "vol_20d_pct", "liquidity_ok"):
        item = obj.get(key)
        if item is None:
            missing.append(key)
        elif key == "liquidity_ok":
            if type(item) is bool:
                values[key] = item
            else:
                invalid.append(key)
        elif (type(item) in (int, float) and math.isfinite(item)
              and (key != "vol_20d_pct" or item >= 0)):
            values[key] = item
        else:
            invalid.append(key)
    return {"status": "invalid" if invalid else "partial" if missing else "recorded_only",
            "values": values, "invalid_fields": invalid, "missing_fields": missing}


def read_verified_m1_cohort(conn: sqlite3.Connection, day: str, cutoff: str):
    """Read the entire same-day cohort once. Price-to-row matching is caller-specific."""
    from datetime import time
    cut = _aware_utc(cutoff)
    if not cut:
        return {}, "invalid_cutoff"
    try:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(forward_prediction_ledger)")}
        required = {"code", "signal_date", "model_id", "model_version", "generated_at",
                    "anchor_close", "raw_score", "rank_percentile", "input_batch_id",
                    "input_received_at", "input_adjustment_contract_id",
                    "input_adjustment_anchor_date", "input_payload_sha256", "input_anchor_ref_json",
                    "observation_cutoff_at", "pool_snapshot_id", "pool_member_count"}
        if not required <= columns:
            return {}, "ledger_lineage_schema_unavailable"
        risk_column = "risk_flags_json" if "risk_flags_json" in columns else "NULL AS risk_flags_json"
        rows = conn.execute(f"""SELECT code,signal_date,generated_at,anchor_close,raw_score,rank_percentile,
            input_batch_id,input_received_at,input_adjustment_contract_id,
            input_adjustment_anchor_date,input_payload_sha256,input_anchor_ref_json,{risk_column},
            observation_cutoff_at,pool_snapshot_id,pool_member_count FROM forward_prediction_ledger
            WHERE model_id=? AND model_version=? AND signal_date=?""",
            (M1_MODEL_ID, M1_MODEL_VERSION, day)).fetchall()
        if len(rows) < 5 or len({r["code"] for r in rows}) != len(rows):
            return {}, "cohort_unverified"
        generated = _aware_utc(rows[0]["generated_at"])
        observation_cutoffs = {_aware_utc(r["observation_cutoff_at"]) for r in rows}
        pool_ids = {str(r["pool_snapshot_id"] or "") for r in rows}
        member_counts = {r["pool_member_count"] for r in rows}
        observation_cutoff = next(iter(observation_cutoffs)) if len(observation_cutoffs) == 1 else None
        if (not generated or generated > cut or _local_day(rows[0]["generated_at"]) != day
                or generated.astimezone(ZoneInfo("Asia/Shanghai")).time().replace(tzinfo=None) < time(15, 5)
                or any(_aware_utc(r["generated_at"]) != generated for r in rows)
                or observation_cutoff is None or observation_cutoff > generated
                or _local_day(rows[0]["observation_cutoff_at"]) != day
                or observation_cutoff.astimezone(ZoneInfo("Asia/Shanghai")).time().replace(tzinfo=None) < time(15, 5)
                or len(pool_ids) != 1 or not next(iter(pool_ids))
                or member_counts != {len(rows)}):
            return {}, "cohort_generation_unverified"
        digest_members = []
        for r in rows:
            received = _aware_utc(r["input_received_at"])
            digest = str(r["input_payload_sha256"] or "")
            if (not received or received > generated or not r["input_batch_id"]
                    or received > observation_cutoff
                    or not r["input_adjustment_contract_id"] or len(digest) != 64
                    or any(c not in "0123456789abcdefABCDEF" for c in digest)
                    or r["input_adjustment_anchor_date"] != day
                    or not all(isinstance(r[k], (int, float)) and math.isfinite(r[k])
                               for k in ("raw_score", "rank_percentile", "anchor_close"))):
                return {}, "cohort_lineage_incomplete"
            try:
                anchor_ref = json.loads(str(r["input_anchor_ref_json"] or "{}"))
            except (TypeError, ValueError):
                return {}, "cohort_anchor_evidence_invalid"
            if not isinstance(anchor_ref, dict):
                return {}, "cohort_anchor_evidence_invalid"
            anchor_received = _aware_utc(anchor_ref.get("received_at"))
            if (not anchor_ref.get("batch_id") or not anchor_ref.get("source")
                    or anchor_ref.get("trade_date") != day
                    or anchor_ref.get("verification") != "same_day_raw_price_anchor_match"
                    or not _valid_sha256(anchor_ref.get("payload_sha256"))
                    or not anchor_received or anchor_received > observation_cutoff):
                return {}, "cohort_anchor_evidence_invalid"
            digest_members.append({
                "code": str(r["code"]), "batch_id": str(r["input_batch_id"]),
                "received_at": str(r["input_received_at"]),
                "adjustment_contract_id": str(r["input_adjustment_contract_id"]),
                "adjustment_anchor_date": str(r["input_adjustment_anchor_date"]),
                "payload_sha256": str(r["input_payload_sha256"]), "anchor_ref": anchor_ref,
            })
        if _pool_snapshot_digest(day, rows[0]["observation_cutoff_at"], digest_members) != next(iter(pool_ids)):
            return {}, "cohort_pool_digest_mismatch"
        ranks = _rank([r["raw_score"] for r in rows])
        if any(abs(r["rank_percentile"] - round(100 * (rank - .5) / len(rows), 2)) > .00001
               for r, rank in zip(rows, ranks)):
            return {}, "cohort_percentile_mismatch"
        return {str(r["code"]): {**dict(r), "recorded_risk_features":
                _recorded_risk_features(r["risk_flags_json"])} for r in rows}, None
    except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
        return {}, "local_rank_read_failed"


def m1_row_matches_price(row, ref, close, day):
    if not row or not ref:
        return False
    try:
        return (bool(ref.get("batch_id")) and bool(ref.get("adjustment_contract_id"))
            and _aware_utc(row["input_received_at"]) == _aware_utc(ref.get("received_at"))
            and row["input_batch_id"] == ref["batch_id"]
            and row["input_adjustment_contract_id"] == ref["adjustment_contract_id"]
            and row["input_adjustment_anchor_date"] == day
            and str(row["input_payload_sha256"]).lower() == str(ref.get("payload_sha256") or "").lower()
            and json.loads(str(row["input_anchor_ref_json"] or "{}")) == ref.get("anchor_ref")
            and bool(ref.get("anchor_ref"))
            and type(close) in (int, float) and math.isfinite(close) and close > 0
            and abs(row["anchor_close"] - close) <= .0051)
    except (KeyError, TypeError, ValueError):
        return False


def _holding_risk_evidence(mine, heat):
    """Check evidence needed for a holding decision, independently of rank."""
    metrics = mine.get("metrics") if isinstance(mine.get("metrics"), dict) else {}
    pb = metrics.get("pb")
    checks = {
        "short_heat": heat.get("available") is True,
        "liquidity": metrics.get("liquidity_evidence_status") == "available"
            and type(metrics.get("avg_amount_20d_wan")) in (int, float)
            and math.isfinite(metrics["avg_amount_20d_wan"]),
        "financial": metrics.get("financial_evidence_status") == "available"
            and type(pb) in (int, float) and math.isfinite(pb),
        "news": metrics.get("news_evidence_status") == "available",
        "unlock": metrics.get("unlock_supply_status") == "available"
            and bool(metrics.get("unlock_window_scope")),
    }
    missing = [key for key, valid in checks.items() if not valid]
    return {"status": "partial" if missing else "available", "missing": missing,
            "scope": "holding_local_checks_not_frozen_risk_score"}


def evaluate_holding_rebalance(
    raw_codes: Any,
    db_path: str | Path | None = None,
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
    from analysis.risk_opportunity_engine import momentum_chase_risk
    import pandas as pd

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

    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        cutoff_at = observation_cutoff_at or datetime.now(timezone.utc).isoformat()
        cutoff_dt = _aware_utc(cutoff_at)
        if cutoff_dt is None:
            return {
                "ok": False, "reason": "invalid_or_naive_observation_cutoff",
                "items": [], "hold_count": 0, "rebalance_count": 0,
                "missing_count": len(codes),
            }
        from data_store.official_calendar import latest_completed_session
        target_day = str(as_of_date)[:10] if as_of_date else latest_completed_session(moment=cutoff_dt)
        if not target_day:
            return {"ok": False, "reason": "official_completed_session_unknown", "items": [],
                    "hold_count": 0, "rebalance_count": 0, "missing_count": len(codes)}
        series, source_refs = _load_latest_verified_qfq(
            conn, min_bars=25, codes_filter=set(codes),
            observation_cutoff_at=cutoff_at, max_bar_date=target_day,
            return_refs=True,
        )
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
        cohort, rank_reason = read_verified_m1_cohort(conn, target_day, cutoff_at)
        latest_ranks = {}
        for code in codes:
            row = cohort.get(code)
            bars = series.get(code) or []
            if row and bars and m1_row_matches_price(row, source_refs.get(code), bars[-1]["close"], target_day):
                latest_ranks[code] = row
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
        for k in range(len(closes) - 1, max(0, len(closes) - 10), -1):
            if closes[k] > closes[k - 1]:
                streak += 1
            else:
                break
        year_closes = [b["close"] for b in bars[-250:]]
        year_high, year_low = max(year_closes), min(year_closes)
        position = (c - year_low) / (year_high - year_low + 1e-6)
        change_20d = (c / closes[-21] - 1.0) * 100.0
        chase, _ = momentum_chase_risk(
            position, chg_5d, change_20d, streak, (year_high - c) / year_high * 100.0
        )
        pa = assess_daily_price_action(pd.DataFrame(sl[-20:]))
        pa_latest = (pa.get("latest") or {}) if isinstance(pa, dict) else {}
        struct = compute_daily_structure_factors(sl[-65:])
        svals = (struct.get("values") or {}) if isinstance(struct, dict) else {}
        cyq = compute_chip_distribution(sl[-125:])
        chg_1d = (c / closes[-2] - 1.0) * 100.0 if len(closes) >= 2 and closes[-2] > 0 else None
        from analysis.review_context import build_review_context
        context = build_review_context({
            "review_evidence": {},
            "details": {
                "price_changes": {"change_1d": chg_1d, "change_3d": chg_3d},
                "momentum": {
                    "change_5d": chg_5d,
                    "consecutive_up_days": streak,
                    "chase_risk_score": chase,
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
        shared_heat = context["short_heat"]
        fade_blocked = bool(shared_heat.get("block_recommendation"))
        # Use the same price/heat risk rules as the main review. Ordinary
        # rising closes are not verified limit-up closes. No missing
        # quantitative or limit-up inputs are replaced with zero.
        risk = context["risk"]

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
        # P0-7 / P1-7: Never pass current stock name into historical PIT mine evaluation;
        # enforce three-state admissible check (blocked / unknown -> not admissible).
        mine = evaluate_stock_mines(
            code, bars=mine_bars, name="", db_path=db_path,
            as_of_date=target_day, observation_cutoff_at=cutoff_at,
        )
        risk_evidence = _holding_risk_evidence(mine, shared_heat)

        triggers: list[str] = []
        if mine["blocked"]:
            triggers.extend(mine["blocked_reasons"])
        if fade_blocked:
            triggers.append("触发退潮高风险")
        if risk is not None and risk >= 75.0:
            triggers.append(f"规则风险分 {risk:.0f} >= 75")
        if m1_rank is not None and m1_rank < 50.0:
            triggers.append(f"M1.0 分位 {m1_rank:.1f}% < 50%")

        if mine["blocked"]:
            action = "rebalance"
            action_label = "建议调出（排雷拦截）"
            tone = "danger"
        elif not mine.get("admissible", True) or risk_evidence["missing"] or risk is None:
            action = "missing_data"
            action_label = "风险证据待核"
            tone = "warn"
            missing_parts = list(risk_evidence["missing"])
            if not mine.get("admissible", True) and not missing_parts:
                missing_parts.append(str(mine.get("severity") or "mine_evidence_unknown"))
            triggers.append("关键风险依据待核，仅观察：" + ", ".join(missing_parts))
        elif m1_rank is None:
            action = "missing_data"
            action_label = "排名待核"
            tone = "warn"
            triggers.append("缺少目标日同批 M1 排名，暂不形成持有判断：" + (rank_reason or "rank_input_mismatch_or_missing"))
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
            "risk_evidence": risk_evidence,
            "risk_score_scope": "local_price_heat_recalculation_not_frozen_full_risk",
            "risk_factors": context["risk_factors"],
            "fade_blocked": fade_blocked,
            "short_heat_level": shared_heat.get("level"),
            "short_heat_rule": "short-heat-assessment-v1",
            "short_heat_evidence": shared_heat.get("fade_evidence") or [],
            "m1_rank_pct": round(m1_rank, 1) if m1_rank is not None else None,
            "m1_rank_date": rank_info.get("signal_date"),
            "mine_blocked": mine["blocked"],
            "mine_severity": mine["severity"],
            "mine_reasons": mine["reasons"],
            "triggers": list(dict.fromkeys(triggers + mine["warning_reasons"])) if triggers else (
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
