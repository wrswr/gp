from __future__ import annotations

import sqlite3

from data_store import connection


def _create_forecast_track_database(path, code):
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE stock_forecast_tracks (
            id INTEGER PRIMARY KEY, code TEXT, anchor_date TEXT, created_at TEXT,
            source TEXT, direction TEXT, anchor_close REAL, target_1d REAL,
            target_2d REAL, target_3d REAL, support_price REAL,
            resistance_price REAL, summary TEXT)""")
        conn.execute(
            "INSERT INTO stock_forecast_tracks "
            "(code,anchor_date,created_at,source,direction,anchor_close,target_1d,target_2d,target_3d) "
            "VALUES (?, '2026-12-25','2026-12-25T15:06:00','composite_review','up',10,10.1,10.2,10.3)",
            (code,),
        )


def test_kronos_database_wins_over_legacy_lumo_and_chart_reads_that_database(monkeypatch, tmp_path):
    selected = tmp_path / "configured.sqlite"
    legacy = tmp_path / "legacy.sqlite"
    project_local = tmp_path / "project-data.sqlite"
    _create_forecast_track_database(selected, "600292")
    _create_forecast_track_database(legacy, "601838")
    _create_forecast_track_database(project_local, "000001")
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(selected))
    monkeypatch.setenv("LUMO_DB_PATH", str(legacy))

    from analysis import forecast_track_service, market_turnover_gate, mine_sweeper, overnight_catalyst_service

    assert connection.readonly_db_path() == selected
    assert forecast_track_service._resolve_db_path() == selected
    assert market_turnover_gate._db_path() == selected
    assert mine_sweeper._resolve_db_path() == selected
    assert overnight_catalyst_service._db_path() == selected
    assert forecast_track_service.saved_forecast_track_codes(["600292", "601838", "000001"], "2026-12-25") == ["600292"]


def test_legacy_lumo_database_path_is_used_only_when_kronos_paths_are_unset(monkeypatch, tmp_path):
    legacy = tmp_path / "legacy.sqlite"
    monkeypatch.delenv("KRONOS_SQLITE_PATH", raising=False)
    monkeypatch.delenv("KRONOS_DATA_DIR", raising=False)
    monkeypatch.setenv("LUMO_DB_PATH", str(legacy))

    assert connection.readonly_db_path() == legacy
    assert connection.db_path() == legacy


def test_kronos_data_dir_precedes_legacy_lumo_compat_path(monkeypatch, tmp_path):
    monkeypatch.delenv("KRONOS_SQLITE_PATH", raising=False)
    monkeypatch.setenv("KRONOS_DATA_DIR", str(tmp_path / "kronos"))
    monkeypatch.setenv("LUMO_DB_PATH", str(tmp_path / "legacy.sqlite"))

    expected = tmp_path / "kronos" / "lumo_data.sqlite"
    assert connection.readonly_db_path() == expected
    assert connection.db_path() == expected
