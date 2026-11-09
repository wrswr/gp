from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from research.c6_public_parquet_audit import AuditError, audit_parquet_tree, verify_extraction_manifest


def _write_parquet(con, path: Path, select_sql: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    escaped = str(path).replace("'", "''")
    con.execute(f"COPY ({select_sql}) TO '{escaped}' (FORMAT PARQUET)")


def _fixture_tree(tmp_path: Path) -> tuple[Path, Path]:
    extracted = tmp_path / "extracted"
    raw = extracted / "raw"
    con = duckdb.connect()
    _write_parquet(con, raw / "bars_daily" / "CN_SSE_600001.parquet", """
        SELECT * FROM (VALUES
          ('2024-01-02','sh.600001','10','11','9','10','10','100','1000','1','0'),
          ('2024-01-03','sh.600001','10','11','9','10','10','','','1','0')
        ) AS t(date,code,open,high,low,close,preclose,volume,amount,tradestatus,isST)
    """)
    _write_parquet(con, raw / "bars_daily" / "CN_SSE_600002.parquet", """
        SELECT CAST(NULL AS VARCHAR) date, CAST(NULL AS VARCHAR) code,
          CAST(NULL AS VARCHAR) open, CAST(NULL AS VARCHAR) high,
          CAST(NULL AS VARCHAR) low, CAST(NULL AS VARCHAR) close,
          CAST(NULL AS VARCHAR) preclose, CAST(NULL AS VARCHAR) volume,
          CAST(NULL AS VARCHAR) amount, CAST(NULL AS VARCHAR) tradestatus,
          CAST(NULL AS VARCHAR) isST WHERE false
    """)
    _write_parquet(con, raw / "trade_calendar" / "trade_calendar.parquet", """
        SELECT * FROM (VALUES ('2024-01-02','1'),('2024-01-03','1'))
        AS t(calendar_date,is_trading_day)
    """)
    _write_parquet(con, raw / "index_daily" / "sh_000001.parquet", """
        SELECT * FROM (VALUES ('2024-01-02','sh.000001')) AS t(date,code)
    """)
    _write_parquet(con, raw / "industry_snapshots" / "industry_monthly.parquet", """
        SELECT * FROM (VALUES ('sh.600001','2024-01-31','test')) AS t(code,snapshot_date,industry)
    """)
    _write_parquet(con, raw / "adj_factors" / "factor.parquet", """
        SELECT * FROM (VALUES ('sh.600001','2024-01-02','1.0'))
        AS t(code,dividOperateDate,adjustFactor)
    """)
    con.close()
    entries = []
    for path in sorted(raw.rglob("*.parquet")):
        entries.append({
            "path": path.relative_to(extracted).as_posix(),
            "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    manifest = {
        "schema": "test-manifest-v1", "archive_sha256": "a" * 64,
        "archive_size_bytes": 1, "parquet_files": len(entries),
        "expanded_bytes": sum(entry["size"] for entry in entries), "files": entries,
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return extracted, manifest_path


def test_audit_keeps_empty_partitions_and_reports_incomplete_trading_rows(tmp_path: Path) -> None:
    extracted, manifest = _fixture_tree(tmp_path)

    result = audit_parquet_tree(extracted, manifest)

    assert result["daily_bars"]["files"] == 2
    assert result["daily_bars"]["files_with_rows"] == 1
    assert result["daily_bars"]["empty_files"] == 1
    assert result["daily_bars"]["rows"] == 2
    assert result["daily_bars"]["invalid_volume_or_amount"] == 1
    assert result["daily_bars"]["blank_values_marked_trading"] == 1
    assert result["daily_bars"]["duplicate_code_date_groups"] == 0
    assert result["daily_bars"]["bar_rows_outside_trading_calendar"] == 0
    assert result["resources"] == {"duckdb_memory_limit": "512MB", "duckdb_threads": 1}
    assert result["use_class"] == "research_only_not_product_source_approval"


def test_manifest_verification_refuses_tampered_and_unmanifested_parquet(tmp_path: Path) -> None:
    extracted, manifest = _fixture_tree(tmp_path)
    target = extracted / "raw" / "bars_daily" / "CN_SSE_600001.parquet"
    target.write_bytes(target.read_bytes() + b"tamper")
    with pytest.raises(AuditError, match="MANIFEST_FILE_SIZE_MISMATCH"):
        verify_extraction_manifest(extracted, manifest)

    extracted2, manifest2 = _fixture_tree(tmp_path / "second")
    extra = extracted2 / "raw" / "bars_daily" / "unmanifested.parquet"
    extra.write_bytes((extracted2 / "raw" / "bars_daily" / "CN_SSE_600001.parquet").read_bytes())
    with pytest.raises(AuditError, match="PARQUET_FILE_INVENTORY_MISMATCH"):
        verify_extraction_manifest(extracted2, manifest2)


def test_audit_refuses_unbounded_or_malformed_memory_limit(tmp_path: Path) -> None:
    extracted, manifest = _fixture_tree(tmp_path)
    with pytest.raises(AuditError, match="MEMORY_LIMIT_FORMAT_INVALID"):
        audit_parquet_tree(extracted, manifest, memory_limit="unlimited")
