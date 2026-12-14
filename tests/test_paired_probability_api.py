"""Paired probability API persistence checks use only isolated temporary stores."""
from __future__ import annotations

import base64
from copy import deepcopy
from pathlib import Path

from analysis.research.raw_score_snapshot import build_raw_score_candidate_snapshot
from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.run_lab_server import create_research_http_app


ANCHOR = "2026-10-01T15:00:00+08:00"
ROSTER = "a" * 64
TARGET = "next_3_valid_stock_bars_v1"


def _pipeline_manifest():
    files = [{"path": "synthetic_pipeline.py", "sha256": "a" * 64}]
    result = {
        "status": "complete", "pipeline_version": "synthetic-v1",
        "expected_file_count": 1, "hashed_file_count": 1, "failures": {},
        "files": files,
    }
    result["pipeline_code_sha256"] = sha256_json({
        "version": result["pipeline_version"], "files": files,
    })
    return result


def _snapshot(method: str, raw_score: float):
    result = build_raw_score_candidate_snapshot(
        instrument_id="000001", anchor_at=ANCHOR,
        created_at="2026-10-01T15:01:00+08:00", target_version=TARGET,
        model_version=method, factor_set_version=method + "-factors",
        candidate_model_snapshot_id=method + "-model", raw_score=raw_score,
        input_refs=[{"kind": "factor_observation", "sha256": "b" * 64}],
        feature_values={"return_3d": 0.02},
        retrieval_snapshot={"status": "not_requested"},
        pipeline_manifest=_pipeline_manifest(), request_id="paired-api-synthetic",
    )
    snapshot = result["snapshot"]
    snapshot["metadata"]["universe_roster_sha256"] = ROSTER
    return {
        "record_id": snapshot["snapshot_id"], "revision": snapshot["revision"],
        "payload_sha256": sha256_json(snapshot), "payload": snapshot,
    }


def _label(*, status: str = "matured"):
    snapshot_id = "synthetic-label-source"
    payload = {
        "schema_version": 1, "revision": 1,
        "label_id": sha256_json({"snapshot_id": snapshot_id, "target_version": TARGET}),
        "snapshot_id": snapshot_id, "target_version": TARGET,
        "bar_dates": ["2026-10-02", "2026-10-05", "2026-10-06"] if status == "matured" else [],
        "bar_sha256s": ["1" * 64, "2" * 64, "3" * 64] if status == "matured" else [],
        "actual_session_span": 3 if status == "matured" else 0,
        "return_value": 0.1 if status == "matured" else None,
        "direction": "up" if status == "matured" else "unknown",
        "status": status,
        "matured_at": "2026-10-06T16:00:00+08:00" if status == "matured" else None,
        "missing_reason": None if status == "matured" else "synthetic_immature",
    }
    return {
        "record_id": payload["label_id"], "revision": 1,
        "payload_sha256": sha256_json(payload), "payload": payload,
    }


def _slot(*, label_status: str = "matured"):
    return {
        "slot_id": "slot-synthetic-1", "instrument_id": "000001",
        "anchor_at": ANCHOR, "universe_roster_sha256": ROSTER,
        "m0": _snapshot("m0", -0.4), "m1": _snapshot("m1", 0.8),
        "label": _label(status=label_status),
    }


def _payload(rows, *, created_at="2026-10-06T17:00:00+08:00"):
    return {
        "paired_experiment_id": "paired-api-synthetic-1",
        "trial_version_id": "trial-m1-synthetic", "target_version": TARGET,
        "rows": rows, "sampling_seed": 17, "created_at": created_at,
        "paired_manifest_sha256": "a" * 64,
        "trial_spec_sha256": "b" * 64,
        "universe_roster_sha256": "c" * 64,
    }


def _app(tmp_path: Path):
    token = "p" * 48
    store_root = tmp_path / "paired-knowledge-graph"
    app = create_research_http_app(
        token=token, research_root=store_root, allowed_root=tmp_path,
    )
    credential = base64.b64encode(f"research:{token}".encode()).decode()
    headers = {"Authorization": "Basic " + credential}
    return app, headers


def _post(client, headers, payload):
    return client.post(
        "/api/research/knowledge/evaluate/paired-probability",
        headers=headers, json=payload,
    )



def _persist_service_fixture(client, headers, payload):
    """Legacy persistence fixtures are direct service tests, not trusted HTTP inputs."""
    from analysis.research.paired_probability_evaluator import evaluate_paired_probability
    import json
    service = client.application.extensions["lumo_knowledge_graph_service"]
    result = evaluate_paired_probability(**payload)
    saved = service.persist_paired_probability_evaluation(result, requested_rows=payload["rows"])
    code = 409 if saved.get("status") == "conflict" else 200
    return client.application.response_class(json.dumps(saved), status=code, mimetype="application/json")


def test_paired_probability_api_requires_authentication(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    endpoint = "/api/research/knowledge/evaluate/paired-probability"
    assert client.post(endpoint, json=_payload([])).status_code == 401
    assert client.get("/api/research/knowledge/evaluations/" + "a" * 64 + "/paired-probability").status_code == 401
    assert _post(client, headers, {}).status_code == 400


def test_missing_paired_probability_report_is_unavailable(tmp_path):
    app, headers = _app(tmp_path)
    response = app.test_client().get(
        "/api/research/knowledge/evaluations/" + "a" * 64 + "/paired-probability",
        headers=headers,
    )
    assert response.status_code == 404
    assert response.get_json()["status"] == "unavailable"
    assert response.get_json()["reason"] == "paired_probability_evaluation_missing"


def test_paired_probability_persists_and_reads_complete_descriptive_report(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    response = _persist_service_fixture(client, headers, _payload([_slot()]))

    assert response.status_code == 200, response.get_json()
    payload = response.get_json()
    assert payload["status"] == "descriptive_only"
    assert payload["persisted"] is True
    assert payload["formal_chain_touched"] is False
    assert payload["metrics"]["requested_slots"] == 1
    assert payload["metrics"]["paired_scored_rows"] == 1
    assert payload["evaluation_record"]["slot_count"] == 1
    assert payload["evaluation_record"]["metadata"]["production_status"] == "research_only"
    assert payload["evaluation_record"]["metadata"]["paired_probability_report"]["paired_rows"] == payload["paired_rows"]

    read = client.get(
        f"/api/research/knowledge/evaluations/{payload['evaluation_id']}/paired-probability",
        headers=headers,
    )
    assert read.status_code == 200, read.get_json()
    assert read.get_json() == payload
    service = app.extensions["lumo_knowledge_graph_service"]
    assert service.store.count("evaluation_run") == 1


def test_paired_probability_replay_is_idempotent_and_same_id_changed_content_conflicts(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    original = _payload([_slot()])
    first = _persist_service_fixture(client, headers, original)
    replay = _persist_service_fixture(client, headers, original)
    assert first.status_code == replay.status_code == 200
    assert replay.get_json() == first.get_json()
    evaluation_id = first.get_json()["evaluation_id"]
    service = app.extensions["lumo_knowledge_graph_service"]
    assert service.store.count("evaluation_run") == 1
    assert service.store.get_record("evaluation_run", evaluation_id)["revision"] == 1

    changed = _payload([_slot()], created_at="2026-10-06T17:01:00+08:00")
    conflict = _persist_service_fixture(client, headers, changed)
    assert conflict.status_code == 409
    assert conflict.get_json()["reason"] == "evaluation_id_content_conflict"
    assert conflict.get_json()["evaluation_id"] == evaluation_id
    assert service.store.count("evaluation_run") == 1


def test_empty_and_immature_requests_keep_their_full_denominators_and_reasons(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()

    empty = _persist_service_fixture(client, headers, _payload([]))
    assert empty.status_code == 200, empty.get_json()
    empty_report = empty.get_json()
    assert empty_report["status"] == "not_evaluable"
    assert empty_report["persisted"] is True
    assert empty_report["metrics"]["requested_slots"] == 0
    assert empty_report["evaluation_record"]["slot_count"] == 0

    immature = _persist_service_fixture(client, headers, _payload([_slot(label_status="immature")]))
    assert immature.status_code == 200, immature.get_json()
    immature_report = immature.get_json()
    assert immature_report["status"] == "not_evaluable"
    assert immature_report["persisted"] is True
    assert immature_report["metrics"]["requested_slots"] == 1
    assert immature_report["evaluation_record"]["slot_count"] == 1
    assert immature_report["missing_by_reason"]["label_not_matured"] == 1
    assert immature_report["evaluation_record"]["metrics"]["missing_by_reason"]["label_not_matured"] == 1
    assert immature_report["paired_rows"][0]["label_status"] == "immature"
    assert immature_report["paired_rows"][0]["scored"] is False
    assert app.extensions["lumo_knowledge_graph_service"].store.count("evaluation_run") == 2


def test_invalid_denominator_and_evaluation_id_are_rejected_before_append(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    requested_slot = _slot()
    response = _persist_service_fixture(client, headers, _payload([requested_slot]))
    assert response.status_code == 200
    evaluation = response.get_json()
    service = app.extensions["lumo_knowledge_graph_service"]
    report = {
        key: evaluation[key] for key in (
            "schema_version", "status", "metrics", "missing_by_reason",
            "paired_rowset_sha256_by_anchor", "paired_rows", "report_sha256",
        )
    }
    bad_denominator = deepcopy(evaluation["evaluation_record"])
    bad_report = deepcopy(report)
    bad_report["metrics"]["requested_slots"] = 0
    rejected = service.persist_paired_probability_evaluation(
        {**bad_report, "evaluation_record": bad_denominator}, requested_rows=[requested_slot],
    )
    assert rejected["persisted"] is False
    assert rejected["status"] == "not_evaluable"
    assert service.store.count("evaluation_run") == 1

    mismatched_request = deepcopy(requested_slot)
    mismatched_request["slot_id"] = "different-request-slot"
    rejected = service.persist_paired_probability_evaluation(
        {**report, "evaluation_record": deepcopy(evaluation["evaluation_record"])},
        requested_rows=[mismatched_request],
    )
    assert rejected["persisted"] is False
    assert rejected["status"] == "not_evaluable"
    assert service.store.count("evaluation_run") == 1

    bad_identity = deepcopy(evaluation["evaluation_record"])
    bad_identity["evaluation_id"] = "f" * 64
    rejected = service.persist_paired_probability_evaluation(
        {**report, "evaluation_record": bad_identity}, requested_rows=[requested_slot],
    )
    assert rejected["persisted"] is False
    assert rejected["status"] == "not_evaluable"
    assert service.store.count("evaluation_run") == 1


def test_corrupt_ledger_or_report_hash_is_unavailable(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    response = _persist_service_fixture(client, headers, _payload([_slot()]))
    evaluation_id = response.get_json()["evaluation_id"]
    service = app.extensions["lumo_knowledge_graph_service"]
    original_get = service.store.get_record

    def ledger_hash_corrupted(record_type, record_id, revision=None):
        row = original_get(record_type, record_id, revision)
        if record_type == "evaluation_run" and record_id == evaluation_id and row:
            return {**row, "payload_sha256": "f" * 64}
        return row

    service.store.get_record = ledger_hash_corrupted
    read = client.get(
        f"/api/research/knowledge/evaluations/{evaluation_id}/paired-probability",
        headers=headers,
    )
    assert read.status_code == 503
    assert read.get_json()["status"] == "unavailable"
    service.store.get_record = original_get

    stored = original_get("evaluation_run", evaluation_id)
    payload = deepcopy(stored["payload"])
    report = payload["metadata"]["paired_probability_report"]
    report["paired_rows"][0]["p_eval_m1"] = 0.123
    payload["metadata"]["paired_rows"][0]["p_eval_m1"] = 0.123
    # Simulate a self-consistent outer ledger row whose embedded report digest
    # was not updated; the independent report-hash check must still reject it.
    changed_row = {**stored, "payload": payload, "payload_sha256": sha256_json(payload)}
    service.store.get_record = lambda record_type, record_id, revision=None: (
        changed_row if record_type == "evaluation_run" and record_id == evaluation_id
        else original_get(record_type, record_id, revision)
    )
    read = client.get(
        f"/api/research/knowledge/evaluations/{evaluation_id}/paired-probability",
        headers=headers,
    )
    assert read.status_code == 503
    assert read.get_json()["status"] == "unavailable"


def test_descriptive_paired_evaluation_cannot_become_promotion_evidence(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    response = _persist_service_fixture(client, headers, _payload([_slot()]))
    assert response.status_code == 200
    result = response.get_json()
    assert result["status"] == "descriptive_only"
    assert result["evaluation_record"]["metadata"]["production_status"] == "research_only"
    service = app.extensions["lumo_knowledge_graph_service"]
    evidence = service.get_factor_promotion_evidence(result["evaluation_id"])
    assert evidence["status"] == "unavailable"
    approval = service.record_factor_promotion_approval(
        result["evaluation_id"], reviewer_ref="synthetic-reviewer",
        reason="descriptive paired report is not promotion evidence",
    )
    assert approval["status"] == "unavailable"
    assert service.store.count("factor_promotion_approval") == 0
    assert service.store.count("factor_release") == 0


def _frozen_pair_manifest(anchor):
    from analysis.research.paired_trial_manifest import build_paired_sample_manifest

    ids = {"m0": "paired-m0-v1", "m1": "paired-m1-v1"}
    policy_roster = "7" * 64
    shared = {
        "fit_data_cutoff": "2099-08-01T00:00:00+08:00",
        "train_rowset_sha256": "1" * 64,
        "validation_roster_sha256": "2" * 64,
        "confirmation_roster_sha256": "3" * 64,
        "universe_roster_sha256": policy_roster,
        "paired_trial_version_ids": ids,
        "decision_cutoff_at": "2099-10-01T14:59:00+08:00",
        "horizon": 3,
    }
    one = {
        "anchor_at": "2025-01-02T15:00:00+08:00", "instrument_id": "historical:SSE:000001",
        "row_sha256": "4" * 64, "label_sha256": "5" * 64,
        "target_version": TARGET, "label_status": "matured", "feature_available": True,
        "feature_input_sha256": "6" * 64,
    }
    manifest = build_paired_sample_manifest(
        paired_experiment_id="paired-experiment-synthetic", label_version=TARGET,
        m0_rows=[one], m1_rows=[{**one, "feature_input_sha256": "8" * 64}], shared_design=shared,
    )
    assert manifest["status"] == "ready"
    return manifest, ids


def _append_frozen_trial_and_roster(service, *, side, trial_id, anchor, manifest, trial_ids):
    from copy import deepcopy
    from research.knowledge_graph.contracts import trial_spec_digest
    from research.knowledge_graph.trial_protocol import freeze_trial_spec
    from tests.test_knowledge_graph_t6_trial_protocol import _draft, _preregistration

    prereg = deepcopy(_preregistration())
    prereg.update(
        registered_at="2099-07-30T10:00:00+08:00",
        evaluation_start=anchor, evaluation_end=anchor, evaluation_anchors=[anchor],
    )
    draft = _draft(preregistration=prereg)
    draft["trial_version_id"] = trial_id
    draft["trial_id"] = "paired-experiment-synthetic"
    draft["target_version"] = TARGET
    draft["fit_data_cutoff"] = "2099-08-01T00:00:00+08:00"
    draft["factor_set_version"] = side + "-factors-v1"
    draft["feature_ids"] = (["return_3d"] if side == "m0" else ["return_3d", "industry_breadth_3d"])
    draft["factor_versions"] = ({"return_3d": "v1"} if side == "m0" else {"return_3d": "v1", "industry_breadth_3d": "v1"})
    draft["metadata"].update({
        "paired_experiment_id": manifest["paired_experiment_id"],
        "paired_role": side, "paired_trial_version_ids": trial_ids,
        "paired_model_version": side, "paired_manifest": manifest,
        "common_manifest_sha256": manifest["manifest_sha256"],
        **manifest["shared_design"],
    })
    frozen = freeze_trial_spec(draft, frozen_at="2099-07-30T10:00:00+08:00")
    trial_store = service.store.append("trial_spec", frozen)
    trial_row = service.store.get_record("trial_spec", trial_id, revision=1)

    ids = [f"synthetic:SSE:{index:04d}" for index in range(1000)]
    refs = [{"record_type": "instrument", "record_id": instrument_id, "revision": 1,
             "payload_sha256": sha256_json({"instrument_id": instrument_id}),
             "created_at": "2099-07-30T09:00:00+08:00"} for instrument_id in ids]
    body = {
        "schema_version": 1, "revision": 1, "trial_version_id": trial_id,
        "trial_spec_sha256": frozen["spec_sha256"], "anchor_at": anchor,
        "created_at": "2099-07-30T10:00:00+08:00", "sampling_seed": frozen["random_seed"],
        "universe_policy_sha256": sha256_json(manifest["shared_design"].get("universe_policy", _preregistration()["universe_policy"])),
        "source_pool_count": 1000, "eligible_pool_count": 1000, "requested_sample_size": 1000,
        "selected_count": 1000, "source_pool_sha256": sha256_json(refs),
        "eligible_pool_sha256": sha256_json(refs), "roster_sha256": "0" * 64,
        "source_pool_refs": refs, "eligible_instrument_ids": ids,
        "eligible_instrument_refs": refs, "selected_instrument_ids": ids,
        "selected_instrument_refs": refs, "status": "ready", "exclusions": {},
        "metadata": {"selection": "sha256_rank_asof", "shortfall_policy": "fail_no_top_up"},
    }
    digest_body = {key: value for key, value in body.items()
                   if key not in {"schema_version", "revision", "roster_id", "roster_sha256", "created_at"}}
    digest = sha256_json(digest_body)
    body["roster_id"] = digest
    body["roster_sha256"] = digest
    roster_store = service.store.append("universe_roster", body, pit_anchor_at=anchor)
    roster_row = service.store.get_record("universe_roster", digest, revision=1)
    return frozen, trial_row, roster_row


def _registered_app(tmp_path, *, index=True, as_of="2099-10-07T16:00:00+08:00", include_future_labels=True):
    app, headers = _app(tmp_path)
    service = app.extensions["lumo_knowledge_graph_service"]
    service._now = lambda: "2099-07-30T10:00:00+08:00"
    anchor = "2099-10-01T15:00:00+08:00"
    manifest, trial_ids = _frozen_pair_manifest(anchor)
    trials = {}
    rosters = {}
    for side in ("m0", "m1"):
        _, trials[side], rosters[side] = _append_frozen_trial_and_roster(
            service, side=side, trial_id=trial_ids[side], anchor=anchor,
            manifest=manifest, trial_ids=trial_ids,
        )
    registered = service.register_paired_cohort(
        m0_trial_version_id=trial_ids["m0"], m1_trial_version_id=trial_ids["m1"], anchor_at=anchor,
    )
    assert registered["status"] == "registered", registered
    cohort = registered["cohort"]
    canonical_anchor = cohort["slots"][0]["anchor_at"]
    attempts = {}
    for side in ("m0", "m1"):
        snapshot_result = build_raw_score_candidate_snapshot(
                instrument_id=cohort["slots"][0]["instrument_id"], anchor_at=canonical_anchor,
            created_at="2099-10-01T15:01:00+08:00", target_version=TARGET,
            model_version=side, factor_set_version=side + "-factors-v1",
            candidate_model_snapshot_id=side + "-model", raw_score=-0.4 if side == "m0" else 0.8,
            input_refs=[{"kind": "factor_observation", "sha256": "b" * 64}],
            feature_values={"return_3d": 0.02}, retrieval_snapshot={"status": "not_requested"},
            pipeline_manifest=_pipeline_manifest(), request_id="persisted-paired-" + side,
        )
        snapshot = snapshot_result["snapshot"]
        snapshot["metadata"].update({
            "paired_experiment_id": cohort["paired_experiment_id"],
            "trial_spec_sha256": cohort[side]["trial_spec_sha256"],
            "universe_roster_sha256": cohort["universe_roster_sha256"],
            "horizon": 3, "decision_cutoff_at": cohort["decision_cutoff_at"],
        })
        service.store.append("forecast_snapshot", snapshot)
        snap_row = service.store.get_record("forecast_snapshot", snapshot["snapshot_id"], revision=1)
        label = _label(status="matured" if include_future_labels else "immature")
        label["payload"]["snapshot_id"] = snapshot["snapshot_id"]
        label["payload"]["label_id"] = sha256_json({"snapshot_id": snapshot["snapshot_id"], "target_version": TARGET})
        label["record_id"] = label["payload"]["label_id"]
        if include_future_labels:
            label["payload"]["bar_dates"] = ["2099-10-02", "2099-10-04", "2099-10-06"]
            label["payload"]["bar_sha256s"] = ["1" * 64, "2" * 64, "3" * 64]
            label["payload"]["actual_session_span"] = 3
            label["payload"]["matured_at"] = "2099-10-06T16:00:00+08:00"
            label["payload"]["return_value"] = 0.1
            label["payload"]["direction"] = "up"
            label["payload"]["missing_reason"] = None
        label["payload_sha256"] = sha256_json(label["payload"])
        service.store.append("label_event", label["payload"])
        unit_id = sha256_json({"paired-test-unit": side, "slot": cohort["slots"][0]["slot_id"]})
        unit = {
            "schema_version": 1, "revision": 1, "candidate_unit_id": unit_id,
            "cohort_id": cohort["paired_experiment_id"],
            "instrument_id": cohort["slots"][0]["instrument_id"], "anchor_at": canonical_anchor,
            "target_version": TARGET, "candidate_model_snapshot_id": side + "-model",
            "created_at": "2099-10-01T15:01:00+08:00",
            "trial_version_id": cohort[side + "_trial_ref"]["record_id"],
            "trial_spec_sha256": cohort[side]["trial_spec_sha256"],
            "candidate_method_version": side, "metadata": {},
        }
        service.store.append("candidate_unit", unit)
        attempt = {
            "schema_version": 1, "revision": 1, "attempt_id": "attempt-" + side,
            "candidate_unit_id": unit_id, "retry_of": None, "status": "produced",
            "started_at": "2099-10-01T15:01:00+08:00", "created_at": "2099-10-01T15:02:00+08:00",
            "reason_codes": [], "forecast_snapshot_id": snap_row["record_id"],
            "forecast_snapshot_revision": snap_row["revision"],
            "forecast_snapshot_payload_sha256": snap_row["payload_sha256"],
        }
        service.store.append("candidate_attempt", attempt)
        attempt_row = service.store.get_record("candidate_attempt", attempt["attempt_id"], revision=1)
        attempts[side] = service._paired_record_ref(attempt_row)
    if index:
        result = service.append_paired_ledger_index(
            cohort["cohort_id"], attempt_refs_by_slot={cohort["slots"][0]["slot_id"]: attempts},
        )
        assert result["status"] == "appended", result
    service._now = lambda: as_of
    return app, headers, service, cohort, attempts


def test_api_rejects_client_forged_rows_and_has_no_http_registration_route(tmp_path):
    app, headers = _app(tmp_path)
    client = app.test_client()
    response = _post(client, headers, {"cohort_id": "x" * 64, "rows": [_slot()]})
    assert response.status_code == 400
    assert response.get_json()["reason"] == "persisted_cohort_id_required"
    assert client.post("/api/research/knowledge/paired-cohorts", headers=headers, json={}).status_code == 404
    service = app.extensions["lumo_knowledge_graph_service"]
    assert service.store.count("paired_cohort") == 0


def test_api_requires_persisted_cohort_and_unknown_denominator_is_unknown(tmp_path):
    app, headers = _app(tmp_path)
    response = _post(app.test_client(), headers, {"cohort_id": "a" * 64})
    assert response.status_code == 409
    assert response.get_json()["metrics"]["requested_slots"] is None


def test_service_registration_requires_pre_frozen_pair_metadata(tmp_path):
    app, _ = _app(tmp_path)
    service = app.extensions["lumo_knowledge_graph_service"]
    result = service.register_paired_cohort(m0_trial_version_id="missing-m0", m1_trial_version_id="missing-m1",
                                            anchor_at="2099-10-01T15:00:00+08:00")
    assert result["status"] == "not_evaluable"
    assert result["reason"] == "paired_trial_spec_missing"
    assert service.store.count("paired_cohort") == 0


def test_persistent_cohort_index_survive_service_restart_and_preserve_missing_slots(tmp_path):
    app, headers, service, cohort, _ = _registered_app(tmp_path, index=False, include_future_labels=False)
    slot = cohort["slots"][0]
    # Appending an index with no attempts keeps every frozen slot in the post-run denominator.
    appended = service.append_paired_ledger_index(cohort["cohort_id"], attempt_refs_by_slot={})
    assert appended["status"] == "appended"
    root = tmp_path / "paired-knowledge-graph"
    from research.knowledge_graph.service import KnowledgeGraphResearchService
    from research.knowledge_graph.store import KnowledgeGraphStore
    restarted = KnowledgeGraphResearchService(KnowledgeGraphStore(root, allowed_root=tmp_path))
    restarted._now = lambda: "2099-10-07T16:00:00+08:00"
    bundle = restarted.get_paired_evaluation_bundle(cohort["cohort_id"])
    assert bundle["status"] == "available", bundle
    assert bundle["index_row"]["payload"]["slot_count"] == 1000
    assert len(bundle["index_row"]["payload"]["slots"]) == len(cohort["slots"]) == 1000
    response = _post(app.test_client(), headers, {"cohort_id": cohort["cohort_id"]})
    assert response.status_code == 200
    result = response.get_json()
    assert result["status"] == "not_evaluable"
    assert result["metrics"]["requested_slots"] == 1000
    assert result["metrics"]["paired_scored_rows"] == 0


def test_api_uses_server_clock_and_future_labels_score_zero_with_full_denominator(tmp_path):
    app, headers, service, cohort, _ = _registered_app(
        tmp_path, as_of="2099-10-03T16:00:00+08:00", include_future_labels=True,
    )
    response = _post(app.test_client(), headers, {"cohort_id": cohort["cohort_id"]})
    assert response.status_code == 200, response.get_json()
    result = response.get_json()
    assert result["status"] == "not_evaluable"
    assert result["metrics"]["requested_slots"] == 1000
    assert result["metrics"]["paired_scored_rows"] == 0
    assert result["evaluation_record"]["created_at"] == service._now()
    assert result["persisted"] is True


def test_evaluation_pins_exact_index_revision_retries_and_keeps_old_revision(tmp_path):
    app, headers, service, cohort, attempts = _registered_app(
        tmp_path, include_future_labels=False,
    )
    client = app.test_client()
    endpoint = "/api/research/knowledge/evaluate/paired-probability"
    first_response = _post(client, headers, {"cohort_id": cohort["cohort_id"]})
    assert first_response.status_code == 200, first_response.get_json()
    first = first_response.get_json()
    assert first["status"] == "not_evaluable"
    assert first["persisted"] is True
    assert first["metrics"]["requested_slots"] == 1000
    assert first["metrics"]["paired_scored_rows"] == 0
    first_record = first["evaluation_record"]
    first_metadata = first_record["metadata"]
    first_index_ref = first_metadata["paired_ledger_index_ref"]
    first_index = service.store.get_record(
        "paired_ledger_index", first_index_ref["record_id"], revision=first_index_ref["revision"],
    )
    assert first_index_ref == service._paired_record_ref(first_index)
    assert first_metadata["paired_ledger_index_sha256"] == first_index["payload"]["ledger_index_sha256"]
    assert first_metadata["paired_ledger_index_id"] == first_index["payload"]["index_id"]
    assert first_metadata["ledger_index_sha256"] == first_index["payload"]["ledger_index_sha256"]

    # A retry after wall-clock time moves still resolves to the same frozen record.
    service._now = lambda: "2099-10-08T17:00:00+08:00"
    replay = _post(client, headers, {"cohort_id": cohort["cohort_id"]}).get_json()
    assert replay == first
    assert service.store.count("evaluation_run") == 1

    second_index = service.append_paired_ledger_index(
        cohort["cohort_id"], attempt_refs_by_slot={cohort["slots"][0]["slot_id"]: attempts},
    )
    assert second_index["status"] == "appended", second_index
    assert second_index["stored"]["revision"] == first_index_ref["revision"] + 1
    second_response = _post(client, headers, {"cohort_id": cohort["cohort_id"]})
    assert second_response.status_code == 200, second_response.get_json()
    second = second_response.get_json()
    assert second["persisted"] is True
    assert second["metrics"]["requested_slots"] == 1000
    assert second["metrics"]["paired_scored_rows"] == 0
    second_ref = second["evaluation_record"]["metadata"]["paired_ledger_index_ref"]
    assert second_ref["revision"] == first_index_ref["revision"] + 1
    assert second["evaluation_id"] != first["evaluation_id"]
    assert service.store.count("evaluation_run") == 2

    old_read = client.get(
        f"/api/research/knowledge/evaluations/{first['evaluation_id']}/paired-probability",
        headers=headers,
    )
    assert old_read.status_code == 200, old_read.get_json()
    old_saved = old_read.get_json()
    assert old_saved["evaluation_record"]["metadata"]["paired_ledger_index_ref"] == first_index_ref
    assert old_saved["evaluation_record"]["metadata"]["paired_ledger_index_sha256"] == first_metadata["paired_ledger_index_sha256"]
    assert old_saved["evaluation_record"]["metadata"]["ledger_index_sha256"] == first_metadata["ledger_index_sha256"]
