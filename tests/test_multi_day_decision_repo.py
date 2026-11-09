import sqlite3

import pytest

from data_store.multi_day_decision_repo import (
    paired_pool_summary,
    record_outcome,
    save_decision_snapshot,
)
from data_store.schema import migrate
from data_store.source_contract_repo import upsert_contract, validation_eligibility


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    migrate(connection)
    yield connection
    connection.close()


def _snapshot(conn):
    return save_decision_snapshot(
        conn,
        trade_date="2026-10-22",
        decision_cutoff_at="2026-10-22T01:30:00+00:00",
        pool_type="research_observation",
        source_run_id="run-1",
        universe_version="universe-hash",
        framework_version="framework-v1",
        ruleset_version="rules-v1",
        config_hash="config-hash",
        source_metadata={"market_source": "fixture"},
        members=[
            {"code": "600001", "original_filter_passed": True,
             "input_snapshot": {"x": float("nan")},
             "assessment": {"score": 71}, "qualification": {"eligible": False}},
            {"code": "600002", "original_filter_passed": False},
            {"code": "600001", "original_filter_passed": False},
        ],
        lineage_status="partial",
        snapshot_id="snapshot-1",
    )


def test_freezes_unique_pool_and_marks_source_lineage_partial(conn):
    snapshot_id = _snapshot(conn)
    row = conn.execute(
        "SELECT member_count, lineage_status FROM multi_day_decision_snapshot WHERE snapshot_id=?",
        (snapshot_id,),
    ).fetchone()
    assert tuple(row) == (2, "partial")
    member = conn.execute(
        "SELECT input_snapshot_json FROM multi_day_decision_member WHERE snapshot_id=? AND code='600001'",
        (snapshot_id,),
    ).fetchone()
    assert '"x":null' in member[0]
    with pytest.raises(sqlite3.IntegrityError):
        _snapshot(conn)


def test_outcome_requires_post_cutoff_observation_and_immutable_revisions(conn):
    _snapshot(conn)
    args = dict(snapshot_id="snapshot-1", code="600001", label_status="matured",
                source_id="fixture", received_at="2026-10-23T02:00:00+00:00",
                forward_return_pct=1.2, max_drawdown_pct=-0.8,
                outcome_horizon="5d", outcome_definition="close_to_close_v1")
    with pytest.raises(ValueError, match="after the frozen decision cutoff"):
        record_outcome(**args, conn=conn, observed_at="2026-10-22T01:30:00+00:00")
    digest1 = record_outcome(**args, conn=conn, observed_at="2026-10-23T01:00:00+00:00")
    digest2 = record_outcome(**{**args, "forward_return_pct": 2.0}, conn=conn,
                             observed_at="2026-10-23T01:00:00+00:00")
    assert digest1 != digest2
    assert conn.execute(
        "SELECT COUNT(*) FROM multi_day_decision_outcome_revision WHERE snapshot_id='snapshot-1'"
    ).fetchone()[0] == 2


def test_paired_summary_uses_same_pool_and_exact_horizon_definition(conn):
    _snapshot(conn)
    common = dict(snapshot_id="snapshot-1", source_id="fixture",
                  received_at="2026-10-23T02:00:00+00:00",
                  observed_at="2026-10-23T01:00:00+00:00",
                  outcome_definition="close_to_close_v1")
    record_outcome(conn=conn, code="600001", label_status="matured",
                   forward_return_pct=2, max_drawdown_pct=-1,
                   outcome_horizon="5d", **common)
    record_outcome(conn=conn, code="600002", label_status="matured",
                   forward_return_pct=0, max_drawdown_pct=-3,
                   outcome_horizon="5d", **common)
    # Another horizon must not inflate the 5d denominator.
    record_outcome(conn=conn, code="600002", label_status="matured",
                   forward_return_pct=99, max_drawdown_pct=0,
                   outcome_horizon="20d", **common)
    summary = paired_pool_summary(conn, "snapshot-1", outcome_horizon="5d",
                                  outcome_definition="close_to_close_v1")
    assert summary["pool_n"] == 2
    assert summary["mature_n"] == 2
    assert summary["filter_pass_mature_n"] == 1
    assert summary["filter_pass_mean_forward_return_pct"] == 2
    assert summary["same_pool_mean_forward_return_pct"] == 1


def test_unverified_source_contract_fails_closed_for_confirmation(conn):
    upsert_contract(conn, source_id="sina", dataset="ohlcv_intraday",
                    contract_version="test-v1", capability_status="partial",
                    permission_status="unverified", limitations=["coverage unknown"])
    result = validation_eligibility(conn, source_id="sina", dataset="ohlcv_intraday",
                                   contract_version="test-v1")
    assert result["eligible"] is False
    assert result["reason"] == "source_or_permission_unverified"
    upsert_contract(conn, source_id="sina", dataset="ohlcv_intraday",
                    contract_version="test-v1", capability_status="available",
                    permission_status="verified", evidence_ref="ticket://approved",
                    limitations=[], checked_at="2026-10-23T00:00:00+00:00",
                    valid_until="2026-12-03T00:00:00+00:00")
    assert validation_eligibility(
        conn, source_id="sina", dataset="ohlcv_intraday", contract_version="test-v1"
    )["eligible"] is True


def test_expired_source_contract_fails_closed_for_confirmation(conn):
    upsert_contract(conn, source_id="sina", dataset="ohlcv_intraday",
                    contract_version="expired-v1", capability_status="available",
                    permission_status="verified", evidence_ref="ticket://approved",
                    checked_at="2026-10-01T00:00:00+00:00",
                    valid_until="2026-10-02T00:00:00+00:00")
    result = validation_eligibility(conn, source_id="sina", dataset="ohlcv_intraday",
                                    contract_version="expired-v1")
    assert result["eligible"] is False
    assert result["reason"] == "source_contract_expired"

