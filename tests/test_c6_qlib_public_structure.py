from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from research.c6_qlib_public_structure import audit_qlib_public_archive


def _bundle(tmp_path: Path, *, all_codes: tuple[str, ...] = ("000001.SZ",)) -> tuple[Path, Path]:
    payloads: dict[str, bytes] = {
        "cn_data/calendars/day.txt": b"2024-01-02\n2024-01-03\n",
        "cn_data/calendars/day_future.txt": b"2024-01-02\n2024-01-03\n",
        "cn_data/instruments/all.txt": b"".join(
            f"{code}\t2024-01-02\t2024-01-03\n".encode() for code in all_codes
        ),
        "cn_data/instruments/csi300.txt": b"000001.SZ\t2024-01-02\t2024-01-03\n",
        "cn_data/instruments/csi500.txt": b"000001.SZ\t2024-01-02\t2024-01-03\n",
        "cn_data/instruments/csi800.txt": b"000001.SZ\t2024-01-02\t2024-01-03\n",
        "cn_data/instruments/csi1000.txt": b"000001.SZ\t2024-01-02\t2024-01-03\n",
        "cn_data/instruments/st.txt": b"000001.SZ\t2024-01-02\t2024-01-03\n",
        "cn_data/stock_basic.csv": b"ts_code,name\n000001.SZ,Sample\n",
        "cn_data/features/000001.SZ/close.day.bin": b"12345678",
        "cn_data/financial/000001.SZ/pit.data": b"pit-data",
        "cn_data/financial/000001.SZ/pit.index": b"pit-index",
        "cn_data/financial/fields.json": b"{}",
        "cn_data/industry/sector.txt": b"sample\n",
        "cn_data/industry_names.json": b"{}",
    }
    archive_path = tmp_path / "cn_data.zip"
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in payloads.items():
            archive.writestr(name, content)
    entries = [
        {"path": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        for name, content in sorted(payloads.items())
    ]
    archive_bytes = archive_path.read_bytes()
    counts = {
        "calendars": 2, "features": 1, "financial": 3, "industry": 1,
        "industry_names.json": 1, "instruments": 6, "stock_basic.csv": 1,
    }
    manifest = {
        "dataset": "fixture/qlib", "file_count": len(entries),
        "uncompressed_bytes": sum(entry["size"] for entry in entries),
        "archive": {"name": archive_path.name, "bytes": len(archive_bytes),
                    "sha256": hashlib.sha256(archive_bytes).hexdigest()},
        "counts": counts, "daily_fields": ["close"], "stock_basic_count": 1,
        "daily_stock_count": 1, "pit_stock_count": 1,
        "files": entries,
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return archive_path, manifest_path


def test_reports_consistent_quarantined_structure_without_admitting_source(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path)

    result = audit_qlib_public_archive(archive, manifest)

    assert result["structure_status"] == "consistent"
    assert result["calendar"]["sessions"] == 2
    assert result["all_instruments"]["codes"] == 1
    assert result["daily_features"]["codes"] == 1
    assert result["pit_financial"]["codes"] == 1
    assert result["alerts"] == []
    assert result["source_acceptance_status"] == "not_accepted"
    assert result["forecast_effect"] == "not_confirmed"


def test_discloses_cross_table_stock_universe_gaps_instead_of_hiding_them(tmp_path: Path) -> None:
    archive, manifest = _bundle(tmp_path, all_codes=("000001.SZ", "000002.SZ"))

    result = audit_qlib_public_archive(archive, manifest)

    assert result["structure_status"] == "discrepancies_reported"
    assert "all_instrument_intervals_do_not_match_declared_daily_stock_count" in result["alerts"]
    missing_basic = result["cross_table_differences"]["all_instruments_not_in_stock_basic"]
    assert missing_basic["count"] == 1
    assert missing_basic["codes"] == ["000002.SZ"]
    assert result["source_acceptance_status"] == "not_accepted"
