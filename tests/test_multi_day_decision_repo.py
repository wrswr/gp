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


def _snapshot(conn, *, snapshot_id="snapshot-1", manifest=None):
    from data_store.multi_day_decision_repo import payload_hash

    source_metadata = {"market_source": "fixture"}
    if manifest is not None:
        source_metadata.update(scorer_manifest=manifest, scorer_manifest_hash=payload_hash(manifest))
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
        source_metadata=source_metadata,
        members=[
            {"code": "600001", "original_filter_passed": True,
             "input_snapshot": {"x": float("nan")},
             "assessment": {"score": 71}, "qualification": {"eligible": False}},
            {"code": "600002", "original_filter_passed": False},
            {"code": "600001", "original_filter_passed": False},
        ],
        lineage_status="partial",
        snapshot_id=snapshot_id,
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


def test_scorer_manifest_is_stable_versioned_and_kept_with_each_snapshot(conn):
    import json
    from copy import deepcopy

    from data_store.multi_day_decision_repo import payload_hash
    from webui.services.formal_factor_release_service import build_review_scorer_manifest

    release = {
        "status": "ready", "revision": 3, "approval_id": "approval-1",
        "created_at": "2026-10-20T12:00:00Z", "rollback_to": 1,
        "model_snapshot_id": "model-1", "model_payload_sha256": "a" * 64,
        "score_mapping": {"version": "v1", "slope": 1.2},
    }
    manifest = build_review_scorer_manifest(release)
    digest = payload_hash(manifest)
    assert digest == payload_hash(build_review_scorer_manifest({
        **dict(reversed(list(release.items()))), "display_note": "different text",
        "request_id": "new request", "selected_at": "2026-10-22T12:00:00Z",
    }))
    for change in (
        {"revision": 4}, {"model_payload_sha256": "b" * 64},
        {"score_mapping": {**release["score_mapping"], "slope": 1.5}},
    ):
        assert digest != payload_hash(build_review_scorer_manifest({**deepcopy(release), **change}))

    _snapshot(conn, manifest=manifest)
    new_manifest = build_review_scorer_manifest({**release, "revision": 4, "rollback_to": 3})
    _snapshot(conn, snapshot_id="snapshot-2", manifest=new_manifest)
    rows = conn.execute(
        "SELECT snapshot_id, source_metadata_json FROM multi_day_decision_snapshot ORDER BY snapshot_id"
    ).fetchall()
    assert len(rows) == 2
    for row, expected in zip(rows, (manifest, new_manifest)):
        metadata = json.loads(row["source_metadata_json"])
        assert metadata["scorer_manifest"] == expected
        assert metadata["scorer_manifest_hash"] == payload_hash(expected)


def test_release_intervals_use_ledger_time_and_rollback_preserves_original_snapshot(conn, tmp_path, monkeypatch):
    import json
    from research.knowledge_graph.service import KnowledgeGraphResearchService
    from research.knowledge_graph.store import KnowledgeGraphStore
    from webui.services.formal_factor_release_service import build_review_scorer_manifest

    store = KnowledgeGraphStore(tmp_path / "research", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    approval_id = "a" * 64
    monkeypatch.setattr(service, "get_factor_promotion_approval", lambda _: {
        "status": "approved", "approval": {"model_snapshot_id": "model-1"},
    })
    monkeypatch.setattr(service, "_load_candidate_model_snapshot", lambda *args, **kwargs: (
        {"metadata": {}, "weights": {}}, None,
    ))
    store.append("factor_release", {
        "schema_version": 1, "revision": 1, "release_id": "daily-direction",
        "approval_id": approval_id, "rollback_to": None, "operator_ref": "test",
        "reason": "fixture", "created_at": "2026-01-01T00:00:00Z",
    })
    first = store.get_record("factor_release", "daily-direction", 1)
    before = service.get_daily_factor_release(selected_at="2026-01-01T00:00:00Z")
    assert before["revision"] == 0
    active = service.get_daily_factor_release(selected_at=first["created_at"])
    assert active["revision"] == 1
    assert active["effective_interval"]["effective_to"] is None
    manifest = build_review_scorer_manifest({**active["release"], **active})
    _snapshot(conn, manifest=manifest)
    assert service.change_daily_factor_release(
        expected_revision=1, rollback_to=0, operator_ref="test", reason="fixture rollback",
    )["status"] == "recorded"
    second = store.get_record("factor_release", "daily-direction", 2)
    historical = service.get_daily_factor_release(selected_at=first["created_at"])
    rolled_back = service.get_daily_factor_release(selected_at=second["created_at"])
    assert historical["revision"] == 1
    assert historical["effective_interval"]["effective_to"] == rolled_back["effective_interval"]["effective_from"]
    assert rolled_back["status"] == "baseline" and rolled_back["revision"] == 2
    assert rolled_back["release"]["rollback_to"] == 0
    stored = conn.execute("SELECT source_metadata_json FROM multi_day_decision_snapshot").fetchone()
    assert json.loads(stored[0])["scorer_manifest"] == manifest


def test_release_reader_observes_approved_publish_conflict_and_rollback(tmp_path, monkeypatch):
    import json
    from research.knowledge_graph.service import KnowledgeGraphResearchService
    from research.knowledge_graph.store import KnowledgeGraphStore
    from webui.services import knowledge_graph_application_service
    from webui.services.formal_factor_release_service import resolve_daily_factor_release

    store = KnowledgeGraphStore(tmp_path / "research", allowed_root=tmp_path)
    service = KnowledgeGraphResearchService(store)
    approvals = {
        ref * 64: {"approval_id": ref * 64, "model_snapshot_id": model,
                   "model_payload_sha256": ref * 64}
        for ref, model in (("a", "model-a"), ("b", "model-b"))
    }
    mapping = {"rule_id": "bounded_logit_delta_v1", "version": "mapping-v1", "baseline_score_contract": "baseline-v1",
               "slope": 1, "center": 0, "max_abs_delta": 2}
    monkeypatch.setattr(service, "get_factor_promotion_approval", lambda key: (
        {"status": "approved", "approval": approvals[key]} if key in approvals else {"status": "unavailable"}
    ))
    monkeypatch.setattr(service, "_load_candidate_model_snapshot", lambda *args, **kwargs: (
        {"weights": {}, "metadata": {"formal_score_mapping": mapping}}, None,
    ))

    def dispatch(**request):
        assert request["path"] == "/api/research/knowledge/factor-release"
        return 200, {}, json.dumps(service.get_daily_factor_release()).encode("utf-8")

    monkeypatch.setattr(knowledge_graph_application_service, "dispatch", dispatch)
    def read():
        return resolve_daily_factor_release(user_root=tmp_path, token="t" * 32)

    def write(revision, **kwargs):
        return service.change_daily_factor_release(
            expected_revision=revision, operator_ref="test", reason="fixture", **kwargs,
        )

    assert read()["revision"] == 0
    assert write(0, approval_id="c" * 64)["status"] == "unavailable"
    assert write(0, approval_id="a" * 64)["status"] == "recorded"
    first = read()
    assert first["status"] == "ready" and first["revision"] == 1
    assert first["model_snapshot_id"] == "model-a"
    assert first["model_payload_sha256"] == "a" * 64
    assert first["score_mapping"] == mapping
    assert write(0, approval_id="b" * 64)["status"] == "conflict"

    assert write(1, approval_id="b" * 64)["status"] == "recorded"
    assert read()["model_snapshot_id"] == "model-b"
    entry = approvals.pop("b" * 64)
    assert read()["status"] == "unavailable"
    approvals["b" * 64] = entry

    assert write(2, rollback_to=1)["status"] == "recorded"
    restored = read()
    assert restored["revision"] == 3 and restored["rollback_to"] == 1
    assert restored["model_snapshot_id"] == first["model_snapshot_id"]
    assert restored["score_mapping"] == first["score_mapping"]
    assert write(3, rollback_to=0)["status"] == "recorded"
    baseline = read()
    assert baseline["status"] == "baseline" and baseline["revision"] == 4
    assert store.get_record("factor_release", "daily-direction", 1)["payload"]["approval_id"] == "a" * 64

    rows = list(store.iter_records("factor_release", record_id="daily-direction"))
    rows[-1]["payload_sha256"] = "f" * 64
    monkeypatch.setattr(store, "iter_records", lambda *args, **kwargs: iter(rows))
    assert read()["status"] == "unavailable"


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

