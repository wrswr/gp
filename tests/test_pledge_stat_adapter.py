from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from data_store import pledge_stat_repo
from data_store import schema as schema_module
from data_store import tushare_corporate_action_adapter as adapter_module
from data_store.schema import migrate
from data_store.source_rights_gate import DEFAULT_REGISTRY_PATH, SourceRightsBlocked, check_source_rights


@pytest.fixture
def conn():
    database = sqlite3.connect(":memory:", isolation_level=None)
    migrate(database)
    yield database
    database.close()


def _row(**overrides):
    result = {
        "ts_code": "600460.SH",
        "end_date": "20261225",
        "pledge_count": 4,
        "unrest_pledge": 120.5,
        "rest_pledge": 20.25,
        "total_share": 1000.0,
        "pledge_ratio": 14.075,
    }
    result.update(overrides)
    return result


def _adapter_for(frame, monkeypatch, calls=None):
    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(adapter_module, "_receipt_timestamp_now", lambda: "2026-12-27T08:00:00.000000Z")

    class Client:
        def pledge_stat(self, **params):
            if calls is not None:
                calls.append(params)
            return frame

    return adapter_module.TushareCorporateActionAdapter(client_factory=Client)


def test_pledge_stat_uses_documented_request_and_persists_structured_units(conn, monkeypatch):
    calls = []
    adapter = _adapter_for(pd.DataFrame([_row()]), monkeypatch, calls)
    result = adapter.collect_pledge_stat(
        "600460", end_date="2026-12-25", conn=conn,
    )

    assert calls == [{"ts_code": "600460.SH", "end_date": "20261225"}]
    assert result["status"] == "observed"
    saved = pledge_stat_repo.read_as_of("600460.SH", "2026-12-27", conn=conn)
    assert saved["coverage_complete"] == 0
    assert saved["reason_code"] == "provider_rows_received_coverage_not_proven"
    assert saved["rows"] == [{
        "ts_code": "600460.SH", "end_date": "2026-12-25", "pledge_count": 4,
        "unrest_pledge": 120.5, "rest_pledge": 20.25, "total_share": 1000.0,
        "pledge_ratio": 14.075,
        "raw_payload_json": '{"end_date":"20261225","pledge_count":4,"pledge_ratio":14.075,"rest_pledge":20.25,"total_share":1000.0,"ts_code":"600460.SH","unrest_pledge":120.5}',
    }]


def test_pledge_stat_is_idempotent_and_conflicting_same_observation_is_rejected(conn, monkeypatch):
    frames = [pd.DataFrame([_row()]), pd.DataFrame([_row(pledge_ratio=14.1)])]

    class Client:
        def pledge_stat(self, **_params):
            return frames.pop(0)

    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(adapter_module, "_receipt_timestamp_now", lambda: "2026-12-27T08:00:00.000000Z")
    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=Client)
    args = {"ts_code": "600460.SH", "end_date": "20261225", "conn": conn}
    first = adapter.collect_pledge_stat(**args)
    # Same observation identity and payload is returned from repository replay.
    same = pledge_stat_repo.append_observation(
        code="600460", query_end_date="20261225", source_id="tushare_pro",
        source_contract_version=adapter_module.CONTRACT_VERSION,
        received_at="2026-12-27T16:00:00+08:00", data_status="observed", rows=[_row()],
        reason_code="provider_rows_received_coverage_not_proven", source_payload={"rows": [_row()]}, conn=conn,
    )
    assert same["status"] == "duplicate"
    assert first["observation_id"] == same["observation_id"]
    with pytest.raises(pledge_stat_repo.PledgeStatObservationConflict):
        adapter.collect_pledge_stat(**args)


def test_empty_response_is_unverified_and_does_not_fall_back_to_old_complete_values(conn, monkeypatch):
    adapter = _adapter_for(pd.DataFrame(columns=list(_row())), monkeypatch)
    adapter.collect_pledge_stat(
        "600460", end_date="20261225", conn=conn,
    )
    latest = pledge_stat_repo.read_as_of("600460", "2026-12-27", conn=conn)
    assert latest["data_status"] == "unverified"
    assert latest["coverage_complete"] == 0
    assert latest["rows"] == []
    assert latest["reason_code"] == "provider_empty_response_without_coverage_manifest"


def test_as_of_read_filters_statistics_date_and_receive_time(conn):
    pledge_stat_repo.append_observation(
        code="600460", query_end_date="2026-12-25", source_id="tushare_pro",
        source_contract_version="test-v1", received_at="2026-12-26T10:00:00+08:00",
        data_status="observed", rows=[_row()], source_payload={"rows": [_row()]}, conn=conn,
    )
    assert pledge_stat_repo.read_as_of("600460", "2026-12-25", conn=conn) is None
    assert pledge_stat_repo.read_as_of("600460", "2026-12-26", conn=conn) is not None

    pledge_stat_repo.append_observation(
        code="600460", query_end_date="2026-12-27", source_id="tushare_pro",
        source_contract_version="test-v1", received_at="2026-12-28T08:00:00+08:00",
        data_status="observed", rows=[_row(end_date="20261227")], source_payload={"late": True}, conn=conn,
    )
    assert pledge_stat_repo.read_as_of("600460", "2026-12-27", conn=conn)["query_end_date"] == "2026-12-25"
    assert pledge_stat_repo.read_as_of("600460", "2026-12-28", conn=conn)["query_end_date"] == "2026-12-27"


@pytest.mark.parametrize("bad_code", ["600460.SZ", "60046", "x600460", "600460.SH.extra"])
def test_wrong_security_identity_is_rejected_before_provider_construction(bad_code, monkeypatch):
    built = []
    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=lambda: built.append(True))
    with pytest.raises(adapter_module.CorporateActionContractError):
        adapter.collect_pledge_stat(
        bad_code, end_date="20261225",
        )
    assert built == []


def test_invalid_query_date_is_rejected_before_provider_construction(monkeypatch):
    built = []
    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=lambda: built.append(True))
    with pytest.raises(adapter_module.CorporateActionContractError, match="end_date_invalid"):
        adapter.collect_pledge_stat("600460", end_date="2026-02-30")
    assert built == []


@pytest.mark.parametrize("bad_row,reason", [
    ({"ts_code": "600460.SZ"}, "provider_security_identity_mismatch"),
    ({"ts_code": "600460"}, "provider_security_identity_mismatch"),
    ({"end_date": "20261226"}, "provider_end_date_mismatch"),
    ({"pledge_count": 1.5}, "pledge_count_must_be_integer"),
    ({"pledge_ratio": 100.1}, "pledge_ratio_invalid"),
])
def test_bad_provider_rows_are_rejected(bad_row, reason, conn, monkeypatch):
    adapter = _adapter_for(pd.DataFrame([_row(**bad_row)]), monkeypatch)
    with pytest.raises((adapter_module.CorporateActionContractError, ValueError), match=reason):
        adapter.collect_pledge_stat(
            "600460", end_date="20261225", conn=conn,
        )
    assert conn.execute("SELECT COUNT(*) FROM tushare_pledge_stat_observation").fetchone()[0] == 0


def test_provider_must_return_the_exact_requested_statistics_date(conn, monkeypatch):
    adapter = _adapter_for(pd.DataFrame([_row(end_date="20261224")]), monkeypatch)
    with pytest.raises(adapter_module.CorporateActionContractError, match="provider_end_date_mismatch"):
        adapter.collect_pledge_stat(
            "600460", end_date="20261225", conn=conn,
        )
    assert conn.execute("SELECT COUNT(*) FROM tushare_pledge_stat_observation").fetchone()[0] == 0


def test_precision_as_of_does_not_include_response_received_after_freeze(conn):
    pledge_stat_repo.append_observation(
        code="600460", query_end_date="2026-12-27", source_id="tushare_pro",
        source_contract_version="test-v1", received_at="2026-12-27T22:01:00+08:00",
        data_status="observed", rows=[_row(end_date="20261227")], source_payload={"late": True}, conn=conn,
    )
    assert pledge_stat_repo.read_as_of("600460", "2026-12-27T22:00:00+08:00", conn=conn) is None
    assert pledge_stat_repo.read_as_of("600460", "2026-12-27T22:02:00+08:00", conn=conn) is not None


def test_real_provider_path_stamps_receipt_after_response_and_rejects_caller_backdating(conn, monkeypatch):
    from datetime import datetime, timezone

    from data_store import akshare_adapter, tushare_client

    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tushare_client, "_load_token", lambda: "offline-test-token")
    calls = []

    def isolated(name, args, kwargs, deadline_at, *, module_name):
        calls.append((name, args[1], dict(args[2])))
        return pd.DataFrame([_row()])

    monkeypatch.setattr(akshare_adapter.AkshareAdapter, "_call_default_provider_isolated", staticmethod(isolated))
    adapter = adapter_module.TushareCorporateActionAdapter()
    before = datetime.now(timezone.utc)
    saved = adapter.collect_pledge_stat("600460", end_date="20261225", conn=conn)
    after = datetime.now(timezone.utc)
    row = conn.execute(
        "SELECT received_at FROM tushare_pledge_stat_observation WHERE observation_id=?",
        (saved["observation_id"],),
    ).fetchone()
    received = datetime.fromisoformat(row[0].replace("Z", "+00:00"))
    assert calls == [("_tushare_endpoint_call", "pledge_stat", {"ts_code": "600460.SH", "end_date": "20261225"})]
    assert before <= received <= after
    with pytest.raises(TypeError, match="unexpected keyword argument 'received_at'"):
        adapter.collect_pledge_stat(
            "600460", end_date="20261225", received_at="2020-01-01T00:00:00+08:00", conn=conn,
        )


def test_legacy_collect_code_rejects_pledge_stat_exact_date_dataset_before_client_creation():
    built = []
    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=lambda: built.append(True))
    with pytest.raises(adapter_module.CorporateActionContractError, match="pledge_stat_requires_exact_date_entrypoint"):
        adapter.collect_code(
            "600460", "pledge_stat", start_date="2026-12-01", end_date="2026-12-25",
            received_at="2026-12-27T16:00:00+08:00",
        )
    assert built == []


def test_rights_denial_happens_before_client_construction():
    decision = check_source_rights(
        "tushare_pro", "corporate_actions", "historical_research", frequency="snapshot",
        operations=("data_access", "local_storage"), registry_path=DEFAULT_REGISTRY_PATH,
    )
    assert decision.allowed is False
    built = []
    adapter = adapter_module.TushareCorporateActionAdapter(client_factory=lambda: built.append(True))
    with pytest.raises(SourceRightsBlocked):
        adapter.collect_pledge_stat(
            "600460", end_date="20261225",
        )
    assert built == []


def test_missing_tushare_credentials_blocks_default_provider_before_request(monkeypatch):
    from data_store import tushare_client

    monkeypatch.setattr(adapter_module, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tushare_client, "_load_token", lambda: "")
    adapter = adapter_module.TushareCorporateActionAdapter()
    with pytest.raises(adapter_module.CorporateActionContractError, match="credentials_not_configured"):
        adapter.collect_pledge_stat("600460", end_date="20261225")


def test_migration_53_is_additive_and_keeps_old_event_rows_and_constraints():
    database = sqlite3.connect(":memory:", isolation_level=None)
    try:
        version_52 = next(sql for version, sql in schema_module._MIGRATIONS if version == 52)
        schema_module.execute_statements(database, version_52)
        database.execute("CREATE TABLE schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        database.execute("INSERT INTO schema_version VALUES(52,'2026-12-27T00:00:00+00:00')")
        database.execute(
            """INSERT INTO corporate_action_observation
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("old-observation", "600460", "pledge_detail", "tushare_pro", "legacy-v1", None, None,
             "2026-12-27T08:00:00.000000Z", "not_covered", 0, 0, "a" * 64, "legacy", "{}"),
        )
        migrate(database)
        assert database.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == 53
        assert database.execute("SELECT dataset FROM corporate_action_observation").fetchone()[0] == "pledge_detail"
        assert database.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tushare_pledge_stat_row'"
        ).fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            database.execute(
                """INSERT INTO corporate_action_observation
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ("bad-old-schema", "600460", "pledge_stat", "tushare_pro", "v", None, None,
                 "2026-12-27T08:00:00.000000Z", "observed", 0, 0, "b" * 64, None, "{}"),
            )
    finally:
        database.close()


def test_new_pledge_stat_observations_are_immutable(conn):
    saved = pledge_stat_repo.append_observation(
        code="600460", query_end_date="20261225", source_id="tushare_pro",
        source_contract_version="test-v1", received_at="2026-12-27T16:00:00+08:00",
        data_status="observed", rows=[_row()], source_payload={"rows": [_row()]}, conn=conn,
    )
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("UPDATE tushare_pledge_stat_row SET pledge_ratio=0 WHERE observation_id=?", (saved["observation_id"],))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        conn.execute("DELETE FROM tushare_pledge_stat_observation WHERE observation_id=?", (saved["observation_id"],))
