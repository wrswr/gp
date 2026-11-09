"""Read-only, bounded-memory structural audit for a pinned C6 research DuckDB."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
from pathlib import Path
from typing import Any


EXPECTED_RELEASE_SHA256 = "95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778"
EXPECTED_BYTES = 1_001_402_368
RELEASE_METADATA = {
    "repository": "https://github.com/noblechang/a-share-data",
    "release_tag": "FREE_DATA_v0",
    "release_commit": "7a8d083",
    "upstream_checksum_manifest": "https://raw.githubusercontent.com/noblechang/a-share-data/main/SHA256SUMS.txt",
    "declared_scope": "Shanghai and Shenzhen; 5,559 securities including delisted; daily data 2010-01-04 through 2026-09-24",
    "declared_sources": ["BaoStock (primary)", "Tencent (ETF)", "AKShare (audit)", "exchange public rules"],
    "declared_use": "learning and research only",
    "formal_data_license": "not listed in repository root; not confirmed",
}
EXPECTED_TABLES = {
    "adj_factors": {"security_id", "ex_date", "back_factor"},
    "bars": {"security_id", "trade_date", "open", "high", "low", "close", "preclose",
             "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST"},
    "etf_daily": {"symbol", "trade_date", "open", "high", "low", "close", "volume"},
    "index_daily": {"baostock_code", "trade_date", "open", "high", "low", "close", "preclose",
                    "volume", "amount", "pctChg"},
    "industry": {"snap_date", "security_id", "industry"},
    "security_master": {"security_id", "exchange", "symbol", "baostock_code", "name",
                        "list_date", "delist_date", "status"},
    "trade_calendar": {"calendar_date", "is_trading_day"},
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json_value(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def summarize_exchange_coverage(exchange_rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    """Compare observed markets with this release's declared SSE/SZSE scope."""
    markets = [
        {"exchange": str(exchange), "security_count": int(security_count),
         "bar_security_count": int(bar_security_count)}
        for exchange, security_count, bar_security_count in exchange_rows
    ]
    observed = sorted(item["exchange"] for item in markets)
    declared = ["SSE", "SZSE"]
    missing = sorted(set(declared) - set(observed))
    return {
        "observed_exchanges": observed,
        "markets": markets,
        "declared_release_exchanges": declared,
        "missing_declared_exchanges": missing,
        "known_exchange_outside_declared_scope": ["BSE"],
        "coverage_status": "declared_scope_observed_completeness_unproven" if not missing else "declared_market_missing",
        "scope_note": "The upstream release declares Shanghai/Shenzhen coverage; observed exchange presence does not prove point-in-time membership completeness.",
    }


def classify_missing_ohlc_row(row: tuple[Any, ...]) -> dict[str, Any]:
    """Classify missing bars conservatively; never infer a suspension from one flag alone."""
    (security_id, trade_date, exchange, symbol, tradestatus, volume, amount,
     open_, high, low, close) = row
    no_trade_values = volume is None or float(volume) == 0
    no_amount_values = amount is None or float(amount) == 0
    no_trade_flag = tradestatus is not None and str(tradestatus) == "0"
    status = "no_trade_flag_and_no_ohlc" if no_trade_flag and no_trade_values and no_amount_values else "requires_manual_review"
    return {
        "security_id": str(security_id),
        "trade_date": _json_value(trade_date),
        "exchange": exchange,
        "symbol": symbol,
        "trade_status": tradestatus,
        "volume": volume,
        "amount": amount,
        "missing_ohlc_fields": [name for name, value in
                                (("open", open_), ("high", high), ("low", low), ("close", close))
                                if value is None],
        "classification": status,
        "interpretation": "tradestatus=0 matches BaoStock API's documented suspension code, but this database's source authenticity is unconfirmed; verify provenance before scoring or using this as a suspension label."
                        if status == "no_trade_flag_and_no_ohlc" else
                        "Unresolved OHLC gap; exclude from scoring until independently explained.",
    }


def audit_bar_key_uniqueness(connection: Any, row_count: int, memory_limit: str = "512MB") -> dict[str, Any]:
    """Detect duplicate security/date keys without a Python-side distinct-key set.

    COUNT(DISTINCT (security_id, trade_date)) used substantially more memory on
    the 14.5M-row public snapshot than a grouped duplicate-key scan. Keep the
    exact duplicate denominator in DuckDB and return only the two scalar counts.
    """
    duplicate_groups, duplicate_rows = connection.execute(
        "SELECT count(*), coalesce(sum(n - 1), 0) FROM ("
        "SELECT count(*) AS n FROM bars "
        "GROUP BY security_id, trade_date HAVING count(*) > 1)"
    ).fetchone()
    duplicate_groups = int(duplicate_groups or 0)
    duplicate_rows = int(duplicate_rows or 0)
    return {
        "status": "verified_unique" if duplicate_groups == 0 else "duplicates_found",
        "rows": int(row_count),
        "duplicate_key_groups": duplicate_groups,
        "duplicate_rows": duplicate_rows,
        "memory_limit": memory_limit,
        "threads": 1,
        "method": "grouped_duplicate_key_scan",
    }


def audit(database: Path, expected_sha256: str, memory_limit: str = "512MB",
          check_row_keys: bool = False) -> dict[str, Any]:
    if database.is_symlink():
        raise ValueError("database_must_not_be_symlink")
    database = database.resolve(strict=True)
    st = database.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("database_must_be_regular_non_symlink_file")
    if st.st_size != EXPECTED_BYTES:
        raise ValueError(f"database_size_mismatch:{st.st_size}!={EXPECTED_BYTES}")
    expected = expected_sha256.lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("expected_sha256_invalid")
    actual = sha256(database)
    if actual != expected or actual != EXPECTED_RELEASE_SHA256:
        raise ValueError("database_release_sha256_mismatch")

    import duckdb

    connection = duckdb.connect(
        str(database),
        read_only=True,
        config={"memory_limit": memory_limit, "threads": "2",
                "enable_external_access": "false", "preserve_insertion_order": "false"},
    )
    try:
        tables = connection.execute(
            "SELECT table_name, estimated_size FROM duckdb_tables() "
            "WHERE schema_name='main' AND NOT internal ORDER BY table_name"
        ).fetchall()
        table_names = {name for name, _ in tables}
        schema_diffs: dict[str, dict[str, list[str]]] = {}
        for name, required in EXPECTED_TABLES.items():
            if name not in table_names:
                schema_diffs[name] = {"missing_columns": sorted(required), "extra_columns": []}
                continue
            columns = {row[0] for row in connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='main' AND table_name=?", [name]
            ).fetchall()}
            missing = sorted(required - columns)
            extra = sorted(columns - required)
            if missing or extra:
                schema_diffs[name] = {"missing_columns": missing, "extra_columns": extra}

        summaries: dict[str, dict[str, Any]] = {}
        queries = {
            "adj_factors": "SELECT count(*), min(ex_date), max(ex_date), "
                           "count(*) FILTER (WHERE security_id IS NULL OR ex_date IS NULL OR back_factor IS NULL) FROM adj_factors",
            "bars": "SELECT count(*), min(trade_date), max(trade_date), count(DISTINCT security_id), "
                    "count(*) FILTER (WHERE security_id IS NULL OR trade_date IS NULL), "
                    "count(*) FILTER (WHERE open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL), "
                    "count(*) FILTER (WHERE low > high OR open < low OR open > high OR close < low OR close > high), "
                    "count(*) FILTER (WHERE volume < 0) FROM bars",
            "etf_daily": "SELECT count(*), min(trade_date), max(trade_date), "
                         "count(*) FILTER (WHERE symbol IS NULL OR trade_date IS NULL OR close IS NULL) FROM etf_daily",
            "index_daily": "SELECT count(*), min(trade_date), max(trade_date), "
                           "count(*) FILTER (WHERE baostock_code IS NULL OR trade_date IS NULL OR close IS NULL) FROM index_daily",
            "industry": "SELECT count(*), min(snap_date), max(snap_date), "
                        "count(DISTINCT security_id), count(*) FILTER (WHERE security_id IS NULL OR snap_date IS NULL OR industry IS NULL) FROM industry",
            "security_master": "SELECT count(*), min(list_date), max(delist_date), "
                               "count(*) FILTER (WHERE security_id IS NULL OR list_date IS NULL), "
                               "count(*) FILTER (WHERE delist_date IS NOT NULL) FROM security_master",
            "trade_calendar": "SELECT count(*), min(calendar_date), max(calendar_date), "
                              "sum(is_trading_day), count(*) FILTER (WHERE calendar_date IS NULL OR is_trading_day NOT IN (0,1)) FROM trade_calendar",
        }
        summary_fields = {
            "adj_factors": ("rows", "min_ex_date", "max_ex_date", "rows_missing_required"),
            "bars": ("rows", "min_trade_date", "max_trade_date", "distinct_security_ids",
                     "rows_missing_security_or_date", "rows_missing_ohlc", "rows_ohlc_range_anomalies",
                     "rows_negative_volume"),
            "etf_daily": ("rows", "min_trade_date", "max_trade_date", "rows_missing_required"),
            "index_daily": ("rows", "min_trade_date", "max_trade_date", "rows_missing_required"),
            "industry": ("rows", "min_snap_date", "max_snap_date", "distinct_security_ids", "rows_missing_required"),
            "security_master": ("rows", "earliest_list_date", "latest_delist_date", "rows_missing_identity_or_list_date",
                                "rows_with_delist_date"),
            "trade_calendar": ("rows", "min_calendar_date", "max_calendar_date", "trading_day_rows", "rows_invalid_calendar_flag"),
        }
        for name, query in queries.items():
            if name not in table_names:
                continue
            values = connection.execute(query).fetchone()
            summaries[name] = {field: _json_value(value)
                               for field, value in zip(summary_fields[name], values)}

        exchange_rows = connection.execute(
            "SELECT exchange, count(DISTINCT m.security_id), count(DISTINCT b.security_id) "
            "FROM security_master m LEFT JOIN bars b USING (security_id) "
            "GROUP BY exchange ORDER BY exchange"
        ).fetchall()
        market_coverage = summarize_exchange_coverage(exchange_rows)
        missing_ohlc_rows = [classify_missing_ohlc_row(row) for row in connection.execute(
            "SELECT b.security_id, b.trade_date, m.exchange, m.symbol, b.tradestatus, "
            "b.volume, b.amount, b.open, b.high, b.low, b.close "
            "FROM bars b LEFT JOIN security_master m USING (security_id) "
            "WHERE b.open IS NULL OR b.high IS NULL OR b.low IS NULL OR b.close IS NULL "
            "ORDER BY b.security_id, b.trade_date LIMIT 100"
        ).fetchall()]

        db_size = connection.execute("PRAGMA database_size").fetchone()
        estimated_rows = {name: count for name, count in tables}
    finally:
        connection.close()

    row_key_check: dict[str, Any] = {"status": "not_performed"}
    if check_row_keys:
        # Use a bounded grouped duplicate scan instead of materializing a
        # COUNT(DISTINCT(tuple)) set for all 14.5M keys.
        unique_connection = duckdb.connect(
            str(database), read_only=True,
            config={"memory_limit": "512MB", "threads": "1",
                    "enable_external_access": "false", "preserve_insertion_order": "false"},
        )
        try:
            row_key_check = audit_bar_key_uniqueness(
                unique_connection, int(summaries.get("bars", {}).get("rows", 0)), "512MB"
            )
        finally:
            unique_connection.close()

    schema_ok = not schema_diffs and table_names == set(EXPECTED_TABLES)
    bars = summaries.get("bars", {})
    data_quality_findings = []
    if bars.get("rows_missing_security_or_date", 0):
        data_quality_findings.append("bar_rows_with_missing_security_or_date")
    if bars.get("rows_missing_ohlc", 0):
        data_quality_findings.append("bar_rows_with_missing_ohlc; inspect trade-status before scoring")
    if bars.get("rows_ohlc_range_anomalies", 0):
        data_quality_findings.append("bar_rows_with_ohlc_range_anomalies")
    if bars.get("rows_negative_volume", 0):
        data_quality_findings.append("bar_rows_with_negative_volume")
    return {
        "schema": "c6-public-duckdb-structural-audit-v1",
        "status": "schema_verified" if schema_ok else "schema_mismatch",
        "data_quality_status": "review_required" if data_quality_findings else "limited_checks_only",
        "data_quality_findings": data_quality_findings,
        "acceptance_status": "not_accepted",
        "source_authenticity": "local_hash_matches_pinned_release_checksum; underlying lineage is author-declared",
        "license_status": "research_only_use_declared; formal_license_not_confirmed",
        "source_metadata": RELEASE_METADATA,
        "point_in_time_universe_status": "partial_not_proven",
        "corporate_action_and_calendar_status": "partial_not_proven",
        "database": str(database),
        "database_bytes": st.st_size,
        "database_sha256": actual,
        "duckdb_version": duckdb.__version__,
        "memory_limit": memory_limit,
        "tables": sorted(table_names),
        "estimated_rows_from_catalog": estimated_rows,
        "table_summaries": summaries,
        "market_coverage": market_coverage,
        "missing_ohlc_rows": missing_ohlc_rows,
        "schema_diffs": schema_diffs,
        "unexpected_tables": sorted(table_names - set(EXPECTED_TABLES)),
        "row_key_uniqueness": row_key_check,
        "checks_not_performed": [
            *( [] if check_row_keys else ["row_key_uniqueness"] ),
            "source_receipts_or_license", "point_in_time_membership_completeness",
            "corporate_action_knowledge_time", "feature_available_time", "independent_market_source_validation",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--memory-limit", default="512MB")
    parser.add_argument("--check-row-keys", action="store_true",
                        help="run a read-only grouped duplicate-key scan with a separate 512 MiB DuckDB memory cap")
    args = parser.parse_args()
    result = audit(args.database, args.expected_sha256, args.memory_limit, args.check_row_keys)
    rendered = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(rendered)
    print(json.dumps({key: result[key] for key in (
        "status", "data_quality_status", "data_quality_findings", "row_key_uniqueness", "acceptance_status", "source_authenticity", "license_status",
        "point_in_time_universe_status", "database_bytes", "database_sha256", "tables"
    )}, ensure_ascii=False, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
