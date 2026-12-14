from __future__ import annotations

import sqlite3

from scripts.audit_review_data_gaps import _selected_batch_bar_stats


def test_selected_batch_bar_stats_counts_batches_across_distinct_contracts():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE ohlcv_observation_batch (
            batch_id TEXT PRIMARY KEY, adjustment_contract_id TEXT
        );
        CREATE TABLE ohlcv_observation_bar (
            batch_id TEXT, ts TEXT
        );
        INSERT INTO ohlcv_observation_batch VALUES
            ('selected-a', 'contract-a'), ('selected-b', 'contract-b'),
            ('unselected', 'contract-a');
        INSERT INTO ohlcv_observation_bar VALUES
            ('selected-a', '2026-11-20 00:00:00'),
            ('selected-b', '2026-11-19 00:00:00'),
            ('selected-b', '2026-11-20 00:00:00'),
            ('unselected', '2026-11-20 00:00:00');
    """)

    stats = _selected_batch_bar_stats(conn, ["selected-a", "selected-b"])

    assert stats == {
        "selected-a": (1, "2026-11-20 00:00:00"),
        "selected-b": (2, "2026-11-20 00:00:00"),
    }
    conn.close()
