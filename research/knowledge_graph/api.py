"""Research-only Flask blueprint mounted by the main application when enabled."""
from __future__ import annotations

import base64
import binascii
import sqlite3
from typing import Callable

from .retrieval import RetrievalPolicy
from .service import (
    ForecastRunPersistenceError, ForecastRunReadError, ForecastSnapshotReadError,
    KnowledgeGraphResearchService,
)
from .store import KnowledgeGraphStore, StorageBoundaryError


def create_blueprint(service: KnowledgeGraphResearchService, *, authorize_request: Callable[[], bool]):
    """Return the authenticated research surface for the main application.

    The formal scoring/recommendation chain remains untouched. The host must
    inject its own authorizer; runtime records are kept in the configured
    research data volume rather than beside source files.
    """
    if not isinstance(service, KnowledgeGraphResearchService) or not callable(authorize_request):
        raise ValueError("isolated_service_and_host_authorizer_required")
    try:
        from flask import Blueprint, Response, jsonify, request
    except ImportError as exc:
        raise RuntimeError("Flask is required only when enabling the main-directory research API") from exc

    blueprint = Blueprint("lumo_research_knowledge", __name__, url_prefix="/api/research/knowledge")
    @blueprint.before_request
    def _authorize():
        try:
            allowed = authorize_request()
        except Exception:
            allowed = False
        if allowed is not True:
            return jsonify({"status": "unavailable", "reason": "research_authorization_required"}), 403
        return None

    @blueprint.get("/")
    def research_index():
        from .view import render_research_index
        instrument_id = request.args.get("instrument_id")
        try:
            limit = int(request.args.get("limit", "100"))
            records = service.list_snapshots(instrument_id=instrument_id, limit=limit)
        except ForecastSnapshotReadError:
            return jsonify({"status": "unavailable", "reason": "forecast_snapshot_read_failed"}), 503
        except (TypeError, ValueError):
            return jsonify({"status": "unavailable", "reason": "snapshot_list_request_invalid"}), 400
        return Response(render_research_index(records), status=200, mimetype="text/html; charset=utf-8")

    @blueprint.get("/status")
    def status():
        return jsonify({
            # Keep the historical status token for existing clients: it means
            # research-only authorization, not a source-directory deployment.
            "status": "research_isolated",
            "integration_scope": "main_directory",
            "source_code_scope": "main_repository",
            "data_persistence_scope": "runtime_research_volume",
            "formal_chain_touched": False,
            "records": {kind: service.store.count(kind) for kind in ("source_document", "instrument", "entity", "event", "relation", "conflict_group", "bar", "market_calendar", "factor_definition", "factor_observation", "factor_weight_snapshot", "trial_spec", "universe_roster", "retrieval_run", "forecast_snapshot", "forecast_run", "label_event", "evaluation_run", "candidate_unit", "candidate_attempt")},
            "semantic_index": getattr(service.semantic_index, "version", "unavailable"),
            "evidence_index": getattr(service.evidence_index, "version", "unavailable"),
            "shape_index": getattr(service.shape_index, "version", "unavailable"),
        })

    @blueprint.post("/ingest")
    def ingest():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("documents"), list) or not isinstance(payload.get("anchor_at"), str) or not isinstance(payload.get("extractor_version"), str):
            return jsonify({"status": "unavailable", "reason": "documents_array_required"}), 400
        for field in ("instruments", "entities"):
            if field in payload and (not isinstance(payload[field], list) or any(not isinstance(item, dict) for item in payload[field])):
                return jsonify({"status": "unavailable", "reason": f"{field}_must_be_object_array"}), 400
        documents = []
        for item in payload["documents"]:
            if not isinstance(item, dict) or not isinstance(item.get("source_document"), dict) or not isinstance(item.get("content_base64"), str):
                documents.append({"invalid_request": True})
                continue
            try:
                content = base64.b64decode(item["content_base64"], validate=True)
            except (binascii.Error, ValueError):
                documents.append({"invalid_request": True})
                continue
            documents.append({"source_document": item["source_document"], "content": content, "purpose": item.get("purpose", "research")})
        result = service.ingest_documents(
            documents, anchor_at=payload.get("anchor_at", ""),
            extractor_version=payload.get("extractor_version", ""),
            instruments=payload.get("instruments", []),
            entities=payload.get("entities", []),
        )
        # Raw text is never echoed into the response.
        return jsonify(result), 200

    @blueprint.post("/extraction-quality/audit")
    def extraction_quality_audit():
        """Return a bounded, non-persistent audit for a supplied T2 batch.

        The route is behind the injected research authorizer above. Annotation
        identity remains self-reported, and this endpoint neither stores the
        annotation set nor changes extraction, forecast, or formal scoring.
        """
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict)
                or set(payload) != {"extraction_batch", "annotations"}
                or not isinstance(payload.get("extraction_batch"), dict)
                or not isinstance(payload.get("annotations"), dict)):
            return jsonify({
                "status": "unavailable", "reason": "extraction_quality_audit_contract_invalid",
                "formal_chain_touched": False, "persisted": False,
            }), 400

        batch = payload["extraction_batch"]
        annotations = payload["annotations"]
        documents = batch.get("documents")
        complete_documents = annotations.get("complete_documents")
        event_spans = annotations.get("event_spans")
        # Keep this synchronous diagnostic bounded. Larger annotation jobs must
        # be split into reproducible batches; limits are operational, not
        # quality thresholds.
        if (not isinstance(documents, list)
                or not isinstance(complete_documents, list)
                or not isinstance(event_spans, list)):
            return jsonify({
                "status": "unavailable", "reason": "extraction_quality_audit_contract_invalid",
                "formal_chain_touched": False, "persisted": False,
            }), 400
        if (len(documents) > 1000
                or len(complete_documents) > 1000
                or len(event_spans) > 50000):
            return jsonify({
                "status": "unavailable", "reason": "extraction_quality_audit_limit_exceeded",
                "limits": {"documents": 1000, "complete_documents": 1000, "event_spans": 50000},
                "formal_chain_touched": False, "persisted": False,
            }), 413

        try:
            from .extraction_quality import summarize_extraction_quality
            result = summarize_extraction_quality(batch, annotations)
        except Exception:
            # Do not expose payload values or tracebacks from this diagnostic API.
            return jsonify({
                "status": "unavailable", "reason": "extraction_quality_audit_failed",
                "formal_chain_touched": False, "persisted": False,
            }), 503
        if result.get("status") == "unavailable":
            return jsonify({
                **result, "formal_chain_touched": False, "persisted": False,
            }), 400
        return jsonify({
            **result, "formal_chain_touched": False, "persisted": False,
        }), 200

    @blueprint.post("/calendar/import")
    def import_calendar():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("calendar"), dict):
            return jsonify({"status": "unavailable", "reason": "calendar_object_required"}), 400
        result = service.import_market_calendar(payload["calendar"])
        return jsonify(result), (201 if result.get("status") == "appended" else 400)

    @blueprint.post("/sources/<doc_id>/permission-review")
    def review_source_permission(doc_id: str):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "unavailable", "reason": "review_object_required"}), 400
        result = service.review_source_permission(
            doc_id, dataset=payload.get("dataset"),
            approved_for_research=payload.get("approved_for_research"),
            reviewer_ref=payload.get("reviewer_ref"), reason=payload.get("reason"),
            evidence_sha256=payload.get("evidence_sha256"),
        )
        return jsonify(result), (201 if result.get("status") == "appended" else 400)

    @blueprint.post("/cases/search")
    def search_cases():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "unavailable", "reason": "json_object_required"}), 400
        policy_fields = ("policy_version", "limit_per_channel", "rrf_constant", "minimum_counterexamples", "minimum_controls", "minimum_shape_bars", "shape_frequency", "shape_price_basis", "fusion_mode")
        try:
            policy_values = {field: payload[field] for field in policy_fields}
            policy_values["semantic_scope"] = payload.get("semantic_scope", "same_instrument")
            policy = RetrievalPolicy(**policy_values)
            result = service.search_cases(
                instrument_id=payload["instrument_id"], anchor_at=payload["anchor_at"],
                semantic_query=payload.get("semantic_query"), shape_query=payload.get("shape_query"),
                semantic_query_sha256=payload["semantic_query_sha256"], shape_query_sha256=payload["shape_query_sha256"],
                sampling_seed=payload["sampling_seed"], current_direction=payload.get("current_direction", "unknown"), policy=policy,
            )
        except (KeyError, TypeError, ValueError):
            return jsonify({"status": "unavailable", "reason": "search_request_invalid"}), 400
        return jsonify(result), 200

    @blueprint.post("/evidence/search")
    def search_evidence():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("query"), str) or not isinstance(payload.get("anchor_at"), str):
            return jsonify({"status": "unavailable", "reason": "evidence_search_fields_required"}), 400
        limit = payload.get("limit", 10)
        entity_ids = payload.get("entity_ids", [])
        if isinstance(limit, bool) or not isinstance(limit, int) or not isinstance(entity_ids, list) or any(not isinstance(item, str) or not item for item in entity_ids):
            return jsonify({"status": "unavailable", "reason": "evidence_search_filters_invalid"}), 400
        result = service.search_evidence(
            payload["query"], anchor_at=payload["anchor_at"],
            limit=limit, entity_ids=entity_ids,
            purpose=payload.get("purpose", "research"),
        )
        return jsonify(result), 200

    @blueprint.post("/forecast")
    def forecast():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "unavailable", "reason": "json_object_required"}), 400
        try:
            result = service.create_research_snapshot(
                instrument_id=payload["instrument_id"], anchor_at=payload["anchor_at"],
                target_version=payload["target_version"], input_refs=payload.get("input_refs"),
                feature_values=payload.get("feature_values"), retrieval=payload.get("retrieval"),
                model_version=payload.get("model_version"), factor_set_version=payload.get("factor_set_version"),
                input_status=payload.get("input_status", "unknown"), input_reasons=payload.get("input_reasons"),
                request_id=payload.get("request_id"),
            )
        except ForecastSnapshotReadError:
            return jsonify({"status": "unavailable", "reason": "forecast_snapshot_read_failed"}), 503
        except ForecastRunPersistenceError:
            return jsonify({"status": "unavailable", "reason": "forecast_run_persistence_failed"}), 503
        except (KeyError, TypeError, ValueError):
            return jsonify({"status": "unavailable", "reason": "forecast_request_invalid"}), 400
        return jsonify(result), 200

    @blueprint.post("/market/daily-snapshot/import")
    def import_daily_snapshot():
        from datetime import date
        import re

        from data_store.eod_history_reader import _snapshot_root
        from .source_adapter import OHLCVProfile

        body = request.get_json(silent=True)
        keys = ("snapshot_id", "trade_date", "code", "exchange", "instrument_id",
                "source_id", "license_scope")
        if (not isinstance(body, dict) or set(body) != set(keys)
                or any(not isinstance(body[key], str) or not body[key].strip() for key in keys)
                or re.fullmatch(r"[0-9a-f]{64}", body["snapshot_id"]) is None
                or re.fullmatch(r"[0-9]{6}", body["code"]) is None):
            return jsonify({"status": "unavailable", "reason": "scheduled_snapshot_request_invalid"}), 400
        try:
            exchange_codes = {
                "SH": ("SSE", "SH"), "SSE": ("SSE", "SH"),
                "SZ": ("SZSE", "SZ"), "SZSE": ("SZSE", "SZ"),
            }
            if body["exchange"] not in exchange_codes:
                raise ValueError("scheduled_snapshot_exchange_invalid")
            exchange, suffix = exchange_codes[body["exchange"]]
            day = date.fromisoformat(body["trade_date"]).strftime("%Y%m%d")
            root = _snapshot_root().resolve()
            manifest = (root / day / body["snapshot_id"] / "manifest.json").resolve()
            if not manifest.is_relative_to(root):
                raise ValueError("scheduled_snapshot_path_invalid")
            if not manifest.is_file():
                return jsonify({"status": "unavailable", "reason": "scheduled_snapshot_not_found"}), 404
            fields = {key: key for key in ("trade_date", "open", "high", "low", "close", "volume", "amount")}
            fields.update(code="ts_code", pct_change="pct_chg")
            profile = OHLCVProfile(
                source_id=body["source_id"], exchange=exchange, field_map=fields,
                date_format="%Y%m%d", volume_unit="shares", amount_unit="CNY",
                price_basis="raw", adjustment_version="unadjusted",
                volume_scale_to_shares=1, amount_scale_to_cny=1,
                pct_change_unit="percent", traded_only_feed=True,
            )
            result = service.import_scheduled_daily_snapshot(
                manifest, profile=profile, instrument_id=body["instrument_id"],
                code_map={
                    body["code"]: body["code"],
                    f'{body["code"]}.{suffix}': body["code"],
                }, license_scope=body["license_scope"],
            )
        except (KeyError, TypeError, ValueError, OSError, StorageBoundaryError):
            return jsonify({"status": "unavailable", "reason": "scheduled_snapshot_import_rejected"}), 422
        return jsonify(result)

    @blueprint.post("/forecast/daily-candidate")
    def daily_candidate_forecast():
        """Run the main-directory P0/B0/B1/C1 research assembly on a supplied P1 snapshot."""
        payload = request.get_json(silent=True)
        required_strings = ("instrument_id", "anchor_at", "request_id", "generated_at")
        if (not isinstance(payload, dict)
                or any(not isinstance(payload.get(field), str) or not payload[field].strip() for field in required_strings)
                or not isinstance(payload.get("input_snapshot"), dict)
                or not isinstance(payload.get("input_refs"), list)
                or any(not isinstance(item, dict) for item in payload["input_refs"])):
            return jsonify({"status": "unavailable", "reason": "daily_candidate_request_contract_invalid", "formal_chain_touched": False}), 400
        for field in ("calendar_ref", "retrieval"):
            if payload.get(field) is not None and not isinstance(payload[field], dict):
                return jsonify({"status": "unavailable", "reason": f"{field}_must_be_object_or_null", "formal_chain_touched": False}), 400
        model_id = payload.get("candidate_model_snapshot_id")
        if model_id is not None and not isinstance(model_id, str):
            return jsonify({"status": "unavailable", "reason": "candidate_model_snapshot_id_invalid", "formal_chain_touched": False}), 400
        cohort_id = payload.get("cohort_id")
        retry_of = payload.get("retry_of")
        if cohort_id is not None and (not isinstance(cohort_id, str) or not cohort_id.strip()):
            return jsonify({"status": "unavailable", "reason": "candidate_cohort_id_invalid", "formal_chain_touched": False}), 400
        if retry_of is not None and (not isinstance(retry_of, str) or not retry_of.strip()):
            return jsonify({"status": "unavailable", "reason": "candidate_retry_parent_invalid", "formal_chain_touched": False}), 400
        try:
            result = service.create_daily_research_snapshot(
                instrument_id=payload["instrument_id"], anchor_at=payload["anchor_at"],
                input_snapshot=payload["input_snapshot"], input_refs=payload["input_refs"],
                request_id=payload["request_id"], generated_at=payload["generated_at"],
                calendar_ref=payload.get("calendar_ref"), retrieval=payload.get("retrieval"),
                candidate_model_snapshot_id=model_id,
                cohort_id=cohort_id, retry_of=retry_of,
            )
        except ForecastSnapshotReadError:
            return jsonify({"status": "unavailable", "reason": "forecast_snapshot_read_failed", "formal_chain_touched": False}), 503
        except ForecastRunPersistenceError:
            return jsonify({"status": "unavailable", "reason": "forecast_run_persistence_failed", "formal_chain_touched": False}), 503
        except (KeyError, TypeError, ValueError):
            return jsonify({"status": "unavailable", "reason": "daily_candidate_request_rejected", "formal_chain_touched": False}), 400
        return jsonify(result), (200 if result.get("idempotent_replay") else 201)

    @blueprint.get("/candidate-units/<candidate_unit_id>")
    def get_candidate_unit(candidate_unit_id: str):
        if len(candidate_unit_id) != 64 or any(char not in "0123456789abcdef" for char in candidate_unit_id):
            return jsonify({"status": "unavailable", "reason": "candidate_unit_id_invalid"}), 400
        try:
            result = service.get_candidate_unit(candidate_unit_id)
        except (sqlite3.Error, OSError, StorageBoundaryError, ValueError):
            return jsonify({"status": "unavailable", "reason": "candidate_unit_read_failed"}), 503
        if result is None:
            return jsonify({"status": "unavailable", "reason": "candidate_unit_missing_or_unverifiable"}), 404
        return jsonify(result), 200

    @blueprint.get("/forecast-runs/<run_id>")
    def get_forecast_run(run_id: str):
        try:
            record = service.get_forecast_run(run_id)
        except ForecastRunReadError:
            return jsonify({"status": "unavailable", "reason": "forecast_run_read_failed"}), 503
        if record is None:
            return jsonify({"status": "unavailable", "reason": "forecast_run_missing_or_unverifiable"}), 404
        return jsonify(record), 200

    @blueprint.get("/evaluations/<evaluation_id>/promotion-evidence")
    def get_promotion_evidence(evaluation_id: str):
        if len(evaluation_id) != 64 or any(char not in "0123456789abcdef" for char in evaluation_id):
            return jsonify({"status": "unavailable", "reason": "evaluation_id_invalid"}), 400
        return jsonify(service.get_factor_promotion_evidence(evaluation_id)), 200

    @blueprint.post("/evaluations/<evaluation_id>/promotion-approval")
    def record_promotion_approval(evaluation_id: str):
        if len(evaluation_id) != 64 or any(char not in "0123456789abcdef" for char in evaluation_id):
            return jsonify({"status": "unavailable", "reason": "evaluation_id_invalid"}), 400
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict)
                or set(payload) != {"reviewer_ref", "reason"}
                or not isinstance(payload.get("reviewer_ref"), str)
                or not payload["reviewer_ref"].strip()
                or len(payload["reviewer_ref"].strip()) > 200
                or not isinstance(payload.get("reason"), str)
                or not payload["reason"].strip()
                or len(payload["reason"].strip()) > 2000):
            return jsonify({"status": "unavailable", "reason": "promotion_approval_request_invalid"}), 400
        result = service.record_factor_promotion_approval(
            evaluation_id, reviewer_ref=payload["reviewer_ref"].strip(),
            reason=payload["reason"].strip(),
        )
        status_code = 201 if result.get("status") == "approved" else 409
        return jsonify({**result, "formal_scoring_applied": False}), status_code

    @blueprint.get("/factor-release")
    def get_factor_release():
        """Read the release head for the host application's formal adapter."""
        return jsonify(service.get_daily_factor_release()), 200

    @blueprint.post("/factor-release")
    def change_factor_release():
        """Append an approved release or rollback; scoring remains separately gated."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "unavailable", "reason": "factor_release_request_invalid"}), 400
        base_fields = {"expected_revision", "operator_ref", "reason"}
        operation_fields = {"approval_id", "rollback_to"}
        if (not base_fields.issubset(payload)
                or payload.keys() - base_fields - operation_fields
                or ("approval_id" in payload) == ("rollback_to" in payload)
                or isinstance(payload.get("expected_revision"), bool)
                or not isinstance(payload.get("expected_revision"), int)
                or payload["expected_revision"] < 0
                or not isinstance(payload.get("operator_ref"), str)
                or not payload["operator_ref"].strip()
                or len(payload["operator_ref"].strip()) > 200
                or not isinstance(payload.get("reason"), str)
                or not payload["reason"].strip()
                or len(payload["reason"].strip()) > 2000):
            return jsonify({"status": "unavailable", "reason": "factor_release_request_invalid"}), 400
        approval_id = payload.get("approval_id")
        rollback_to = payload.get("rollback_to")
        if approval_id is not None and (
            not isinstance(approval_id, str)
            or len(approval_id) != 64
            or any(character not in "0123456789abcdef" for character in approval_id)
        ):
            return jsonify({"status": "unavailable", "reason": "factor_release_approval_id_invalid"}), 400
        if rollback_to is not None and (
            isinstance(rollback_to, bool) or not isinstance(rollback_to, int) or rollback_to < 0
        ):
            return jsonify({"status": "unavailable", "reason": "factor_release_rollback_revision_invalid"}), 400
        result = service.change_daily_factor_release(
            expected_revision=payload["expected_revision"],
            operator_ref=payload["operator_ref"].strip(),
            reason=payload["reason"].strip(),
            approval_id=approval_id, rollback_to=rollback_to,
        )
        status_code = 201 if result.get("status") == "recorded" else (409 if result.get("status") == "conflict" else 422)
        return jsonify({**result, "formal_scoring_applied": False}), status_code

    @blueprint.get("/candidate-model-snapshots/<snapshot_id>")
    def get_candidate_model_snapshot(snapshot_id: str):
        """Load one configured candidate model only after ledger and PIT checks."""
        anchor_at = request.args.get("anchor_at")
        if (len(snapshot_id) != 64
                or any(character not in "0123456789abcdef" for character in snapshot_id)
                or not isinstance(anchor_at, str) or not anchor_at.strip()):
            return jsonify({"status": "unavailable", "reason": "candidate_model_snapshot_request_invalid"}), 400
        result = service.get_candidate_model_snapshot(snapshot_id, anchor_at=anchor_at)
        if result.get("status") == "available":
            return jsonify(result), 200
        reason = result.get("reason")
        status_code = 404 if reason == "candidate_model_snapshot_not_found" else 503
        return jsonify({"status": "unavailable", "reason": reason or "candidate_model_snapshot_unavailable"}), status_code

    @blueprint.get("/forecast/<snapshot_id>")
    def get_forecast(snapshot_id: str):
        try:
            record = service.get_snapshot(snapshot_id)
        except ForecastSnapshotReadError:
            return jsonify({"status": "unavailable", "reason": "forecast_snapshot_read_failed"}), 503
        if record is None:
            return jsonify({"status": "unavailable", "reason": "snapshot_not_found"}), 404
        return jsonify(record), 200

    @blueprint.get("/report/<snapshot_id>")
    def report(snapshot_id: str):
        from .view import render_snapshot_report
        try:
            record = service.get_snapshot(snapshot_id)
        except ForecastSnapshotReadError:
            return jsonify({"status": "unavailable", "reason": "forecast_snapshot_read_failed"}), 503
        if record is None:
            return jsonify({"status": "unavailable", "reason": "snapshot_not_found"}), 404
        label = service.get_latest_label(snapshot_id)
        return Response(render_snapshot_report(record, mature_label=label), status=200, mimetype="text/html; charset=utf-8")

    @blueprint.post("/records/<record_type>/<record_id>/review")
    def review_record(record_type: str, record_id: str):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "unavailable", "reason": "json_object_required"}), 400
        result = service.review_evidence_record(
            record_type, record_id,
            review_status=payload.get("review_status"),
            reviewer_ref=payload.get("reviewer_ref"),
            reason=payload.get("reason"),
        )
        return jsonify(result), (200 if result.get("status") == "appended" else 400)

    @blueprint.get("/conflicts")
    def list_conflicts():
        try:
            limit = int(request.args.get("limit", "100"))
            records = service.list_conflict_groups(limit=limit)
        except (TypeError, ValueError):
            return jsonify({"status": "unavailable", "reason": "conflict_group_list_request_invalid"}), 400
        return jsonify({
            "status": "complete", "requested": limit, "returned": len(records),
            "groups": records, "formal_chain_touched": False,
        }), 200

    @blueprint.post("/conflicts")
    def review_conflicts():
        payload = request.get_json(silent=True)
        required = {"record_type", "member_refs", "reviewer_ref", "reason"}
        optional = {"conflict_group_id"}
        if (not isinstance(payload, dict) or not required.issubset(payload)
                or payload.keys() - required - optional):
            return jsonify({"status": "unavailable", "reason": "conflict_group_request_fields_invalid"}), 400
        result = service.review_conflict_group(
            payload.get("record_type"), payload.get("member_refs"),
            reviewer_ref=payload.get("reviewer_ref"), reason=payload.get("reason"),
            conflict_group_id=payload.get("conflict_group_id"),
        )
        return jsonify(result), (200 if result.get("status") in {"appended", "already_present"} else 400)

    @blueprint.get("/duplicates/<duplicate_group_id>")
    def duplicate_history(duplicate_group_id: str):
        record_type = request.args.get("record_type")
        try:
            limit = int(request.args.get("limit", "100"))
        except (TypeError, ValueError):
            return jsonify({"status": "unavailable", "reason": "duplicate_group_limit_invalid"}), 400
        result = service.find_duplicate_candidates(
            duplicate_group_id, record_type=record_type, limit=limit,
        )
        if result.get("status") == "unavailable":
            return jsonify(result), 400
        return jsonify(result), 404 if result.get("status") == "not_found" else 200

    @blueprint.post("/factors/<factor_version_id>/review")
    def review_factor(factor_version_id: str):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "unavailable", "reason": "json_object_required"}), 400
        result = service.review_factor_definition(
            factor_version_id, approved=payload.get("approved"),
            reviewer_ref=payload.get("reviewer_ref"), reason=payload.get("reason"),
            review_evidence_sha256=payload.get("review_evidence_sha256"),
        )
        return jsonify(result), (200 if result.get("status") == "appended" else 400)

    @blueprint.post("/forecast/<snapshot_id>/mature-label")
    def mature_label(snapshot_id: str):
        payload = request.get_json(silent=True)
        if payload not in ({}, None):
            return jsonify({"status": "unavailable", "reason": "label_inputs_are_resolved_from_immutable_research_store"}), 400
        result = service.create_label(snapshot_id)
        return jsonify(result), 200

    @blueprint.post("/trials/freeze")
    def freeze_trial():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("trial_spec"), dict):
            return jsonify({"status": "not_confirmed", "reason": "trial_spec_draft_required"}), 400
        try:
            result = service.freeze_trial(payload["trial_spec"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"status": "not_confirmed", "reason": "trial_freeze_prerequisites_missing_or_invalid"}), 400
        return jsonify(result), 201

    @blueprint.post("/trials/<trial_version_id>/fit")
    def fit_trial(trial_version_id: str):
        result = service.fit_trial_candidate(trial_version_id)
        return jsonify(result), 200

    @blueprint.post("/trials/<trial_version_id>/universe-roster")
    def freeze_universe_roster(trial_version_id: str):
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("anchor_at"), str):
            return jsonify({"status": "unavailable", "reason": "roster_anchor_required"}), 400
        result = service.freeze_universe_roster(trial_version_id, anchor_at=payload["anchor_at"])
        if result.get("status") == "unavailable":
            return jsonify(result), 409 if result.get("reason") == "roster_already_frozen_for_trial_anchor" else 400
        if result.get("status") == "insufficient_universe":
            return jsonify(result), 422
        return jsonify(result), 200 if result.get("idempotent_replay") else 201

    @blueprint.post("/evaluate")
    def evaluate():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("slots"), list):
            return jsonify({"status": "unavailable", "reason": "slots_array_required"}), 400
        if (not isinstance(payload.get("method_ids"), list) or any(not isinstance(item, str) for item in payload["method_ids"])
                or not isinstance(payload.get("method_versions"), dict)
                or not isinstance(payload.get("trial_version_id"), str)
                or isinstance(payload.get("sampling_seed"), bool) or not isinstance(payload.get("sampling_seed"), int)
                or ("historical_diagnostic" in payload and not isinstance(payload["historical_diagnostic"], bool))):
            return jsonify({"status": "not_evaluable", "reason": "evaluation_contract_invalid"}), 400
        try:
            result = service.evaluate(
                payload["slots"], method_ids=payload["method_ids"],
                trial_version_id=payload["trial_version_id"],
                method_versions=payload["method_versions"], sampling_seed=payload["sampling_seed"],
                source_lock_sha256=payload.get("source_lock_sha256"),
                historical_diagnostic=payload.get("historical_diagnostic", False),
                inference_artifact=payload.get("inference_artifact"),
            )
        except (KeyError, TypeError, ValueError):
            return jsonify({"status": "not_evaluable", "reason": "evaluation_request_invalid"}), 400
        return jsonify(result), 200

    @blueprint.post("/evaluate/paired-probability")
    def evaluate_paired_probability_route():
        """Evaluate only an append-only KG cohort and post-run ledger index."""
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or set(payload) != {"cohort_id"}
                or not isinstance(payload.get("cohort_id"), str) or not payload["cohort_id"].strip()):
            return jsonify({"status": "not_evaluable", "reason": "persisted_cohort_id_required",
                            "metrics": {"requested_slots": None}, "formal_chain_touched": False,
                            "persisted": False}), 400
        bundle = service.get_paired_evaluation_bundle(payload["cohort_id"])
        if bundle.get("status") == "missing":
            return jsonify({"status": "not_evaluable", "reason": "paired_cohort_missing",
                            "metrics": {"requested_slots": None}, "formal_chain_touched": False,
                            "persisted": False}), 409
        cohort_row = bundle.get("cohort_row")
        cohort = cohort_row.get("payload", {}) if isinstance(cohort_row, dict) else {}
        slots = cohort.get("slots", [])
        placeholders = [{"slot_id": slot.get("slot_id"), "scored": False} for slot in slots]
        if bundle.get("status") != "available":
            reason = "paired_ledger_index_missing" if bundle.get("status") == "index_missing" else "paired_ledger_bundle_invalid"
            return jsonify({"status": "not_evaluable", "reason": reason,
                            "metrics": {"requested_slots": len(slots), "paired_scored_rows": 0},
                            "paired_rows": placeholders, "formal_chain_touched": False,
                            "persisted": False}), 200
        try:
            from analysis.research.paired_ledger_assembler import assemble_paired_ledger_rows
            from analysis.research.paired_probability_evaluator import evaluate_paired_probability
            server_time = service._now()
            index_row = bundle["index_row"]
            index = index_row["payload"]
            trial_ref = cohort["m1_trial_ref"]
            trial_row = service.store.get_record("trial_spec", trial_ref["record_id"], revision=trial_ref["revision"])
            if (trial_row is None or not KnowledgeGraphStore.record_ledger_integrity(trial_row)[0]
                    or trial_row["payload_sha256"] != trial_ref["payload_sha256"]):
                raise ValueError("paired_m1_trial_reference_invalid")
            assembly = assemble_paired_ledger_rows(
                service.store, cohort=cohort, expected_sha256=cohort_row["payload_sha256"],
                ledger_index=index["ledger_index"],
                expected_index_sha256=index["ledger_index_sha256"], as_of=server_time,
            )
            requested_rows = assembly["rows"]
            paired_index_ref = service._paired_record_ref(index_row)
            result = evaluate_paired_probability(
                paired_experiment_id=cohort["paired_experiment_id"],
                trial_version_id=trial_ref["record_id"], target_version=cohort["target_version"],
                rows=requested_rows, sampling_seed=trial_row["payload"]["random_seed"], created_at=server_time,
                paired_manifest_sha256=cohort_row["payload_sha256"],
                trial_spec_sha256=cohort["m1"]["trial_spec_sha256"],
                paired_ledger_index_ref=paired_index_ref,
                paired_ledger_index_sha256=index["ledger_index_sha256"],
            )
        except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
            return jsonify({"status": "not_evaluable", "reason": "server_registered_evidence_invalid",
                            "metrics": {"requested_slots": len(slots), "paired_scored_rows": 0},
                            "paired_rows": [{"slot_id": slot.get("slot_id"), "scored": False} for slot in slots],
                            "formal_chain_touched": False, "persisted": False}), 409
        if not isinstance(result.get("evaluation_record"), dict):
            return jsonify({**result, "formal_chain_touched": False, "persisted": False}), 200
        persisted = service.persist_paired_probability_evaluation(
            result, requested_rows=requested_rows,
            paired_ledger_index_ref=paired_index_ref,
            paired_ledger_index_sha256=index["ledger_index_sha256"],
        )
        if persisted.get("status") == "conflict":
            return jsonify({**persisted, "formal_chain_touched": False}), 409
        if persisted.get("status") == "unavailable":
            return jsonify({**persisted, "formal_chain_touched": False}), 503
        if not persisted.get("persisted"):
            return jsonify({**persisted, "formal_chain_touched": False}), 422
        return jsonify(persisted), 200

    @blueprint.get("/evaluations/<evaluation_id>/paired-probability")
    def get_paired_probability_evaluation_route(evaluation_id: str):
        if (len(evaluation_id) != 64
                or any(char not in "0123456789abcdef" for char in evaluation_id)):
            return jsonify({"status": "unavailable", "reason": "evaluation_id_invalid"}), 400
        result = service.get_paired_probability_evaluation(evaluation_id)
        if result.get("status") == "unavailable":
            status_code = 404 if result.get("reason") == "paired_probability_evaluation_missing" else 503
            return jsonify(result), status_code
        return jsonify(result), 200

    return blueprint
