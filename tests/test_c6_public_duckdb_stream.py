import json
import hashlib
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import research_c6_public_duckdb_stream as stream


class _Cursor:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchmany(self, size):
        batch, self._rows = self._rows[:size], self._rows[size:]
        return batch


class _Connection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.closed = False

    def execute(self, query, params):
        self.calls.append((query, params))
        return _Cursor(self.rows)

    def close(self):
        self.closed = True


def test_stream_preserves_requested_zero_row_denominator_and_missing_provider_row(tmp_path, monkeypatch):
    database = tmp_path / "pinned.duckdb"
    database.write_bytes(b"fixture-db")
    expected = hashlib.sha256(database.read_bytes()).hexdigest()
    monkeypatch.setattr(stream, "EXPECTED_BYTES", database.stat().st_size)
    monkeypatch.setattr(stream, "EXPECTED_SHA256", expected)

    no_ohlc = ("CN:SZSE:000022", date(2018, 12, 26), None, None, None, None,
               10.0, 0, 0.0, 3, 0.0, 0, 0.0, False)
    db = _Connection([no_ohlc])
    connect_args = {}

    def fake_connect(*args, **kwargs):
        connect_args.update(kwargs)
        return db

    monkeypatch.setitem(__import__("sys").modules, "duckdb",
                        SimpleNamespace(connect=fake_connect))
    output = tmp_path / "rows.jsonl"
    receipt = stream.stream_rows(
        database,
        ["CN:SZSE:000022", "CN:SHSE:600000"],
        "2018-12-26", "2018-12-26", output,
    )

    emitted = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert len(emitted) == 1
    assert emitted[0]["row_data_status"] == "missing_ohlc"
    assert emitted[0]["row"]["open"] is None
    assert receipt["rows_by_security_id"] == {"CN:SHSE:600000": 0, "CN:SZSE:000022": 1}
    assert receipt["security_ids_with_zero_rows"] == ["CN:SHSE:600000"]
    assert receipt["requested_security_count"] == 2
    assert receipt["streamed_rows"] == 1
    assert receipt["acceptance_status"] == "not_accepted"
    assert db.closed
    assert connect_args["read_only"] is True
    assert connect_args["config"]["memory_limit"] == "512MB"
    assert connect_args["config"]["enable_external_access"] == "false"
    assert connect_args["config"]["threads"] == "2"


def test_stream_accepts_upstream_sse_spelling_and_preserves_it(tmp_path, monkeypatch):
    database = tmp_path / "pinned.duckdb"
    database.write_bytes(b"fixture-db")
    expected = hashlib.sha256(database.read_bytes()).hexdigest()
    monkeypatch.setattr(stream, "EXPECTED_BYTES", database.stat().st_size)
    monkeypatch.setattr(stream, "EXPECTED_SHA256", expected)
    row = ("CN:SSE:600000", date(2024, 1, 2), 10.0, 10.5, 9.8, 10.2,
           10.0, 1000, 10200.0, 3, 0.1, 1, 2.0, False)
    db = _Connection([row])
    monkeypatch.setitem(__import__("sys").modules, "duckdb",
                        SimpleNamespace(connect=lambda *args, **kwargs: db))

    output = tmp_path / "sse-rows.jsonl"
    receipt = stream.stream_rows(
        database, ["CN:SSE:600000"], "2024-01-02", "2024-01-02", output,
    )

    record = json.loads(output.read_text(encoding="utf-8").splitlines()[0])
    assert record["row"]["security_id"] == "CN:SSE:600000"
    assert receipt["rows_by_security_id"] == {"CN:SSE:600000": 1}
    assert receipt["source_authenticity"] == "not_confirmed"
    assert receipt["license_status"] == "not_confirmed"
    assert receipt["acceptance_status"] == "not_accepted"


@pytest.mark.parametrize("limit", ["0MB", "1025MB", "2GB", "unlimited"])
def test_stream_rejects_unbounded_memory_settings_before_opening_database(tmp_path, limit):
    with pytest.raises(ValueError, match="memory_limit_must_be_1_to_1024_mb"):
        stream.stream_rows(
            tmp_path / "missing.duckdb", ["CN:SZSE:000022"],
            "2018-12-26", "2018-12-26", tmp_path / "rows.jsonl", memory_limit=limit,
        )
