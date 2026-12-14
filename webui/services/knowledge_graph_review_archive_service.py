"""Archive page review inputs through the main-process knowledge API."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _record_ref(row: dict) -> dict:
    return {
        "record_type": row["record_type"], "record_id": row["record_id"],
        "revision": row["revision"], "payload_sha256": row["payload_sha256"],
    }


def _retrieval_summary(payload: dict, *, snapshot_anchor_at: str) -> dict:
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    fused = metadata.get("fused_candidates") if isinstance(metadata.get("fused_candidates"), list) else []
    denominators = metadata.get("denominators") if isinstance(metadata.get("denominators"), dict) else {}
    evidence_refs = []
    seen = set()
    for case in fused:
        if not isinstance(case, dict):
            continue
        for hit in case.get("semantic_evidence_hits", []):
            if not isinstance(hit, dict):
                continue
            doc_id, digest = hit.get("doc_id"), hit.get("content_sha256")
            if (not isinstance(doc_id, str) or not doc_id
                    or not isinstance(digest, str) or len(digest) != 64):
                continue
            key = (doc_id, digest)
            if key in seen:
                continue
            seen.add(key)
            evidence_refs.append({"doc_id": doc_id, "content_sha256": digest})
    return {
        "status": metadata.get("status", "unknown"),
        "query_anchor_at": payload.get("anchor_at"),
        "snapshot_anchor_at": snapshot_anchor_at,
        "channel_status": metadata.get("channel_status", {}),
        "denominators": denominators,
        "requested_counts": denominators.get("backend_calls"),
        "raw_hits": denominators.get("raw_hits"),
        "structurally_valid_hits": denominators.get("structurally_valid_hits"),
        "over_limit_hits": denominators.get("over_limit_hits"),
        "eligible_counts": denominators.get("eligible_counts"),
        "excluded_counts": metadata.get("channel_excluded", {}),
        "filter_counts": payload.get("filter_counts", {}),
        "backend_errors": metadata.get("backend_errors", {}),
        "reason": payload.get("reason"),
        "fused_candidate_count": len(fused),
        "event_evidence_count": len(evidence_refs),
        "displayed_evidence_count": min(len(evidence_refs), 10),
        "event_evidence_refs": evidence_refs[:10],
    }


def _unavailable_retrieval_summary(
    *, query_anchor_at: str, reason: str, requested_counts: dict | None = None,
) -> dict:
    backend_calls = requested_counts if isinstance(requested_counts, dict) else {"semantic": 1, "shape": 0}
    denominators = {
        "backend_calls": backend_calls,
        "raw_hits": None,
        "structurally_valid_hits": None,
        "over_limit_hits": None,
        "eligible_counts": None,
    }
    return {
        "status": "unavailable", "reason": reason,
        "query_anchor_at": query_anchor_at, "snapshot_anchor_at": None,
        "denominators": denominators,
        "requested_counts": backend_calls,
        "raw_hits": None, "structurally_valid_hits": None,
        "over_limit_hits": None, "eligible_counts": None,
        "excluded_counts": None, "filter_counts": None,
        "backend_errors": None,
        "fused_candidate_count": None, "displayed_evidence_count": None,
        "event_evidence_count": None, "event_evidence_refs": [],
        "denominator_status": "partial_unknown_after_request",
    }


def _candidate_factor_evidence_receipt(snapshot: dict) -> tuple[dict | None, dict]:
    from research.knowledge_graph.contracts import sha256_json

    metadata = snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {}
    evidence = metadata.get("candidate_factor_evidence")
    readback = snapshot.get("candidate_factor_evidence_readback")
    if "candidate_factor_evidence" not in metadata or evidence is None:
        return None, {"status": "not_present", "reason": "candidate_factor_evidence_not_recorded"}
    if not isinstance(evidence, dict):
        return None, {"status": "unavailable", "reason": "candidate_factor_evidence_shape_invalid"}
    evidence_sha256 = metadata.get("candidate_factor_evidence_sha256")
    if (not isinstance(evidence_sha256, str) or len(evidence_sha256) != 64
            or sha256_json(evidence) != evidence_sha256
            or evidence.get("instrument_id") != snapshot.get("instrument_id")):
        return evidence, {"status": "unavailable", "reason": "candidate_factor_evidence_hash_or_binding_invalid"}
    if (not isinstance(readback, dict)
            or readback.get("status") not in {"verified", "unavailable", "captured_validated"}
            or not isinstance(readback.get("reason"), str) or not readback["reason"].strip()
            or (readback.get("status") == "captured_validated"
                and readback.get("reason") != "candidate_factor_evidence_validated_at_capture")
            or (readback.get("status") == "verified"
                and readback.get("reason") != "candidate_factor_evidence_hash_and_pit_verified")):
        readback = {"status": "unavailable", "reason": "verification_not_returned"}
    return evidence, readback


def archive_review_candidates(
    *, user_root: str | Path, token: str, input_snapshot: dict,
    request_id: str, generated_at: str, calendar_ref: dict | None,
    candidate_model_snapshot_id: str | None, batch_context: dict | None,
) -> dict:
    if not isinstance(token, str) or len(token) < 32:
        return {"status": "unavailable", "reason": "candidate_archive_token_unavailable"}
    from webui.services.knowledge_graph_application_service import _application, dispatch
    from research.knowledge_graph.store import KnowledgeGraphStore

    app = _application(str(Path(user_root).resolve()), token, True)
    service = app.extensions["lumo_knowledge_graph_service"]
    freeze = batch_context.get("market_input_freeze") if isinstance(batch_context, dict) else None
    query_anchor_at = (
        freeze.get("observation_cutoff_at")
        if isinstance(freeze, dict) else generated_at
    )
    code, exchange = input_snapshot.get("code"), input_snapshot.get("exchange")
    instrument_rows = []
    for row in service.store.iter_records("instrument"):
        payload = row.get("payload", {})
        if (payload.get("code") == code and payload.get("exchange") == exchange
                and KnowledgeGraphStore.record_ledger_integrity(row)[0]
                and KnowledgeGraphStore.record_pit_availability(row, query_anchor_at)[0]):
            instrument_rows.append(row)
    identities = {row["payload"]["instrument_id"] for row in instrument_rows}
    if len(identities) != 1:
        return {"status": "unavailable", "reason": "candidate_archive_instrument_missing_or_ambiguous"}
    instrument_id = next(iter(identities))
    instrument_row = max(
        (row for row in instrument_rows if row["payload"]["instrument_id"] == instrument_id),
        key=lambda row: int(row["revision"]),
    )
    instrument_ref = _record_ref(instrument_row)
    instrument_payload = instrument_row.get("payload", {})
    name = instrument_payload.get("name") if isinstance(instrument_payload.get("name"), str) else ""
    semantic_query = {"text": " ".join(value for value in (name, str(code)) if value)}
    from research.knowledge_graph.contracts import sha256_json

    search_body = {
        "instrument_id": instrument_id, "anchor_at": query_anchor_at,
        "semantic_query": semantic_query, "shape_query": None,
        "semantic_query_sha256": sha256_json(semantic_query),
        "shape_query_sha256": sha256_json(None),
        "sampling_seed": int(sha256_json({"request_id": request_id, "instrument_id": instrument_id})[:16], 16),
        "current_direction": "unknown", "policy_version": "quick-review-history-evidence-v1",
        "limit_per_channel": 10, "rrf_constant": 60,
        "minimum_counterexamples": 0, "minimum_controls": 0,
        "minimum_shape_bars": 3, "shape_frequency": "1d",
        "shape_price_basis": input_snapshot.get("price_adjustment", "raw"),
        "fusion_mode": "separate", "semantic_scope": "same_instrument",
    }
    if search_body["shape_price_basis"] not in {"raw", "qfq", "hfq"}:
        search_body["shape_price_basis"] = "raw"
    try:
        search_status, _, search_raw = dispatch(
            root=user_root, token=token, semantic=True, method="POST",
            path="/api/research/knowledge/cases/search", query=[],
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            body=json.dumps(search_body, ensure_ascii=False, allow_nan=False).encode("utf-8"),
        )
        search_result = json.loads(search_raw.decode("utf-8"))
    except (OSError, TypeError, ValueError, UnicodeDecodeError):
        return {"status": "unavailable", "reason": "candidate_retrieval_request_failed",
                "retrieval": _unavailable_retrieval_summary(
                    query_anchor_at=query_anchor_at, reason="candidate_retrieval_request_failed",
                )}
    if search_status != 200 or not isinstance(search_result, dict):
        return {"status": "unavailable", "reason": "candidate_retrieval_unavailable",
                "http_status": search_status,
                "retrieval": _unavailable_retrieval_summary(
                    query_anchor_at=query_anchor_at, reason="candidate_retrieval_unavailable",
                )}
    stored_retrieval = search_result.get("stored_retrieval")
    if (not isinstance(stored_retrieval, dict)
            or not isinstance(stored_retrieval.get("record_id"), str)
            or not isinstance(stored_retrieval.get("revision"), int)
            or not isinstance(stored_retrieval.get("payload_sha256"), str)):
        return {"status": "unavailable", "reason": "candidate_retrieval_receipt_missing",
                "retrieval": _unavailable_retrieval_summary(
                    query_anchor_at=query_anchor_at, reason="candidate_retrieval_receipt_missing",
                    requested_counts=search_result.get("requested_counts"),
                )}
    retrieval_row = service.store.get_record(
        "retrieval_run", stored_retrieval["record_id"], stored_retrieval["revision"],
    )
    if (not isinstance(retrieval_row, dict)
            or not KnowledgeGraphStore.record_ledger_integrity(retrieval_row)[0]
            or retrieval_row.get("payload_sha256") != stored_retrieval["payload_sha256"]
            or retrieval_row.get("payload", {}).get("instrument_id") != instrument_id
            or retrieval_row.get("payload", {}).get("anchor_at") != query_anchor_at):
        return {"status": "unavailable", "reason": "candidate_retrieval_ledger_binding_invalid",
                "retrieval": _unavailable_retrieval_summary(
                    query_anchor_at=query_anchor_at, reason="candidate_retrieval_ledger_binding_invalid",
                    requested_counts=search_result.get("requested_counts"),
                )}
    retrieval = retrieval_row["payload"]
    retrieval_ref = _record_ref(retrieval_row)
    snapshot_anchor_at = _utc_now()
    try:
        if datetime.fromisoformat(snapshot_anchor_at.replace("Z", "+00:00")) < datetime.fromisoformat(query_anchor_at.replace("Z", "+00:00")):
            return {"status": "unavailable", "reason": "candidate_snapshot_anchor_before_retrieval_query"}
    except (TypeError, ValueError):
        return {"status": "unavailable", "reason": "candidate_archive_anchor_invalid"}
    body = {
        "instrument_id": instrument_id, "anchor_at": snapshot_anchor_at,
        "input_snapshot": input_snapshot, "input_refs": [instrument_ref, retrieval_ref],
        "retrieval": retrieval,
        "request_id": request_id, "generated_at": snapshot_anchor_at,
        "calendar_ref": calendar_ref, "candidate_model_snapshot_id": candidate_model_snapshot_id,
    }
    if candidate_model_snapshot_id is not None and batch_context is not None:
        body["cohort_id"] = batch_context["cohort_id"]
    status, _, raw = dispatch(
        root=user_root, token=token, semantic=False, method="POST",
        path="/api/research/knowledge/forecast/daily-candidate", query=[],
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        body=json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8"),
    )
    result = json.loads(raw.decode("utf-8"))
    if status not in {200, 201} or not isinstance(result, dict):
        return {"status": "failed", "reason": result.get("reason", "candidate_archive_request_failed")
                if isinstance(result, dict) else "candidate_archive_response_invalid", "http_status": status}
    from research.knowledge_graph.contracts import sha256_json
    stored = result.get("stored")
    snapshot = result.get("snapshot")
    if (not isinstance(stored, dict) or not isinstance(snapshot, dict)
            or stored.get("record_id") != snapshot.get("snapshot_id")
            or stored.get("payload_sha256") != sha256_json(snapshot)):
        return {"status": "failed", "reason": "candidate_archive_receipt_invalid"}
    receipt_snapshot = snapshot
    snapshot_metadata = snapshot.get("metadata") if isinstance(snapshot.get("metadata"), dict) else {}
    if (result.get("idempotent_replay") is False
            and isinstance(snapshot_metadata.get("candidate_factor_evidence"), dict)
            and "candidate_factor_evidence_readback" not in snapshot):
        # This request created the snapshot through the validated capture path.
        # Mark the returned receipt explicitly; do not mutate the stored payload.
        receipt_snapshot = {
            **snapshot,
            "candidate_factor_evidence_readback": {
                "status": "captured_validated",
                "reason": "candidate_factor_evidence_validated_at_capture",
            },
        }
    candidate_factor_evidence, candidate_factor_evidence_readback = _candidate_factor_evidence_receipt(receipt_snapshot)
    return {
        "status": "saved", "snapshot_id": snapshot["snapshot_id"],
        "payload_sha256": stored["payload_sha256"], "revision": stored.get("revision"),
        "run_id": result.get("run_id"), "output_status": snapshot.get("output_status"),
        "reason_codes": snapshot.get("reason_codes", []),
        "factor_model_score": (snapshot.get("metadata", {}).get("candidate_forecasts") or {}).get("factor_model_score"),
        "code": code, "request_id": request_id,
        "candidate_unit": result.get("candidate_unit"),
        "candidate_attempt": result.get("candidate_attempt"),
        "retrieval_record_id": retrieval_row["record_id"],
        "retrieval_revision": retrieval_row["revision"],
        "retrieval_payload_sha256": retrieval_row["payload_sha256"],
        "retrieval": _retrieval_summary(retrieval, snapshot_anchor_at=snapshot_anchor_at),
        "candidate_factor_evidence": candidate_factor_evidence,
        "candidate_factor_evidence_sha256": (
            snapshot.get("metadata", {}).get("candidate_factor_evidence_sha256")
            if isinstance(snapshot.get("metadata"), dict) else None
        ),
        "candidate_factor_evidence_readback": candidate_factor_evidence_readback,
    }
