"""Versioned contracts for the isolated, point-in-time research path."""
from __future__ import annotations
from datetime import date, datetime, timezone
import hashlib, json, math, re
from typing import Any
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 1
_MARKET_TZ = ZoneInfo("Asia/Shanghai")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_REF_BASE_FIELDS = frozenset({
    "doc_id", "source_id", "matched_text", "content_sha256",
    "matched_text_sha256", "start_char", "end_char",
})
_EVIDENCE_REF_BYTE_FIELDS = frozenset({
    "source_byte_start", "source_byte_end", "source_byte_encoding",
})
_EVIDENCE_REF_PDF_FIELDS = frozenset({
    "pdf_page_number", "pdf_page_text_sha256", "pdf_page_start_char",
    "pdf_page_end_char", "pdf_parser_id", "pdf_parser_version",
    "pdf_extraction_version",
})
_EVIDENCE_REF_OPTIONAL_FIELDS = frozenset({
    "source_byte_location_status", "source_byte_location_reason",
})
_EVIDENCE_REF_ALLOWED_FIELDS = (
    _EVIDENCE_REF_BASE_FIELDS | _EVIDENCE_REF_BYTE_FIELDS
    | _EVIDENCE_REF_PDF_FIELDS | _EVIDENCE_REF_OPTIONAL_FIELDS
)
_SOURCE_BYTE_ENCODINGS = frozenset({"utf-8", "utf8", "utf-8-sig", "gb18030", "gbk"})


def _contains(value: Any, choices: set[Any] | frozenset[Any] | tuple[Any, ...]) -> bool:
    """Membership check for untrusted JSON values; containers must fail closed."""
    try:
        return value in choices
    except TypeError:
        return False

class ContractError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code

# Each type is stored as an immutable JSON revision. Unknown fields fail closed.
_SCHEMA = {
    "source_document": ({"schema_version","revision","doc_id","source_id","content_sha256","published_at","first_seen_at","time_precision","capture_status","license_scope"},{"source_uri","title","language","corrects_doc_id","withdraws_doc_id","reinstates_withdrawal_doc_id","withdrawal_ref","reinstatement_ref","status_changed_at","status_time_precision","raw_ref","metadata"},"doc_id"),
    "instrument": ({"schema_version","revision","instrument_id","code","exchange","name","valid_from","knowledge_at","knowledge_precision","state","source_id"},{"valid_to","listing_date","delisting_date","name_aliases","metadata"},"instrument_id"),
    "entity": ({"schema_version","revision","entity_id","entity_type","canonical_name","aliases","valid_from","published_at","first_seen_at","time_precision","state","source_refs"},{"valid_to","metadata"},"entity_id"),
    "event": ({"schema_version","revision","event_id","event_type","state","subject_id","occurred_at","published_at","first_seen_at","time_precision","value","unit","value_type","evidence_refs","extractor_version","review_status"},{"object_id","conflict_group","unresolved_entities","occurred_missing_reason","value_missing_reason","correction_of","metadata"},"event_id"),
    "relation": ({"schema_version","revision","relation_id","subject_id","predicate","object_id","state","valid_from","published_at","first_seen_at","time_precision","evidence_refs"},{"valid_to","correction_of","review_status","metadata"},"relation_id"),
    "conflict_group": ({"schema_version","revision","conflict_group_id","record_type","identity_member_refs","member_refs","status","reviewer_ref","reason","review_evidence_sha256","created_at","reviewed_at"},{"metadata"},"conflict_group_id"),
    "bar": ({"schema_version","revision","bar_id","code","exchange","trade_date","frequency","open","high","low","close","volume","amount","trade_status","source_id","collected_at","price_basis","adjustment_version","quality_status","row_sha256"},{"pre_close","pct_change","metadata"},"bar_id"),
    "market_calendar": ({"schema_version","revision","calendar_id","exchange","start_date","end_date","open_sessions","source_id","source_doc_id","source_doc_revision","source_doc_payload_sha256","collected_at","coverage_status","content_sha256"},{"metadata"},"calendar_id"),
    "factor_observation": ({"schema_version","revision","observation_id","factor_id","factor_version","factor_status","instrument_id","anchor_at","available_at","value","unit","availability","input_refs","transform_version"},{"missing_reason","metadata"},"observation_id"),
    "factor_definition": ({"schema_version","revision","factor_version_id","factor_id","factor_version","lifecycle_status","definition","inputs","calculation","missing_policy","normalization","interaction_terms","source_refs","code_sha256","knowledge_at","time_precision"},{"effective_from","effective_to","review_status","metadata"},"factor_version_id"),
    "factor_weight_snapshot": ({"schema_version","revision","weight_snapshot_id","factor_set_version","method_version","trained_through","created_at","weights","sample_count","training_input_sha256","code_sha256","status"},{"instrument_id","metadata"},"weight_snapshot_id"),
    "trial_spec": ({"schema_version","revision","trial_version_id","trial_id","trial_version","status","target_version","feature_set_version","feature_ids","factor_versions","factor_set_version","pipeline_code_sha256","fit_data_cutoff","transform_spec","missing_spec","normalization_spec","interaction_spec","training_config","baseline_ids","evaluation_protocol_id","random_seed","frozen_at","spec_sha256"},{"metadata"},"trial_version_id"),
    "universe_roster": ({"schema_version","revision","roster_id","trial_version_id","trial_spec_sha256","anchor_at","created_at","sampling_seed","universe_policy_sha256","source_pool_count","eligible_pool_count","requested_sample_size","selected_count","source_pool_sha256","eligible_pool_sha256","roster_sha256","source_pool_refs","eligible_instrument_ids","eligible_instrument_refs","selected_instrument_ids","selected_instrument_refs","status","exclusions"},{"reason","metadata"},"roster_id"),
    "retrieval_run": ({"schema_version","revision","retrieval_id","instrument_id","anchor_at","semantic_index_version","shape_index_version","semantic_candidates","price_shape_candidates","intersection","counterexamples","controls","candidate_counts","filter_counts","sampling_seed","query_sha256"},{"fusion_version","metadata"},"retrieval_id"),
    "forecast_snapshot": ({"schema_version","revision","snapshot_id","instrument_id","anchor_at","created_at","target_version","input_sha256","feature_sha256","retrieval_sha256","model_version","factor_set_version","output_status","direction","calibration_status","reason_codes"},{"calibration_version","probability","pipeline_code_sha256","metadata"},"snapshot_id"),
    "forecast_run": ({"schema_version","revision","run_id","snapshot_id","snapshot_revision","snapshot_payload_sha256","namespace_sha256","request_sha256","started_at","created_at","outcome"},{"metadata"},"run_id"),
    "label_event": ({"schema_version","revision","label_id","snapshot_id","target_version","bar_dates","bar_sha256s","actual_session_span","return_value","direction","status","matured_at"},{"correction_of","missing_reason","metadata"},"label_id"),
    "evaluation_run": ({"schema_version","revision","evaluation_id","trial_version_id","target_version","created_at","sampling_seed","slot_count","slot_roster_sha256","method_versions","metrics","status","limitations","report_sha256"},{"metadata"},"evaluation_id"),
    "factor_promotion_approval": ({"schema_version","revision","approval_id","evaluation_id","evaluation_payload_sha256","trial_spec_sha256","candidate_code_sha256","candidate_method_version","target_version","reviewer_ref","reason","created_at"},{"model_snapshot_id","model_payload_sha256"},"approval_id"),
    "factor_release": ({"schema_version","revision","release_id","approval_id","rollback_to","operator_ref","reason","created_at"},set(),"release_id"),
    "candidate_unit": ({"schema_version","revision","candidate_unit_id","cohort_id","instrument_id","anchor_at","target_version","candidate_model_snapshot_id","created_at"},{"trial_version_id","trial_spec_sha256","candidate_method_version","code_sha256","candidate_model_payload_sha256","metadata"},"candidate_unit_id"),
    "candidate_attempt": ({"schema_version","revision","attempt_id","candidate_unit_id","retry_of","status","started_at","created_at","reason_codes"},{"forecast_snapshot_id","forecast_snapshot_revision","forecast_snapshot_payload_sha256","forecast_run_id"},"attempt_id"),
    "paired_cohort": ({"schema_version","revision","cohort_id","paired_experiment_id","frozen_at","decision_cutoff_at","anchor_at","target_version","horizon","m0_trial_ref","m1_trial_ref","m0","m1","paired_manifest","paired_manifest_sha256","m0_roster_ref","m1_roster_ref","universe_roster_sha256","slot_count","slots"},set(),"cohort_id"),
    "paired_ledger_index": ({"schema_version","revision","index_id","cohort_id","cohort_revision","cohort_payload_sha256","created_at","slot_count","slots","ledger_index","ledger_index_sha256"},set(),"index_id"),
}
_ENUMS = {
    ("source_document","time_precision"): {"instant","date","unknown"}, ("source_document","capture_status"): {"captured","missing","failed","retracted","unknown"}, ("source_document","license_scope"): {"unknown","internal_research","internal_display","redistribution"},
    ("instrument","knowledge_precision"): {"instant","date","unknown"}, ("instrument","state"): {"active","suspended","st","delisted","unknown"},
    ("entity","entity_type"): {"company","product","industry","market","policy","organization","person","commodity","concept","customer","supplier","other"}, ("entity","time_precision"): {"instant","date","unknown"}, ("entity","state"): {"active","inactive","candidate","unknown"},
    ("event","time_precision"): {"instant","date","unknown"}, ("event","state"): {"intention","announced","signed","implemented","terminated","corrected","unknown"}, ("event","review_status"): {"candidate","reviewed","conflict","rejected","unknown"},
    ("relation","time_precision"): {"instant","date","unknown"}, ("relation","state"): {"intention","announced","signed","implemented","terminated","corrected","unknown"}, ("relation","review_status"): {"candidate","reviewed","conflict","rejected","unknown"},
    ("conflict_group","record_type"): {"event","relation"}, ("conflict_group","status"): {"human_reviewed_conflict"},
    ("bar","frequency"): {"1d","5m","15m","30m","60m"}, ("bar","trade_status"): {"traded","suspended","missing","unknown"}, ("bar","price_basis"): {"raw","qfq","hfq","unknown"}, ("bar","quality_status"): {"valid","invalid","incomplete","unknown"},
    ("market_calendar","coverage_status"): {"complete","partial","unknown"},
    ("event","value_type"): {"numeric","categorical","not_stated","unknown"},
    ("factor_observation","availability"): {"available","missing","conflict","unknown"},
    ("factor_observation","factor_status"): {"candidate","reviewed","research","trial","shadow","approved","not_confirmed","suspended","retired"},
    ("factor_definition","lifecycle_status"): {"candidate","reviewed","research","trial","suspended","retired"},
    ("factor_definition","review_status"): {"pending","approved","rejected","conflict","unknown"},
    ("factor_definition","time_precision"): {"instant","date","unknown"},
    ("factor_weight_snapshot","status"): {"candidate","trial","approved","suspended","unknown"},
    ("trial_spec","status"): {"draft","frozen","running","complete","aborted"},
    ("universe_roster","status"): {"ready","insufficient_universe","unavailable"},
    ("evaluation_run","status"): {"descriptive_only","candidate_passed_frozen_gate","candidate_failed_frozen_gate","not_evaluable"},
    ("forecast_snapshot","output_status"): {"up","down","abstain","unavailable"}, ("forecast_snapshot","calibration_status"): {"calibrated","uncalibrated","unknown"}, ("forecast_snapshot","direction"): {"up","down","flat","unknown",None},
    ("forecast_run","outcome"): {"snapshot_created","snapshot_reused"},
    ("label_event","direction"): {"up","down","flat","unknown"}, ("label_event","status"): {"matured","immature","missing","invalid","unknown"},
}


def canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ContractError("invalid_json", str(exc)) from exc


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def forecast_snapshot_artifact_error(snapshot: dict[str, Any]) -> str | None:
    """Check each stored artifact against its digest in the forecast envelope."""
    metadata = snapshot.get("metadata")
    if not isinstance(metadata, dict):
        return "snapshot_input_content_hash_mismatch"
    artifacts = (
        (metadata.get("input_refs"), list, snapshot.get("input_sha256"), "input"),
        (metadata.get("feature_values"), dict, snapshot.get("feature_sha256"), "feature"),
        (metadata.get("retrieval_snapshot"), dict, snapshot.get("retrieval_sha256"), "retrieval"),
        (metadata.get("candidate_forecasts"), dict, metadata.get("candidate_forecasts_sha256"), "candidate"),
    )
    for value, expected_type, expected_digest, artifact in artifacts:
        try:
            if isinstance(value, expected_type) and sha256_json(value) == expected_digest:
                continue
        except ContractError:
            pass
        return f"snapshot_{artifact}_content_hash_mismatch"
    manifest = metadata.get("pipeline_code_manifest")
    manifest_digest = metadata.get("pipeline_code_manifest_sha256")
    if not isinstance(manifest, dict):
        return "snapshot_pipeline_code_manifest_missing"
    try:
        if sha256_json(manifest) != manifest_digest:
            return "snapshot_pipeline_code_manifest_hash_mismatch"
    except ContractError:
        return "snapshot_pipeline_code_manifest_hash_mismatch"
    files = manifest.get("files")
    expected = manifest.get("expected_file_count")
    hashed = manifest.get("hashed_file_count")
    failures = manifest.get("failures")
    if (not isinstance(files, list) or not isinstance(expected, int) or isinstance(expected, bool)
            or expected < 1 or not isinstance(hashed, int) or isinstance(hashed, bool)
            or hashed < 0 or len(files) != hashed or not isinstance(failures, dict)):
        return "snapshot_pipeline_code_manifest_invalid"
    if any(not isinstance(row, dict) or not isinstance(row.get("path"), str)
           or not row["path"] or not isinstance(row.get("sha256"), str) or not _SHA256.fullmatch(row["sha256"])
           for row in files):
        return "snapshot_pipeline_code_manifest_invalid"
    paths = [row["path"] for row in files]
    if len(set(paths)) != len(paths) or not isinstance(manifest.get("pipeline_version"), str) or not manifest["pipeline_version"]:
        return "snapshot_pipeline_code_manifest_invalid"
    failure_paths = list(failures)
    if (any(not isinstance(path, str) or not path.strip() for path in failure_paths)
            or any(not isinstance(reason, str) or not reason.strip() for reason in failures.values())
            or len(set(failure_paths)) != len(failure_paths)
            or set(paths).intersection(failure_paths)
            or expected != hashed + len(failure_paths)):
        return "snapshot_pipeline_code_manifest_invalid"
    code_hash = snapshot.get("pipeline_code_sha256")
    if manifest.get("status") == "complete":
        if expected != hashed or failures or not isinstance(code_hash, str) or not _SHA256.fullmatch(code_hash):
            return "snapshot_pipeline_code_manifest_invalid"
        try:
            body_hash = sha256_json({"version": manifest.get("pipeline_version"), "files": files})
        except ContractError:
            return "snapshot_pipeline_code_manifest_invalid"
        if body_hash != code_hash or manifest.get("pipeline_code_sha256") != code_hash:
            return "snapshot_pipeline_code_hash_mismatch"
    elif manifest.get("status") == "unavailable":
        reasons = snapshot.get("reason_codes")
        if (code_hash is not None or snapshot.get("output_status") != "unavailable"
                or not isinstance(reasons, list) or "pipeline_code_manifest_unavailable" not in reasons
                or (hashed == expected and not failures)):
            return "snapshot_pipeline_code_manifest_invalid"
    else:
        return "snapshot_pipeline_code_manifest_invalid"
    return None


def compute_source_byte_span(
    text: str, raw_content: bytes, start_char: int, end_char: int, encoding: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Map a decoded-text span to verified byte offsets in the archived source.

    Offsets refer to the captured byte stream, not a guessed offset in a PDF
    object/compression stream. Binary/PDF sources need a parser-supplied page
    map and are intentionally reported unavailable by this text adapter.
    """
    if not isinstance(text, str) or not isinstance(raw_content, bytes):
        return None, "source_byte_input_invalid"
    if (isinstance(start_char, bool) or not isinstance(start_char, int)
            or isinstance(end_char, bool) or not isinstance(end_char, int)
            or start_char < 0 or end_char <= start_char or end_char > len(text)):
        return None, "source_char_span_invalid"
    if not isinstance(encoding, str) or encoding.lower() not in {"utf-8", "utf8", "utf-8-sig", "gb18030", "gbk"}:
        return None, "source_byte_encoding_unsupported"
    normalized = encoding.lower()
    try:
        if raw_content.decode(encoding, errors="strict") != text:
            return None, "source_byte_text_decode_mismatch"
        codec = "utf-8" if normalized == "utf-8-sig" else encoding
        bom_size = 3 if normalized == "utf-8-sig" and raw_content.startswith(b"\xef\xbb\xbf") else 0
        start_byte = bom_size + len(text[:start_char].encode(codec, errors="strict"))
        end_byte = bom_size + len(text[:end_char].encode(codec, errors="strict"))
        expected = text[start_char:end_char].encode(codec, errors="strict")
        if raw_content[start_byte:end_byte] != expected:
            return None, "source_byte_slice_mismatch"
        if raw_content[bom_size:start_byte].decode(codec, errors="strict") != text[:start_char]:
            return None, "source_byte_prefix_mismatch"
        if raw_content[end_byte:].decode(codec, errors="strict") != text[end_char:]:
            return None, "source_byte_suffix_mismatch"
    except (UnicodeDecodeError, UnicodeEncodeError, LookupError):
        return None, "source_byte_roundtrip_failed"
    return {
        "source_byte_start": start_byte,
        "source_byte_end": end_byte,
        "source_byte_encoding": normalized,
    }, None


def validate_source_byte_span(evidence: dict[str, Any], text: str, raw_content: bytes, encoding: str) -> tuple[bool, str]:
    """Validate optional byte coordinates; legacy char-only evidence stays readable."""
    fields = ("source_byte_start", "source_byte_end", "source_byte_encoding")
    if not any(field in evidence for field in fields):
        return True, "legacy_char_span_only"
    computed, reason = compute_source_byte_span(
        text, raw_content, evidence.get("start_char"), evidence.get("end_char"), encoding,
    )
    if computed is None:
        return False, reason or "source_byte_span_unverifiable"
    if any(evidence.get(field) != computed[field] for field in fields):
        return False, "source_byte_coordinates_mismatch"
    if evidence.get("source_byte_location_status") != "verified":
        return False, "source_byte_location_status_mismatch"
    return True, "verified"


def trial_spec_digest(payload: dict[str, Any]) -> str:
    """Hash a frozen trial manifest without its self-hash or storage revision."""
    body = {key: value for key, value in payload.items() if key not in {"spec_sha256", "revision"}}
    return sha256_json(body)


def _parse_time(value: Any, field: str, date_allowed: bool = False) -> datetime | date:
    if not isinstance(value, str) or not value:
        raise ContractError("invalid_time", f"{field} must be ISO-8601 text")
    if date_allowed and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try: return date.fromisoformat(value)
        except ValueError as exc: raise ContractError("invalid_time", field) from exc
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try: parsed = datetime.fromisoformat(text)
    except ValueError as exc: raise ContractError("invalid_time", field) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractError("timezone_required", f"{field} needs an explicit UTC offset")
    return parsed.astimezone(timezone.utc)


def _validate_event_evidence_refs(payload: dict[str, Any]) -> None:
    refs = payload.get("evidence_refs")
    if not isinstance(refs, list) or not refs:
        raise ContractError("invalid_evidence_refs", "event/relation evidence_refs must be a non-empty list")
    for index, ref in enumerate(refs):
        if not isinstance(ref, dict):
            raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] must be an object")
        extra = set(ref) - _EVIDENCE_REF_ALLOWED_FIELDS
        if extra:
            raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] has unsupported fields: {extra!r}")
        for field in ("doc_id", "source_id", "matched_text"):
            value = ref.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].{field} must be non-empty text")
        for field in ("content_sha256", "matched_text_sha256"):
            value = ref.get(field)
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].{field} must be lowercase SHA-256")
        start, end = ref.get("start_char"), ref.get("end_char")
        if type(start) is not int or type(end) is not int or start < 0 or end <= start:
            raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] character span is invalid")
        matched_text_hash = hashlib.sha256(ref["matched_text"].encode("utf-8")).hexdigest()
        if matched_text_hash != ref["matched_text_sha256"]:
            raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] matched-text hash mismatch")

        byte_fields = _EVIDENCE_REF_BYTE_FIELDS.intersection(ref)
        byte_status = ref.get("source_byte_location_status")
        byte_reason = ref.get("source_byte_location_reason")
        has_byte_status = "source_byte_location_status" in ref
        has_byte_reason = "source_byte_location_reason" in ref
        if has_byte_status and not isinstance(byte_status, str):
            raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].source_byte_location_status must be text")
        if byte_fields:
            if byte_fields != _EVIDENCE_REF_BYTE_FIELDS:
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] byte coordinates must be complete")
            byte_start, byte_end = ref.get("source_byte_start"), ref.get("source_byte_end")
            encoding = ref.get("source_byte_encoding")
            if (type(byte_start) is not int or type(byte_end) is not int
                    or byte_start < 0 or byte_end <= byte_start):
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] byte span is invalid")
            if not isinstance(encoding, str) or encoding.lower() not in _SOURCE_BYTE_ENCODINGS:
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].source_byte_encoding is unsupported")
            if byte_status != "verified" or has_byte_reason:
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] byte span status is contradictory")
        elif has_byte_status or has_byte_reason:
            if byte_status != "unknown" or not isinstance(byte_reason, str) or not byte_reason.strip():
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] unknown byte location needs a non-empty reason and no coordinates")

        pdf_fields = _EVIDENCE_REF_PDF_FIELDS.intersection(ref)
        if pdf_fields:
            if pdf_fields != _EVIDENCE_REF_PDF_FIELDS:
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] PDF citation fields must be complete")
            page_number = ref.get("pdf_page_number")
            page_start, page_end = ref.get("pdf_page_start_char"), ref.get("pdf_page_end_char")
            page_hash = ref.get("pdf_page_text_sha256")
            if type(page_number) is not int or page_number < 1:
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].pdf_page_number must be a positive int")
            if (type(page_start) is not int or type(page_end) is not int
                    or page_start < 0 or page_end <= page_start):
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] PDF page span is invalid")
            if not isinstance(page_hash, str) or not _SHA256.fullmatch(page_hash):
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].pdf_page_text_sha256 must be lowercase SHA-256")
            for field in ("pdf_parser_id", "pdf_parser_version", "pdf_extraction_version"):
                if not isinstance(ref.get(field), str) or not ref[field].strip():
                    raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}].{field} must be non-empty text")
            if (byte_fields or byte_status != "unknown" or not has_byte_status
                    or not has_byte_reason or not isinstance(byte_reason, str) or not byte_reason.strip()):
                raise ContractError("invalid_evidence_ref", f"evidence_refs[{index}] PDF citation must declare byte location unknown with a reason")


def validate_record(record_type: str, payload: Any) -> dict[str, Any]:
    if not isinstance(record_type, str) or record_type not in _SCHEMA: raise ContractError("unknown_record_type", str(record_type))
    if not isinstance(payload, dict): raise ContractError("invalid_record", "record must be an object")
    required, optional, id_field = _SCHEMA[record_type]
    missing, extra = required - payload.keys(), payload.keys() - required - optional
    if missing: raise ContractError("missing_fields", f"missing {', '.join(sorted(missing))}")
    if extra: raise ContractError("unexpected_fields", f"unsupported {', '.join(sorted(extra))}")
    if isinstance(payload["schema_version"], bool) or not isinstance(payload["schema_version"], int) or payload["schema_version"] != SCHEMA_VERSION: raise ContractError("unsupported_schema", str(payload["schema_version"]))
    rev = payload["revision"]
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1: raise ContractError("invalid_revision", "revision must be positive int")
    if not isinstance(payload[id_field], str) or not payload[id_field].strip(): raise ContractError("invalid_id", id_field)
    for (kind, field), allowed in _ENUMS.items():
        if kind == record_type and field in payload and not _contains(payload[field], allowed): raise ContractError("invalid_enum", f"{field}={payload[field]!r}")
    for field in ("content_sha256","row_sha256","query_sha256","input_sha256","feature_sha256","retrieval_sha256","code_sha256","pipeline_code_sha256","training_input_sha256","spec_sha256","slot_roster_sha256","report_sha256","review_evidence_sha256","calendar_id","source_doc_payload_sha256","trial_spec_sha256","universe_policy_sha256","source_pool_sha256","eligible_pool_sha256","roster_sha256","snapshot_payload_sha256","namespace_sha256","request_sha256"):
        if field == "content_sha256" and payload.get("capture_status") in {"missing", "failed", "unknown"} and payload[field] is None:
            continue
        if field == "pipeline_code_sha256" and record_type == "forecast_snapshot" and field in payload and payload[field] is None:
            meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            manifest = meta.get("pipeline_code_manifest") if isinstance(meta.get("pipeline_code_manifest"), dict) else {}
            if (manifest.get("status") == "unavailable" and payload.get("output_status") == "unavailable"
                    and "pipeline_code_manifest_unavailable" in (payload.get("reason_codes") or [])):
                continue
        if field in payload and (not isinstance(payload[field], str) or not _SHA256.fullmatch(payload[field])):
            raise ContractError("invalid_hash", field)
    if record_type in {"event", "relation"}:
        _validate_event_evidence_refs(payload)
    for field in ("probability","open","high","low","close","volume","amount","pre_close","pct_change","return_value","sample_count"):
        if field in payload and payload[field] is not None:
            v=payload[field]
            if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(float(v)): raise ContractError("invalid_numeric", field)
    precision = payload.get("time_precision", payload.get("knowledge_precision", "instant"))
    for field in ("published_at","first_seen_at","occurred_at","knowledge_at","valid_from","valid_to","listing_date","delisting_date","effective_from","effective_to","trade_date","collected_at","anchor_at","available_at","created_at","reviewed_at","matured_at","trained_through","fit_data_cutoff","frozen_at"):
        if field not in payload or payload[field] is None: continue
        instrument_validity_date = record_type == "instrument" and field in {"valid_from", "valid_to"}
        # A daily bar's trade_date is a calendar date, not an instant. Keep
        # timezone requirements on event/ingest clocks such as collected_at.
        allow_date = (
            instrument_validity_date
            or field == "trade_date"
            or (
                precision in {"date", "unknown"}
                and field in {
                    "published_at", "first_seen_at", "occurred_at", "knowledge_at",
                    "valid_from", "valid_to", "effective_from", "effective_to",
                }
            )
            or field in {"listing_date", "delisting_date"}
        )
        parsed = _parse_time(payload[field], field, allow_date)
        if field == "trade_date" and type(parsed) is not date: raise ContractError("invalid_date_precision", field)
        if field == "valid_to" and payload.get("valid_from"):
            start=_parse_time(payload["valid_from"],"valid_from",record_type == "instrument" or precision=="date")
            if type(parsed) is type(start) and parsed < start: raise ContractError("invalid_validity_interval", "valid_to before valid_from")
    if "status_changed_at" in payload and payload["status_changed_at"] is not None:
        status_precision = payload.get("status_time_precision")
        if not _contains(status_precision, {"instant", "date"}):
            raise ContractError("invalid_status_time_precision", "status time precision must be instant or date")
        _parse_time(payload["status_changed_at"], "status_changed_at", status_precision == "date")
    elif payload.get("status_time_precision") is not None:
        raise ContractError("status_time_precision_without_clock", "status time precision requires status_changed_at")
    if record_type == "source_document":
        withdrawn_id = payload.get("withdraws_doc_id")
        if withdrawn_id is not None:
            if not isinstance(withdrawn_id, str) or not withdrawn_id.strip():
                raise ContractError("invalid_withdrawal_target", "withdraws_doc_id must be non-empty text")
            if withdrawn_id == payload["doc_id"]:
                raise ContractError("self_withdrawal_forbidden", "a source document cannot withdraw itself")
        reinstated_notice_id = payload.get("reinstates_withdrawal_doc_id")
        if reinstated_notice_id is not None:
            if not isinstance(reinstated_notice_id, str) or not reinstated_notice_id.strip():
                raise ContractError("invalid_reinstatement_target", "reinstates_withdrawal_doc_id must be non-empty text")
            if reinstated_notice_id == payload["doc_id"]:
                raise ContractError("self_reinstatement_forbidden", "a source document cannot reinstate itself")
            if withdrawn_id is not None:
                raise ContractError("conflicting_source_status_actions", "one notice cannot both withdraw and reinstate")
        withdrawal_ref = payload.get("withdrawal_ref")
        if withdrawal_ref is not None:
            fields = {"doc_id", "source_id", "revision", "payload_sha256", "content_sha256"}
            if not isinstance(withdrawal_ref, dict) or set(withdrawal_ref) != fields:
                raise ContractError("invalid_withdrawal_reference", "withdrawal reference fields are invalid")
            if (not isinstance(withdrawal_ref["doc_id"], str) or not withdrawal_ref["doc_id"].strip()
                    or not isinstance(withdrawal_ref["source_id"], str) or not withdrawal_ref["source_id"].strip()
                    or isinstance(withdrawal_ref["revision"], bool) or not isinstance(withdrawal_ref["revision"], int)
                    or withdrawal_ref["revision"] < 1):
                raise ContractError("invalid_withdrawal_reference", "withdrawal source identity is invalid")
            if withdrawal_ref["doc_id"] == payload["doc_id"]:
                raise ContractError("self_withdrawal_reference_forbidden", "withdrawal source cannot reference the target itself")
            for field in ("payload_sha256", "content_sha256"):
                if not isinstance(withdrawal_ref[field], str) or not _SHA256.fullmatch(withdrawal_ref[field]):
                    raise ContractError("invalid_withdrawal_reference_hash", field)
            if payload.get("capture_status") != "retracted":
                raise ContractError("withdrawal_reference_status_mismatch", "withdrawal reference requires retracted status")
            if payload.get("status_changed_at") is None or not _contains(payload.get("status_time_precision"), {"instant", "date"}):
                raise ContractError("withdrawal_status_clock_required", "linked retraction requires its own point-in-time clock")
        reinstatement_ref = payload.get("reinstatement_ref")
        if reinstatement_ref is not None:
            if not isinstance(reinstatement_ref, dict) or set(reinstatement_ref) != {"prior_withdrawal", "reinstatement_notice"}:
                raise ContractError("invalid_reinstatement_reference", "reinstatement reference must contain the exact prior and reversing notices")
            ref_fields = {"doc_id", "source_id", "revision", "payload_sha256", "content_sha256"}
            refs = (reinstatement_ref.get("prior_withdrawal"), reinstatement_ref.get("reinstatement_notice"))
            for ref in refs:
                if not isinstance(ref, dict) or set(ref) != ref_fields:
                    raise ContractError("invalid_reinstatement_reference", "notice identity fields are invalid")
                if (not isinstance(ref["doc_id"], str) or not ref["doc_id"].strip()
                        or not isinstance(ref["source_id"], str) or not ref["source_id"].strip()
                        or isinstance(ref["revision"], bool) or not isinstance(ref["revision"], int)
                        or ref["revision"] < 1):
                    raise ContractError("invalid_reinstatement_reference", "notice source identity is invalid")
                if ref["doc_id"] == payload["doc_id"] or ref["source_id"] != payload["source_id"]:
                    raise ContractError("reinstatement_reference_identity_mismatch", "notices must be distinct same-source records")
                for field in ("payload_sha256", "content_sha256"):
                    if not isinstance(ref[field], str) or not _SHA256.fullmatch(ref[field]):
                        raise ContractError("invalid_reinstatement_reference_hash", field)
            if refs[0]["doc_id"] == refs[1]["doc_id"]:
                raise ContractError("reinstatement_notice_must_differ", "prior and reversing notices must differ")
            if payload.get("capture_status") != "captured":
                raise ContractError("reinstatement_reference_status_mismatch", "reinstatement reference requires captured status")
            if payload.get("status_changed_at") is None or not _contains(payload.get("status_time_precision"), {"instant", "date"}):
                raise ContractError("reinstatement_status_clock_required", "linked reinstatement requires its own point-in-time clock")
    if record_type == "label_event":
        dates, hashes = payload["bar_dates"], payload["bar_sha256s"]
        if not isinstance(dates,list) or not isinstance(hashes,list): raise ContractError("invalid_label_rows", "bar arrays required")
        if len(dates) != len(hashes): raise ContractError("invalid_label_rows", "bar dates and hashes must align")
        for day in dates:
            if not isinstance(day,str): raise ContractError("invalid_label_date", "bar date must be YYYY-MM-DD")
            try: date.fromisoformat(day)
            except ValueError as exc: raise ContractError("invalid_label_date", "bar date must be YYYY-MM-DD") from exc
        if dates != sorted(set(dates)):
            raise ContractError("invalid_label_order", "label bar dates must be unique and chronological")
        span = payload["actual_session_span"]
        if isinstance(span, bool) or not isinstance(span, int) or span < 0:
            raise ContractError("invalid_label_span", "actual_session_span must be a non-negative integer")
        if payload["target_version"] == "next_3_valid_stock_bars_v1" and payload["status"] == "matured":
            if len(dates)!=3 or len(hashes)!=3: raise ContractError("invalid_label_rows", "matured v1 label requires three bars")
            if payload["matured_at"] is None: raise ContractError("invalid_label_time", "matured label requires matured_at")
            for h in hashes:
                if not isinstance(h,str) or not _SHA256.fullmatch(h): raise ContractError("invalid_hash", "bar_sha256s")
            value = payload["return_value"]
            expected_direction = "up" if value is not None and value > 0 else ("down" if value is not None and value < 0 else ("flat" if value == 0 else "unknown"))
            if value is None or payload["direction"] != expected_direction:
                raise ContractError("label_direction_mismatch", "matured target requires a return-consistent direction")
            if span < 1:
                raise ContractError("invalid_label_span", "matured label requires positive actual session span")
        if payload["status"] != "matured":
            if payload["return_value"] is not None or payload["direction"] != "unknown":
                raise ContractError("immature_label_has_outcome", "non-mature labels cannot carry an outcome")
            if not isinstance(payload.get("missing_reason"), str) or not payload["missing_reason"]:
                raise ContractError("label_missing_reason_required", "non-mature labels require a reason")
    if record_type == "market_calendar":
        try:
            start = date.fromisoformat(payload["start_date"])
            end = date.fromisoformat(payload["end_date"])
        except (TypeError, ValueError) as exc:
            raise ContractError("invalid_calendar_range", "calendar range must use YYYY-MM-DD") from exc
        sessions = payload["open_sessions"]
        if start > end or not isinstance(sessions, list):
            raise ContractError("invalid_calendar_range", "calendar range or sessions invalid")
        parsed_sessions = []
        for day in sessions:
            if not isinstance(day, str):
                raise ContractError("invalid_calendar_session", "session must be YYYY-MM-DD")
            try:
                parsed_sessions.append(date.fromisoformat(day))
            except ValueError as exc:
                raise ContractError("invalid_calendar_session", "session must be YYYY-MM-DD") from exc
        if parsed_sessions != sorted(set(parsed_sessions)) or any(day < start or day > end for day in parsed_sessions):
            raise ContractError("invalid_calendar_session_order", "sessions must be unique, ordered and within range")
        if not isinstance(payload["exchange"], str) or not payload["exchange"].strip():
            raise ContractError("invalid_calendar_exchange", "exchange is required")
        if not isinstance(payload["source_id"], str) or not payload["source_id"].strip() or not isinstance(payload["source_doc_id"], str) or not payload["source_doc_id"].strip():
            raise ContractError("invalid_calendar_source", "source identity is required")
        if isinstance(payload["source_doc_revision"], bool) or not isinstance(payload["source_doc_revision"], int) or payload["source_doc_revision"] < 1:
            raise ContractError("invalid_calendar_source_revision", "source document revision must be positive")
        expected_calendar_id = sha256_json({
            "exchange": payload["exchange"], "start_date": payload["start_date"],
            "end_date": payload["end_date"], "open_sessions": sessions,
            "source_id": payload["source_id"], "source_doc_id": payload["source_doc_id"],
            "source_doc_revision": payload["source_doc_revision"],
            "source_doc_payload_sha256": payload["source_doc_payload_sha256"],
            "content_sha256": payload["content_sha256"],
        })
        if payload["calendar_id"] != expected_calendar_id:
            raise ContractError("calendar_id_content_mismatch", "calendar id must bind calendar rows and source provenance")
        if payload["coverage_status"] == "complete" and not sessions:
            raise ContractError("empty_complete_calendar", "complete calendar requires at least one open session")
    if record_type == "factor_definition":
        for field in ("definition", "calculation", "missing_policy", "normalization"):
            if not isinstance(payload[field], dict) or not payload[field]:
                raise ContractError("invalid_factor_definition", f"{field} must be a non-empty object")
        for field in ("inputs", "interaction_terms", "source_refs"):
            if not isinstance(payload[field], list):
                raise ContractError("invalid_factor_definition", f"{field} must be a list")
        for item in payload["source_refs"]:
            if not isinstance(item, dict) or not isinstance(item.get("source_id"), str) or not item["source_id"]:
                raise ContractError("invalid_factor_source_ref", "source_refs must retain source ids")
        if not isinstance(payload["factor_id"], str) or not payload["factor_id"] or not isinstance(payload["factor_version"], str) or not payload["factor_version"]:
            raise ContractError("invalid_factor_identity", "factor id and version are required")
        if payload.get("review_status", "pending") != "approved" and payload["lifecycle_status"] == "trial":
            raise ContractError("factor_not_reviewed", "trial factors require approved review_status")
        start, end = payload.get("effective_from"), payload.get("effective_to")
        if start and end:
            start_value = _parse_time(start, "effective_from", payload["time_precision"] == "date")
            end_value = _parse_time(end, "effective_to", payload["time_precision"] == "date")
            if type(start_value) is type(end_value) and end_value < start_value:
                raise ContractError("invalid_validity_interval", "effective_to before effective_from")
    if record_type == "factor_weight_snapshot":
        weights = payload["weights"]
        if not isinstance(weights, dict) or not weights:
            raise ContractError("invalid_factor_weights", "weights must be a non-empty mapping")
        if isinstance(payload["sample_count"], bool) or not isinstance(payload["sample_count"], int) or payload["sample_count"] < 0:
            raise ContractError("invalid_sample_count", "sample_count must be a non-negative integer")
        if any(not isinstance(key, str) or not key or isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) for key, value in weights.items()):
            raise ContractError("invalid_factor_weights", "weights must map ids to finite numeric values")
        trained_through = _parse_time(payload["trained_through"], "trained_through")
        created_at = _parse_time(payload["created_at"], "created_at")
        if isinstance(trained_through, datetime) and isinstance(created_at, datetime) and trained_through > created_at:
            raise ContractError("invalid_training_clock", "trained_through cannot follow creation time")
    if record_type == "trial_spec":
        for field in ("transform_spec", "missing_spec", "normalization_spec", "interaction_spec"):
            if not isinstance(payload[field], dict):
                raise ContractError("invalid_trial_spec", f"{field} must be a versioned object")
        if not isinstance(payload["baseline_ids"], list) or not payload["baseline_ids"] or any(not isinstance(item, str) or not item for item in payload["baseline_ids"]):
            raise ContractError("invalid_trial_spec", "baseline_ids must be a non-empty list of ids")
        if not isinstance(payload["feature_ids"], list) or not payload["feature_ids"] or any(not isinstance(item, str) or not item for item in payload["feature_ids"]):
            raise ContractError("invalid_trial_spec", "feature_ids must be a non-empty ordered list")
        if len(set(payload["feature_ids"])) != len(payload["feature_ids"]):
            raise ContractError("duplicate_trial_feature", "feature_ids must be unique")
        if not isinstance(payload["factor_versions"], dict) or not payload["factor_versions"]:
            raise ContractError("invalid_trial_spec", "factor_versions must map all factor ids to frozen versions")
        if not isinstance(payload["training_config"], dict) or not payload["training_config"]:
            raise ContractError("invalid_trial_spec", "training_config must be explicit")
        if isinstance(payload["trial_version"], bool) or not isinstance(payload["trial_version"], int) or payload["trial_version"] < 1:
            raise ContractError("invalid_trial_version", "trial_version must be a positive integer")
        if isinstance(payload["random_seed"], bool) or not isinstance(payload["random_seed"], int):
            raise ContractError("invalid_random_seed", "random_seed must be an integer")
        if payload["status"] in {"frozen", "running", "complete"}:
            if payload["frozen_at"] is None:
                raise ContractError("trial_not_frozen", "frozen/running/complete spec requires frozen_at")
            for field in ("transform_spec", "missing_spec", "normalization_spec", "interaction_spec"):
                if not isinstance(payload[field].get("version"), str) or not payload[field]["version"]:
                    raise ContractError("unversioned_trial_rule", f"{field}.version is required in frozen trials")
            if trial_spec_digest(payload) != payload["spec_sha256"]:
                raise ContractError("trial_spec_hash_mismatch", "spec_sha256 does not match canonical frozen spec")
    if record_type == "factor_release":
        if payload["release_id"] != "daily-direction":
            raise ContractError("invalid_factor_release", "release_id")
        approval_id, rollback_to = payload["approval_id"], payload["rollback_to"]
        if approval_id is not None and (not isinstance(approval_id, str) or not _SHA256.fullmatch(approval_id)):
            raise ContractError("invalid_factor_release", "approval_id")
        if rollback_to is None:
            if approval_id is None:
                raise ContractError("invalid_factor_release", "approval_id")
        elif type(rollback_to) is not int or not 0 <= rollback_to < rev - 1:
            raise ContractError("invalid_factor_release", "rollback_to")
        for field, limit in (("operator_ref", 256), ("reason", 2000)):
            if not isinstance(payload[field], str) or not payload[field].strip() or len(payload[field]) > limit:
                raise ContractError("invalid_factor_release", field)
        if not isinstance(_parse_time(payload["created_at"], "created_at"), datetime):
            raise ContractError("invalid_factor_release", "created_at")
    if record_type == "factor_promotion_approval":
        if "model_snapshot_id" in payload or "model_payload_sha256" in payload:
            if not isinstance(payload.get("model_snapshot_id"), str) or not payload["model_snapshot_id"].strip():
                raise ContractError("invalid_promotion_approval_field", "model_snapshot_id")
            if not isinstance(payload.get("model_payload_sha256"), str) or not _SHA256.fullmatch(payload["model_payload_sha256"]):
                raise ContractError("invalid_hash", "model_payload_sha256")
        for field in ("approval_id", "evaluation_id", "evaluation_payload_sha256", "candidate_code_sha256"):
            if not isinstance(payload[field], str) or not _SHA256.fullmatch(payload[field]):
                raise ContractError("invalid_hash", field)
        for field, limit in (("reviewer_ref", 256), ("reason", 2000), ("candidate_method_version", 256), ("target_version", 256)):
            if not isinstance(payload[field], str) or not payload[field].strip() or len(payload[field]) > limit:
                raise ContractError("invalid_promotion_approval_field", field)
        if not isinstance(_parse_time(payload["created_at"], "created_at"), datetime):
            raise ContractError("invalid_promotion_approval_timestamp", "created_at")
    if record_type == "candidate_unit":
        if not isinstance(payload["candidate_unit_id"], str) or not _SHA256.fullmatch(payload["candidate_unit_id"]):
            raise ContractError("invalid_candidate_unit", "candidate_unit_id")
        for field in ("candidate_unit_id", "cohort_id", "instrument_id", "target_version", "candidate_model_snapshot_id"):
            if not isinstance(payload[field], str) or not payload[field].strip():
                raise ContractError("invalid_candidate_unit", field)
        for field in ("trial_spec_sha256", "code_sha256", "candidate_model_payload_sha256"):
            value = payload.get(field)
            if value is not None and (not isinstance(value, str) or not _SHA256.fullmatch(value)):
                raise ContractError("invalid_candidate_unit_hash", field)
        if payload.get("trial_version_id") is not None and (not isinstance(payload["trial_version_id"], str) or not payload["trial_version_id"].strip()):
            raise ContractError("invalid_candidate_unit", "trial_version_id")
        if payload.get("candidate_method_version") is not None and (not isinstance(payload["candidate_method_version"], str) or not payload["candidate_method_version"].strip()):
            raise ContractError("invalid_candidate_unit", "candidate_method_version")
        if not isinstance(_parse_time(payload["anchor_at"], "anchor_at"), datetime) or not isinstance(_parse_time(payload["created_at"], "created_at"), datetime):
            raise ContractError("invalid_candidate_unit_time", "anchor_at and created_at must be timezone-aware")
        if payload.get("metadata") is not None and not isinstance(payload["metadata"], dict):
            raise ContractError("invalid_candidate_unit", "metadata")
    if record_type == "candidate_attempt":
        if not isinstance(payload["candidate_unit_id"], str) or not _SHA256.fullmatch(payload["candidate_unit_id"]):
            raise ContractError("invalid_candidate_attempt", "candidate_unit_id")
        if not isinstance(payload["attempt_id"], str) or not payload["attempt_id"].strip():
            raise ContractError("invalid_candidate_attempt", "attempt_id")
        if payload["retry_of"] is not None and (not isinstance(payload["retry_of"], str) or not payload["retry_of"].strip()):
            raise ContractError("invalid_candidate_attempt", "retry_of")
        if payload["status"] not in {"produced", "abstained", "no_output", "blocked_data", "protocol_broken", "run_failed"}:
            raise ContractError("invalid_candidate_attempt_status", "status")
        reasons = payload["reason_codes"]
        if not isinstance(reasons, list) or any(not isinstance(item, str) or not item for item in reasons):
            raise ContractError("invalid_candidate_attempt_reasons", "reason_codes")
        for field in ("started_at", "created_at"):
            if not isinstance(_parse_time(payload[field], field), datetime):
                raise ContractError("invalid_candidate_attempt_time", field)
        if "forecast_snapshot_id" in payload:
            if not isinstance(payload["forecast_snapshot_id"], str) or not payload["forecast_snapshot_id"]:
                raise ContractError("invalid_candidate_attempt_snapshot_ref", "forecast_snapshot_id")
            if type(payload.get("forecast_snapshot_revision")) is not int or payload["forecast_snapshot_revision"] < 1:
                raise ContractError("invalid_candidate_attempt_snapshot_ref", "forecast_snapshot_revision")
            if not isinstance(payload.get("forecast_snapshot_payload_sha256"), str) or not _SHA256.fullmatch(payload["forecast_snapshot_payload_sha256"]):
                raise ContractError("invalid_candidate_attempt_snapshot_ref", "forecast_snapshot_payload_sha256")
    if record_type in {"paired_cohort", "paired_ledger_index"}:
        def require_ref(ref, expected_type, field):
            if (not isinstance(ref, dict) or set(ref) != {"record_type", "record_id", "revision", "payload_sha256"}
                    or ref.get("record_type") != expected_type
                    or not isinstance(ref.get("record_id"), str) or not ref["record_id"].strip()
                    or type(ref.get("revision")) is not int or ref["revision"] < 1
                    or not isinstance(ref.get("payload_sha256"), str) or not _SHA256.fullmatch(ref["payload_sha256"])):
                raise ContractError("invalid_paired_ledger_ref", field)

        if record_type == "paired_cohort":
            if (not isinstance(payload["paired_experiment_id"], str) or not payload["paired_experiment_id"].strip()
                    or not isinstance(payload["target_version"], str) or not payload["target_version"].strip()):
                raise ContractError("invalid_paired_cohort_identity", "experiment and target are required")
            if type(payload["horizon"]) is not int or payload["horizon"] != 3:
                raise ContractError("invalid_paired_cohort_horizon", "paired v1 requires horizon 3")
            if (not isinstance(_parse_time(payload["frozen_at"], "frozen_at"), datetime)
                    or not isinstance(_parse_time(payload["decision_cutoff_at"], "decision_cutoff_at"), datetime)
                    or not isinstance(_parse_time(payload["anchor_at"], "anchor_at"), datetime)
                    or not _parse_time(payload["frozen_at"], "frozen_at") <= _parse_time(payload["decision_cutoff_at"], "decision_cutoff_at") <= _parse_time(payload["anchor_at"], "anchor_at")):
                raise ContractError("invalid_paired_cohort_time_order", "freeze <= cutoff <= anchor is required")
            for field in ("paired_manifest_sha256", "universe_roster_sha256"):
                if not isinstance(payload[field], str) or not _SHA256.fullmatch(payload[field]):
                    raise ContractError("invalid_hash", field)
            manifest = payload["paired_manifest"]
            if (not isinstance(manifest, dict) or manifest.get("manifest_sha256") != payload["paired_manifest_sha256"]
                    or sha256_json({key: value for key, value in manifest.items() if key not in {"status", "manifest_sha256"}}) != payload["paired_manifest_sha256"]):
                raise ContractError("invalid_paired_manifest", "embedded frozen manifest hash mismatch")
            require_ref(payload["m0_trial_ref"], "trial_spec", "m0_trial_ref")
            require_ref(payload["m1_trial_ref"], "trial_spec", "m1_trial_ref")
            require_ref(payload["m0_roster_ref"], "universe_roster", "m0_roster_ref")
            require_ref(payload["m1_roster_ref"], "universe_roster", "m1_roster_ref")
            for side in ("m0", "m1"):
                binding = payload[side]
                if (not isinstance(binding, dict) or set(binding) != {"model_version", "factor_set_version", "trial_spec_sha256"}
                        or any(not isinstance(binding.get(key), str) or not binding[key].strip()
                               for key in ("model_version", "factor_set_version"))
                        or not isinstance(binding.get("trial_spec_sha256"), str)
                        or not _SHA256.fullmatch(binding["trial_spec_sha256"])):
                    raise ContractError("invalid_paired_trial_binding", side)
            slots = payload["slots"]
            if type(payload["slot_count"]) is not int or payload["slot_count"] < 1 or not isinstance(slots, list) or len(slots) != payload["slot_count"]:
                raise ContractError("invalid_paired_cohort_slots", "slot_count must equal a non-empty complete slot list")
            slot_ids = []
            for slot in slots:
                if (not isinstance(slot, dict) or set(slot) != {"slot_id", "instrument_id", "anchor_at", "cutoff_at", "target_version", "horizon", "universe_roster_sha256"}
                        or not isinstance(slot.get("slot_id"), str) or not slot["slot_id"].strip()
                        or not isinstance(slot.get("instrument_id"), str) or not slot["instrument_id"].strip()
                        or slot.get("anchor_at") != payload["anchor_at"] or slot.get("cutoff_at") != payload["decision_cutoff_at"]
                        or slot.get("target_version") != payload["target_version"] or slot.get("horizon") != payload["horizon"]
                        or slot.get("universe_roster_sha256") != payload["universe_roster_sha256"]):
                    raise ContractError("invalid_paired_cohort_slot", "slot must bind the complete frozen cohort identity")
                slot_ids.append(slot["slot_id"])
            if len(slot_ids) != len(set(slot_ids)):
                raise ContractError("invalid_paired_cohort_slot", "duplicate slot id")
            if payload["cohort_id"] != sha256_json({key: value for key, value in payload.items() if key != "cohort_id"}):
                raise ContractError("invalid_paired_cohort_id", "cohort id must hash the full frozen payload")
        else:
            if (not isinstance(payload["cohort_id"], str) or not payload["cohort_id"].strip()
                    or type(payload["cohort_revision"]) is not int or payload["cohort_revision"] < 1
                    or not isinstance(_parse_time(payload["created_at"], "created_at"), datetime)):
                raise ContractError("invalid_paired_index_identity", "cohort reference or created_at invalid")
            for field in ("cohort_payload_sha256", "ledger_index_sha256"):
                if not isinstance(payload[field], str) or not _SHA256.fullmatch(payload[field]):
                    raise ContractError("invalid_hash", field)
            if sha256_json(payload["ledger_index"]) != payload["ledger_index_sha256"]:
                raise ContractError("invalid_paired_index_hash", "post-run index digest mismatch")
            if not isinstance(payload["ledger_index"], dict):
                raise ContractError("invalid_paired_index", "ledger_index must be an object")
            rows = payload["slots"]
            if type(payload["slot_count"]) is not int or payload["slot_count"] < 1 or not isinstance(rows, list) or len(rows) != payload["slot_count"]:
                raise ContractError("invalid_paired_index_slots", "index must preserve the full non-empty cohort denominator")
            slot_ids = []
            for row in rows:
                if (not isinstance(row, dict) or set(row) != {"slot_id", "m0_attempt_ref", "m1_attempt_ref"}
                        or not isinstance(row.get("slot_id"), str) or not row["slot_id"].strip()):
                    raise ContractError("invalid_paired_index_slot", "one attempt-reference row is required per frozen slot")
                slot_ids.append(row["slot_id"])
                for side in ("m0", "m1"):
                    ref = row[side + "_attempt_ref"]
                    if ref is not None:
                        require_ref(ref, "candidate_attempt", side + "_attempt_ref")
            if len(slot_ids) != len(set(slot_ids)) or set(payload["ledger_index"]) - set(slot_ids):
                raise ContractError("invalid_paired_index_denominator", "duplicate or extra slot")
            for slot_id, pair in payload["ledger_index"].items():
                if not isinstance(pair, dict) or pair.keys() - {"m0", "m1", "m0_label", "m1_label"}:
                    raise ContractError("invalid_paired_index_entry", "unsupported ledger index entry")
                for key in ("m0", "m1"):
                    if key in pair:
                        require_ref(pair[key], "forecast_snapshot", key)
                for key in ("m0_label", "m1_label"):
                    if key in pair:
                        require_ref(pair[key], "label_event", key)
    if record_type == "evaluation_run":
        if isinstance(payload["sampling_seed"], bool) or not isinstance(payload["sampling_seed"], int):
            raise ContractError("invalid_sampling_seed", "sampling_seed must be an integer")
        if isinstance(payload["slot_count"], bool) or not isinstance(payload["slot_count"], int) or payload["slot_count"] < 0:
            raise ContractError("invalid_slot_count", "slot_count must be non-negative")
        for field in ("method_versions", "metrics"):
            if not isinstance(payload[field], dict):
                raise ContractError("invalid_evaluation_field", f"{field} must be an object")
        if not isinstance(payload["limitations"], list) or any(not isinstance(item, str) for item in payload["limitations"]):
            raise ContractError("invalid_evaluation_limitations", "limitations must be strings")
    if record_type == "universe_roster":
        seed = payload["sampling_seed"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ContractError("invalid_universe_roster_seed", "sampling seed must be integer")
        for field in ("source_pool_count", "eligible_pool_count", "requested_sample_size", "selected_count"):
            value = payload[field]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ContractError("invalid_universe_roster_count", field)
        if payload["requested_sample_size"] != 1000 or payload["eligible_pool_count"] > payload["source_pool_count"]:
            raise ContractError("invalid_universe_roster_size", "frozen sample must be 1,000 and eligible count cannot exceed source pool")
        source_refs = payload["source_pool_refs"]
        eligible_ids = payload["eligible_instrument_ids"]
        eligible_refs = payload["eligible_instrument_refs"]
        ids, refs = payload["selected_instrument_ids"], payload["selected_instrument_refs"]
        for name, values, expected in (
            ("source_pool_refs", source_refs, payload["source_pool_count"]),
            ("eligible_instrument_refs", eligible_refs, payload["eligible_pool_count"]),
            ("eligible_instrument_ids", eligible_ids, payload["eligible_pool_count"]),
            ("selected_instrument_refs", refs, payload["selected_count"]),
            ("selected_instrument_ids", ids, payload["selected_count"]),
        ):
            if not isinstance(values, list) or len(values) != expected:
                raise ContractError("invalid_universe_roster_rows", f"{name} length does not match its denominator")
        for name, values in (("eligible_instrument_ids", eligible_ids), ("selected_instrument_ids", ids)):
            if any(not isinstance(item, str) or not item for item in values) or len(set(values)) != len(values):
                raise ContractError("invalid_universe_roster_ids", f"{name} must contain unique non-empty strings")
        def validate_refs(values, expected_ids=None):
            ref_ids = []
            for ref in values:
                if not isinstance(ref, dict) or ref.get("record_type") != "instrument":
                    raise ContractError("invalid_universe_roster_ref", "instrument ledger reference required")
                if (not isinstance(ref.get("record_id"), str) or isinstance(ref.get("revision"), bool)
                        or not isinstance(ref.get("revision"), int) or ref["revision"] < 1
                        or not isinstance(ref.get("payload_sha256"), str) or not _SHA256.fullmatch(ref["payload_sha256"])):
                    raise ContractError("invalid_universe_roster_ref", "instrument ledger identity/hash invalid")
                recorded = _parse_time(ref.get("created_at"), "instrument_ledger_created_at")
                if not isinstance(recorded, datetime) or recorded > _parse_time(payload["anchor_at"], "anchor_at"):
                    raise ContractError("invalid_universe_roster_ref_time", "instrument record must be available by anchor")
                ref_ids.append(ref["record_id"])
            if expected_ids is not None and ref_ids != expected_ids:
                raise ContractError("universe_roster_ref_order_mismatch", "ordered ids must match ordered ledger references")
            return ref_ids
        source_ref_ids = validate_refs(source_refs)
        eligible_ref_ids = validate_refs(eligible_refs, eligible_ids)
        selected_ref_ids = validate_refs(refs, ids)
        if len(source_ref_ids) != len(set(source_ref_ids)):
            raise ContractError("universe_roster_source_pool_duplicate", "source pool must contain one frozen revision per instrument")
        source_ref_keys = {(ref["record_id"], ref["revision"], ref["payload_sha256"]) for ref in source_refs}
        eligible_ref_keys = {(ref["record_id"], ref["revision"], ref["payload_sha256"]) for ref in eligible_refs}
        selected_ref_keys = {(ref["record_id"], ref["revision"], ref["payload_sha256"]) for ref in refs}
        if not eligible_ref_keys.issubset(source_ref_keys) or not selected_ref_keys.issubset(eligible_ref_keys):
            raise ContractError("universe_roster_reference_subset_mismatch", "eligible and selected refs must derive from the frozen source pool")
        if source_ref_ids != sorted(source_ref_ids) or eligible_ids != [ref["record_id"] for ref in eligible_refs]:
            raise ContractError("universe_roster_reference_order_mismatch", "source and eligible references must be deterministically ordered")
        if payload["source_pool_sha256"] != sha256_json(source_refs) or payload["eligible_pool_sha256"] != sha256_json(eligible_refs):
            raise ContractError("universe_roster_pool_hash_mismatch", "pool hashes must bind exact ledger references")
        if payload["status"] == "ready" and payload["selected_count"] != payload["requested_sample_size"]:
            raise ContractError("invalid_ready_universe_roster", "ready roster must meet frozen sample size")
        if payload["status"] == "insufficient_universe" and payload["selected_count"] >= payload["requested_sample_size"]:
            raise ContractError("invalid_shortfall_universe_roster", "shortfall status requires fewer selected rows than requested")
        if payload["status"] == "unavailable" and (not isinstance(payload.get("reason"), str) or not payload["reason"].strip()):
            raise ContractError("universe_roster_failure_reason_required", "unavailable roster requires a reason")
        digest_body = {key: value for key, value in payload.items() if key not in {"schema_version", "revision", "roster_id", "roster_sha256", "created_at"}}
        digest = sha256_json(digest_body)
        if payload["roster_id"] != digest or payload["roster_sha256"] != digest:
            raise ContractError("universe_roster_hash_mismatch", "roster id/hash must bind the immutable source and sample manifest")
        anchor = _parse_time(payload["anchor_at"], "anchor_at")
        created = _parse_time(payload["created_at"], "created_at")
        if isinstance(anchor, datetime) and isinstance(created, datetime) and created > anchor:
            raise ContractError("universe_roster_created_after_anchor", "roster must be frozen no later than its anchor")
    if record_type == "retrieval_run":
        for field in ("semantic_candidates", "price_shape_candidates", "intersection", "counterexamples", "controls"):
            if not isinstance(payload[field], list): raise ContractError("invalid_retrieval_candidates", field)
        for field in ("candidate_counts", "filter_counts"):
            if not isinstance(payload[field], dict): raise ContractError("invalid_retrieval_counts", field)
    if record_type == "factor_observation":
        refs = payload["input_refs"]
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, dict) for ref in refs):
            raise ContractError("factor_input_refs_required", "factor observations require source/input references")
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        if payload["availability"] == "available" and payload["factor_status"] in {"candidate", "not_confirmed", "suspended", "retired"} and metadata.get("trial_approved") is True:
            raise ContractError("factor_promotion_mismatch", "candidate/unconfirmed factor cannot be marked trial-approved")
    if record_type == "event":
        value_type, value = payload["value_type"], payload["value"]
        if value_type == "numeric" and value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value))):
            raise ContractError("invalid_event_value", "numeric event value must be finite or null")
        if value_type == "categorical" and value is not None and not isinstance(value, str):
            raise ContractError("invalid_event_value", "categorical event value must be text")
        if value_type == "not_stated" and value is not None:
            raise ContractError("invalid_event_value", "not_stated event must keep value null")
        if value_type == "unknown" and value is not None:
            raise ContractError("invalid_event_value", "unknown event value must remain null")
        if value is None and not payload.get("value_missing_reason"):
            raise ContractError("missing_value_reason", "null event value needs a reason")
    if record_type == "conflict_group":
        kind = payload["record_type"]
        if not _contains(kind, {"event", "relation"}):
            raise ContractError("invalid_conflict_group_type", "conflict group must reference event or relation records")
        members = payload["member_refs"]
        if not isinstance(members, list) or len(members) < 2 or len(members) > 500:
            raise ContractError("conflict_group_members_required", "between two and 500 member revisions are required")
        member_keys = []
        for ref in members:
            if not isinstance(ref, dict) or set(ref) != {"record_type", "record_id", "revision", "payload_sha256"}:
                raise ContractError("invalid_conflict_group_member", "member reference fields are invalid")
            if (ref.get("record_type") != kind or not isinstance(ref.get("record_id"), str) or not ref["record_id"].strip()
                    or isinstance(ref.get("revision"), bool) or not isinstance(ref.get("revision"), int) or ref["revision"] < 1
                    or not isinstance(ref.get("payload_sha256"), str) or not _SHA256.fullmatch(ref["payload_sha256"])):
                raise ContractError("invalid_conflict_group_member", "member identity or hash is invalid")
            member_keys.append((ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]))
        if len(member_keys) != len(set(member_keys)):
            raise ContractError("conflict_group_duplicate_member", "one exact record revision may appear only once")
        if member_keys != sorted(member_keys):
            raise ContractError("conflict_group_member_order", "member references must be sorted")
        identity_members = payload["identity_member_refs"]
        if not isinstance(identity_members, list) or not 2 <= len(identity_members) <= 100:
            raise ContractError("conflict_group_identity_members_required", "two to 100 initial reviewed members are required")
        identity_keys = []
        for ref in identity_members:
            if (not isinstance(ref, dict) or set(ref) != {"record_type", "record_id", "revision", "payload_sha256"}
                    or ref.get("record_type") != kind or not isinstance(ref.get("record_id"), str)
                    or not ref["record_id"].strip() or isinstance(ref.get("revision"), bool)
                    or not isinstance(ref.get("revision"), int) or ref["revision"] < 1
                    or not isinstance(ref.get("payload_sha256"), str) or not _SHA256.fullmatch(ref["payload_sha256"])):
                raise ContractError("invalid_conflict_group_identity_member", "initial member reference is invalid")
            identity_keys.append((ref["record_type"], ref["record_id"], ref["revision"], ref["payload_sha256"]))
        if identity_keys != sorted(set(identity_keys)) or not set(identity_keys).issubset(set(member_keys)):
            raise ContractError("conflict_group_identity_members_mismatch", "initial members must be unique, ordered and retained")
        expected_id = sha256_json({"record_type": kind, "identity_member_refs": identity_members})
        if payload["conflict_group_id"] != expected_id:
            raise ContractError("conflict_group_identity_mismatch", "group id must bind its type and initial reviewed members")
        for field in ("reviewer_ref", "reason"):
            value = payload[field]
            max_length = 256 if field == "reviewer_ref" else 2000
            if not isinstance(value, str) or not value.strip() or len(value) > max_length:
                raise ContractError("conflict_group_review_required", f"{field} is required and bounded")
        if not isinstance(payload["review_evidence_sha256"], str) or not _SHA256.fullmatch(payload["review_evidence_sha256"]):
            raise ContractError("conflict_group_evidence_hash_required", "review evidence requires a SHA-256")
        created = _parse_time(payload["created_at"], "created_at")
        reviewed = _parse_time(payload["reviewed_at"], "reviewed_at")
        if isinstance(created, datetime) and isinstance(reviewed, datetime) and reviewed < created:
            raise ContractError("conflict_group_review_clock", "reviewed_at cannot precede created_at")
    if record_type == "instrument":
        for field in ("valid_from", "valid_to", "listing_date", "delisting_date"):
            value = payload.get(field)
            if value is not None and (not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
                raise ContractError("invalid_validity_date", field)
            if value is not None:
                try:
                    date.fromisoformat(value)
                except ValueError as exc:
                    raise ContractError("invalid_validity_date", field) from exc
        listing = payload.get("listing_date")
        delisting = payload.get("delisting_date")
        if listing is not None and delisting is not None and date.fromisoformat(delisting) < date.fromisoformat(listing):
            raise ContractError("invalid_listing_interval", "delisting_date before listing_date")
    if record_type == "entity":
        if not isinstance(payload["canonical_name"], str) or not payload["canonical_name"].strip():
            raise ContractError("invalid_entity_name", "canonical_name is required")
        if not isinstance(payload["aliases"], list) or any(not isinstance(item, str) or not item.strip() for item in payload["aliases"]):
            raise ContractError("invalid_entity_aliases", "aliases must be non-empty strings")
        if not isinstance(payload["source_refs"], list) or any(not isinstance(item, dict) for item in payload["source_refs"]):
            raise ContractError("invalid_entity_sources", "source_refs must be objects")
    if record_type == "forecast_run":
        if not isinstance(payload["snapshot_id"], str) or not payload["snapshot_id"].strip():
            raise ContractError("invalid_run_snapshot_id", "snapshot_id must be non-empty text")
        if type(payload["snapshot_revision"]) is not int or payload["snapshot_revision"] != 1:
            raise ContractError("invalid_run_snapshot_revision", "immutable snapshot revision must be 1")
        started = _parse_time(payload["started_at"], "started_at")
        completed = _parse_time(payload["created_at"], "created_at")
        if not isinstance(started, datetime) or not isinstance(completed, datetime) or completed < started:
            raise ContractError("invalid_run_clock", "run completion must not precede start")
    if record_type == "forecast_snapshot":
        status, direction = payload["output_status"], payload["direction"]
        created = _parse_time(payload["created_at"], "created_at")
        anchor_value = _parse_time(payload["anchor_at"], "anchor_at")
        if isinstance(created, datetime) and isinstance(anchor_value, datetime) and created < anchor_value:
            raise ContractError("invalid_snapshot_clock", "created_at cannot precede its forecast anchor")
        if status in {"up", "down"} and direction != status:
            raise ContractError("direction_status_mismatch", "direction must match output_status")
        if status in {"abstain", "unavailable"} and direction not in {None, "unknown"}:
            raise ContractError("direction_status_mismatch", "abstain/unavailable cannot carry a directional output")
        if status in {"abstain", "unavailable"} and not payload["reason_codes"]:
            raise ContractError("missing_reason", "abstain/unavailable requires reason_codes")
        if payload["calibration_status"] != "calibrated" and payload.get("probability") is not None:
            raise ContractError("uncalibrated_probability", "probability must be null unless calibrated")
    if record_type == "factor_observation" and payload["availability"] != "available" and payload["value"] is not None:
        raise ContractError("unknown_factor_value", "missing/conflict/unknown factor cannot carry a value")
    if record_type == "factor_observation" and payload["availability"] == "available":
        value = payload["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ContractError("invalid_factor_value", "available factor value must be finite numeric")
    if record_type == "bar" and payload["quality_status"] == "valid" and payload["trade_status"] == "traded":
        prices = [payload.get(field) for field in ("open", "high", "low", "close")]
        if any(value is None or value <= 0 for value in prices):
            raise ContractError("invalid_valid_bar_prices", "valid traded bar requires positive OHLC")
        if payload["high"] < max(payload["open"], payload["close"], payload["low"]) or payload["low"] > min(payload["open"], payload["close"], payload["high"]):
            raise ContractError("invalid_ohlc_order", "high/low inconsistent with OHLC")
        for field in ("volume", "amount"):
            value = payload.get(field)
            if value is not None and value < 0:
                raise ContractError("invalid_bar_quantity", f"{field} cannot be negative")
    if "probability" in payload and payload["probability"] is not None and not 0.0 <= float(payload["probability"]) <= 1.0:
        raise ContractError("invalid_probability", "probability must be in [0,1]")
    canonical_json(payload)
    return dict(payload)


def pit_availability(record_type: str, payload: dict[str, Any], anchor_at: str) -> tuple[bool, str]:
    """Conservative as-of gate; date-only evidence is usable from the next Shanghai date."""
    if not isinstance(record_type, str) or record_type not in _SCHEMA: return False, "unknown_record_type"
    if not isinstance(payload, dict): return False, "invalid_record"
    try: anchor = _parse_time(anchor_at, "anchor_at")
    except ContractError: return False, "invalid_anchor"
    if not isinstance(anchor, datetime): return False, "invalid_anchor"
    if record_type in {"conflict_group", "forecast_run"}:
        for field in (("created_at", "reviewed_at") if record_type == "conflict_group" else ("started_at", "created_at")):
            value = payload.get(field)
            if value is None:
                return False, f"missing_{field}"
            try:
                parsed = _parse_time(value, field)
            except ContractError:
                return False, f"invalid_{field}"
            if not isinstance(parsed, datetime) or parsed > anchor:
                return False, f"{field}_after_anchor"
        return True, "available"
    precision = payload.get("time_precision", payload.get("knowledge_precision", "instant"))
    if not _contains(precision, {"instant", "date", "unknown"}):
        return False, "invalid_time_precision"
    if precision == "unknown": return False, "unknown_time_precision"
    fields = ("published_at","first_seen_at") if record_type in {"source_document","event","relation","entity"} else (("knowledge_at",) if record_type in {"instrument", "factor_definition"} else ())
    for field in fields:
        value=payload.get(field)
        if value is None: return False, f"missing_{field}"
        try: parsed=_parse_time(value,field,precision=="date")
        except ContractError: return False, f"invalid_{field}"
        if precision=="date":
            if not isinstance(parsed,date) or isinstance(parsed,datetime): return False, f"precision_mismatch_{field}"
            if parsed >= anchor.astimezone(_MARKET_TZ).date(): return False, f"{field}_date_not_proven_before_anchor"
        else:
            if not isinstance(parsed,datetime) or parsed > anchor: return False, f"{field}_after_anchor"
    if record_type == "source_document" and payload.get("status_changed_at") is not None:
        status_precision = payload.get("status_time_precision")
        if not _contains(status_precision, {"instant", "date"}):
            return False, "invalid_status_time_precision"
        try:
            status_time = _parse_time(payload["status_changed_at"], "status_changed_at", status_precision == "date")
        except ContractError:
            return False, "invalid_status_changed_at"
        if status_precision == "date":
            if not isinstance(status_time, date) or isinstance(status_time, datetime):
                return False, "status_time_precision_mismatch"
            if status_time >= anchor.astimezone(_MARKET_TZ).date():
                return False, "status_changed_at_date_not_proven_before_anchor"
        elif not isinstance(status_time, datetime) or status_time > anchor:
            return False, "status_changed_at_after_anchor"
    if record_type in {"event", "relation"} and payload.get("review_status") == "reviewed":
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        audits = metadata.get("review_audit") if isinstance(metadata.get("review_audit"), list) else []
        reviewed_at = next((item.get("reviewed_at") for item in reversed(audits) if isinstance(item, dict) and item.get("review_status") == "reviewed"), None)
        if reviewed_at is None:
            return False, "review_clock_missing"
        try:
            reviewed_clock = _parse_time(reviewed_at, "reviewed_at")
        except ContractError:
            return False, "review_clock_invalid"
        if not isinstance(reviewed_clock, datetime) or reviewed_clock > anchor:
            return False, "review_after_anchor"
    if record_type == "factor_definition" and payload.get("review_status") == "approved":
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        audits = metadata.get("review_audit") if isinstance(metadata.get("review_audit"), list) else []
        reviewed_at = next((item.get("reviewed_at") for item in reversed(audits) if isinstance(item, dict) and item.get("approved_for_research_trial") is True), None)
        if reviewed_at is None:
            return False, "factor_approval_clock_missing"
        try:
            reviewed_clock = _parse_time(reviewed_at, "factor_reviewed_at")
        except ContractError:
            return False, "factor_approval_clock_invalid"
        if not isinstance(reviewed_clock, datetime) or reviewed_clock > anchor:
            return False, "factor_approval_after_anchor"
    # A forecast is produced after its anchor by design; created_at is audit
    # metadata, while its inputs and model/fit cutoffs must be as-of the anchor.
    field = "available_at" if record_type=="factor_observation" else ("collected_at" if record_type in {"bar", "market_calendar"} else ("created_at" if record_type=="factor_weight_snapshot" else ("matured_at" if record_type=="label_event" else None)))
    if field:
        value=payload.get(field)
        if value is None: return False, f"missing_{field}"
        try: parsed=_parse_time(value,field)
        except ContractError: return False, f"invalid_{field}"
        if not isinstance(parsed,datetime) or parsed > anchor: return False, f"{field}_after_anchor"
    if record_type in {"factor_observation", "retrieval_run", "forecast_snapshot"}:
        try: record_anchor = _parse_time(str(payload.get("anchor_at", "")), "anchor_at")
        except ContractError: return False, "invalid_record_anchor"
        if not isinstance(record_anchor, datetime) or record_anchor > anchor: return False, "record_anchor_after_query"
    if record_type == "factor_weight_snapshot":
        if not _contains(payload.get("status"), {"trial", "approved"}):
            return False, "weight_snapshot_not_eligible"
        try: trained_through = _parse_time(str(payload.get("trained_through", "")), "trained_through")
        except ContractError: return False, "invalid_training_cutoff"
        if not isinstance(trained_through, datetime) or trained_through > anchor: return False, "training_cutoff_after_anchor"
    if record_type == "trial_spec":
        if not _contains(payload.get("status"), {"frozen", "running", "complete"}): return False, "trial_spec_not_frozen"
        try:
            fit_cutoff = _parse_time(str(payload.get("fit_data_cutoff", "")), "fit_data_cutoff")
            frozen_at = _parse_time(str(payload.get("frozen_at", "")), "frozen_at")
        except ContractError: return False, "invalid_trial_cutoff"
        if not isinstance(fit_cutoff, datetime) or fit_cutoff > anchor: return False, "fit_cutoff_after_anchor"
        if not isinstance(frozen_at, datetime) or frozen_at > anchor: return False, "trial_frozen_after_anchor"
    if record_type in {"instrument", "entity", "relation", "factor_definition"}:
        anchor_date = anchor.astimezone(_MARKET_TZ).date()
        precision = payload.get("time_precision", payload.get("knowledge_precision", "instant"))
        start_field, end_field = ("effective_from", "effective_to") if record_type == "factor_definition" else ("valid_from", "valid_to")
        for field in (start_field, end_field):
            value = payload.get(field)
            if value is None:
                continue
            try:
                # Instrument validity fields are contractually calendar dates;
                # knowledge_precision describes knowledge_at, not valid_from/to.
                date_precision = record_type == "instrument" or _contains(precision, {"date", "unknown"})
                parsed = _parse_time(value, field, date_precision)
            except ContractError:
                return False, f"invalid_{field}"
            effective = parsed if isinstance(parsed, date) and not isinstance(parsed, datetime) else parsed.astimezone(_MARKET_TZ).date()
            if field == start_field and effective > anchor_date:
                return False, "not_yet_effective"
            if field == end_field and anchor_date >= effective:
                return False, "validity_expired"
    if record_type == "bar":
        try:
            trade_day = date.fromisoformat(str(payload.get("trade_date", "")))
        except ValueError:
            return False, "invalid_trade_date"
        if trade_day > anchor.astimezone(_MARKET_TZ).date():
            return False, "trade_date_after_anchor"
    if record_type == "label_event" and payload.get("status") != "matured":
        return False, "label_not_matured"
    return True,"available"


def document_eligibility(source_document: dict[str, Any], anchor_at: str, purpose: str = "research") -> tuple[bool, str]:
    """Require both a permitted declared scope and point-in-time proof before retrieval."""
    if not isinstance(source_document, dict):
        return False, "invalid_source_document"
    if not _contains(purpose, {"research", "display", "redistribution"}):
        return False, "unknown_purpose"
    scope = source_document.get("license_scope")
    allowed = {
        "research": {"internal_research", "internal_display", "redistribution"},
        "display": {"internal_display", "redistribution"},
        "redistribution": {"redistribution"},
    }[purpose]
    if not _contains(scope, allowed):
        return False, "license_scope_unknown_or_insufficient"
    if source_document.get("capture_status") != "captured":
        return False, "source_not_captured"
    return pit_availability("source_document", source_document, anchor_at)

