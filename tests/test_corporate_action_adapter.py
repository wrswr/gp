from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from data_store.schema import migrate
from data_store import corporate_action_repo as repo
from data_store import tushare_corporate_action_adapter as adapter_module
from data_store.source_rights_gate import DEFAULT_REGISTRY_PATH, SourceRightsBlocked, check_source_rights


@pytest.fixture
def conn():
    database = sqlite3.connect(":memory:", isolation_level=None)
    migrate(database)
    yield database
    database.close()


def _base(**overrides):
    value = {
        "code": "600460",
        "dataset": "pledge_detail",
        "source_id": "tushare_pro",
        "source_contract_version": "unverified-test-contract",
        "received_at": "2026-12-27T16:00:00+08:00",
        "data_status": "not_covered",
        "coverage_complete": False,
        "reason_code": "rights_not_confirmed",
    }
    value.update(overrides)
    return value


def test_not_covered_is_distinct_from_verified_empty(conn):
    not_covered = repo.append_snapshot(**_base(), conn=conn)
    latest = repo.read_latest_observation("600460", "pledge_detail", conn=conn)

    assert not_covered["status"] == "not_covered"
    assert latest["data_status"] == "not_covered"
    assert latest["coverage_complete"] == 0
    with pytest.raises(ValueError, match="verified_empty_requires_complete_zero_row_coverage"):
        repo.append_snapshot(**_base(data_status="verified_empty"), conn=conn)

    verified = repo.append_snapshot(**_base(
        data_status="verified_empty", coverage_complete=True,
        received_at="2026-12-27T16:01:00+08:00", reason_code=None,
    ), conn=conn)
    assert verified["status"] == "verified_empty"


def test_structured_event_preserves_units_and_observation_is_immutable(conn):
    row = {
        "code": "600460", "dataset": "pledge_detail", "event_kind": "pledge_record",
        "event_date": "20261220", "source_record_id": "record-hash",
        "quantity_value": 123.5, "quantity_unit": "10k_shares",
        "ratio_value": 4.2, "ratio_unit": "percent",
        "raw_payload": {"pledged_amount": 123.5, "p_total_ratio": 4.2},
    }
    saved = repo.append_snapshot(**_base(
        data_status="observed", coverage_complete=False, rows=[row],
        source_payload={"rows": [row]}, reason_code="coverage_not_proven",
    ), conn=conn)
    event = conn.execute(
        "SELECT quantity_value,quantity_unit,ratio_value,ratio_unit,event_date "
        "FROM corporate_action_event WHERE observation_id=?",
        (saved["observation_id"],),
    ).fetchone()

    assert event == (123.5, "10k_shares", 4.2, "percent", "2026-12-20")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute(
            "UPDATE corporate_action_event SET quantity_value=0 WHERE observation_id=?",
            (saved["observation_id"],),
        )


def test_duplicate_snapshot_is_idempotent_and_conflicting_replay_is_rejected(conn):
    args = _base(data_status="observed", coverage_complete=False, rows=[{
        "event_kind": "holder_reduction", "quantity_value": 10,
        "quantity_unit": "unverified", "raw_payload": {"change_vol": 10},
    }])
    first = repo.append_snapshot(**args, conn=conn)
    duplicate = repo.append_snapshot(**args, conn=conn)
    assert duplicate["status"] == "duplicate"

    changed = {**args, "source_payload": {"different": True}}
    with pytest.raises(repo.CorporateActionObservationConflict):
        repo.append_snapshot(**changed, conn=conn)


def test_tushare_corporate_actions_requires_written_scope_before_client_construction():
    decision = check_source_rights(
        "tushare_pro", "corporate_actions", "historical_research",
        frequency="snapshot", operations=("data_access", "local_storage"),
        registry_path=DEFAULT_REGISTRY_PATH,
    )
    assert decision.allowed is False

    built = []
    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=lambda: built.append(True))
    with pytest.raises(SourceRightsBlocked):
        adapter.collect_code(
            "600460", "pledge_detail", start_date="2026-01-01",
            end_date="2026-12-27", received_at="2026-12-27T16:00:00+08:00",
        )
    assert built == []


def test_tushare_missing_token_blocks_after_explicit_test_rights(monkeypatch):
    from data_store import tushare_client

    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tushare_client, "_load_token", lambda: "")
    adapter = adapter_module.TushareCorporateActionAdapter()
    with pytest.raises(adapter_module.CorporateActionContractError, match="credentials_not_configured"):
        adapter.collect_code(
            "600460", "pledge_detail", start_date="2026-01-01",
            end_date="2026-12-27", received_at="2026-12-27T16:00:00+08:00",
        )


def test_empty_provider_frame_is_unverified_not_no_events(conn, monkeypatch):
    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)

    class Client:
        def pledge_detail(self, **_kwargs):
            return pd.DataFrame(columns=["ts_code", "ann_date", "end_date", "pledged_amount", "p_total_ratio"])

    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=Client)
    result = adapter.collect_code(
        "600460", "pledge_detail", start_date="2026-01-01", end_date="2026-12-27",
        received_at="2026-12-27T16:00:00+08:00", conn=conn,
    )
    latest = repo.read_latest_observation("600460", "pledge_detail", conn=conn)

    assert result["status"] == "unverified"
    assert latest["data_status"] == "unverified"
    assert latest["coverage_complete"] == 0
    assert latest["reason_code"] == "provider_empty_response_without_coverage_manifest"


def test_holdertrade_quantity_unit_stays_unverified(conn, monkeypatch):
    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)

    class Client:
        def stk_holdertrade(self, **_kwargs):
            return pd.DataFrame([{
                "ts_code": "600460.SH", "ann_date": "20261220", "in_de": "DE",
                "change_vol": 100,
            }])

    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=Client)
    result = adapter.collect_code(
        "600460", "stk_holdertrade", start_date="2026-01-01", end_date="2026-12-27",
        received_at="2026-12-27T16:00:00+08:00", conn=conn,
    )
    row = conn.execute(
        "SELECT event_kind,quantity_value,quantity_unit,ratio_unit FROM corporate_action_event"
    ).fetchone()

    assert result["status"] == "observed"
    assert row == ("holder_reduction", 100.0, "unverified", "unverified")
