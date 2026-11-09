"""Evidence-gated lifecycle registry for offline forecast models.

This module records explicit lifecycle transitions. It never promotes a model
from a score, trains or executes a model, or changes an online default.
Callers must provide an explicit registry path and evidence report path.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

SCHEMA_VERSION = "lumo-model-lifecycle-v1"
STATUSES = ("experimental", "shadow", "validated", "retired")
_TRANSITIONS = {
    "experimental": {"shadow", "retired"},
    "shadow": {"validated", "retired"},
    "validated": {"retired"},
    "retired": set(),
}
_HASH_LENGTH = 64


class LifecycleError(ValueError):
    """Stable lifecycle contract error with a machine-readable code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"model_lifecycle:{code}")


def _fail(code: str) -> None:
    raise LifecycleError(code)


def _text(value: Any, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _fail(code)
    return value.strip()


def _sha256(value: Any, code: str) -> str:
    value = _text(value, code).lower()
    if len(value) != _HASH_LENGTH or any(ch not in "0123456789abcdef" for ch in value):
        _fail(code)
    return value


def _finite_number(value: Any, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        _fail(code)
    return float(value)


def _string_list(value: Any, code: str) -> list[str]:
    if not isinstance(value, list) or not value:
        _fail(code)
    result = [_text(item, code) for item in value]
    if len(set(result)) != len(result):
        _fail(code)
    return sorted(result)


def _horizons(value: Any, code: str) -> list[int]:
    if not isinstance(value, list) or not value:
        _fail(code)
    if any(isinstance(item, bool) or not isinstance(item, int) or item not in (1, 2, 3) for item in value):
        _fail(code)
    result = sorted(set(value))
    if len(result) != len(value):
        _fail(code)
    return result


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LifecycleError("json_value_invalid") from exc


def _load_registry(path: Path) -> dict[str, Any]:
    if not path.is_file():
        _fail("registry_not_found")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LifecycleError("registry_read_invalid") from exc
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        _fail("registry_schema_unsupported")
    models = value.get("models")
    if not isinstance(models, dict):
        _fail("registry_models_invalid")
    return value


def _atomic_write(path: Path, registry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(registry, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temp_name = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except OSError as exc:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        raise LifecycleError("registry_write_failed") from exc


def _sha256_file(path: Path, code: str) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise LifecycleError(code) from exc
    return digest.hexdigest()


_ARTIFACT_HASH_FIELDS = {
    "model": "model_sha256",
    "code": "code_sha256",
    "factor": "factor_sha256",
    "feature_schema": "feature_schema_sha256",
    "target": "target_sha256",
}


def _resolve_file_reference(reference: Any, base: Path, code: str) -> dict[str, str]:
    if not isinstance(reference, dict):
        _fail(code)
    raw_path = _text(reference.get("path"), code)
    expected = _sha256(reference.get("sha256"), code)
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = base / path
    path = path.resolve()
    if not path.is_file() or _sha256_file(path, code) != expected:
        _fail(code)
    return {"path": str(path), "sha256": expected}


def _normalize_artifact_files(value: Any, hash_fields: Mapping[str, str], base: Path, code: str) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict) or set(value) != set(_ARTIFACT_HASH_FIELDS):
        _fail(code)
    normalized: dict[str, dict[str, str]] = {}
    for artifact, hash_field in _ARTIFACT_HASH_FIELDS.items():
        reference = _resolve_file_reference(value.get(artifact), base, code)
        expected = _sha256(hash_fields.get(hash_field), code)
        if reference["sha256"] != expected:
            _fail(code)
        normalized[artifact] = reference
    return normalized


def _normalize_dependency_locks(value: Any, base: Path, code: str) -> list[dict[str, str]]:
    if not isinstance(value, list) or not value:
        _fail(code)
    normalized = [_resolve_file_reference(item, base, code) for item in value]
    paths = [item["path"] for item in normalized]
    if len(paths) != len(set(paths)):
        _fail(code)
    return normalized


def _contains_execution_blocker(report: dict[str, Any]) -> bool:
    statuses = (report.get("status"), report.get("model_execution_status"), report.get("execution_status"))
    if any(isinstance(value, str) and value.strip().lower() in {"blocked", "blocked_unimplemented", "failed", "rejected"}
           for value in statuses):
        return True
    for field in ("implementation_blockers", "blockers", "error_codes", "missing_reasons"):
        values = report.get(field)
        if not isinstance(values, list):
            continue
        if any(isinstance(value, str) and (
            "MODEL_EXECUTION_NOT_IMPLEMENTED" in value.upper()
            or "BLOCKED" in value.upper()
            or "NOT_IMPLEMENTED" in value.upper()
        ) for value in values):
            return True
    resource = report.get("resource_usage")
    enforcement = resource.get("enforcement") if isinstance(resource, dict) else None
    return isinstance(enforcement, dict) and enforcement.get("status") == "blocked"


def _validate_mature_effect_report(report: dict[str, Any], model: dict[str, Any]) -> None:
    identity_fields = {
        "model_id": model["model_id"],
        "task_type": model["task_type"],
        "model_sha256": model["model_sha256"],
        "factor_version": model["factor_version"],
        "factor_sha256": model["factor_sha256"],
        "code_sha256": model["code_sha256"],
        "feature_schema_sha256": model["feature_schema_sha256"],
        "target_sha256": model["target_sha256"],
        "target_definition": model["target_definition"],
        "security_scope": model["security_scope"],
        "horizons": model["horizons"],
        "data_conditions": model["data_conditions"],
        "candidate_manifest_sha256": model["candidate_manifest_sha256"],
        "dependency_versions": model["dependency_versions"],
    }
    for field, expected in identity_fields.items():
        actual = report.get(field)
        if actual is None:
            _fail(f"validated_p7_report_{field}_missing")
        if field in {"model_sha256", "factor_sha256", "code_sha256", "feature_schema_sha256",
                     "target_sha256", "candidate_manifest_sha256"}:
            try:
                actual = _sha256(actual, f"validated_p7_report_{field}_invalid")
            except LifecycleError as exc:
                raise LifecycleError(f"validated_p7_report_{field}_invalid") from exc
        elif field == "task_type":
            actual = _text(actual, "validated_p7_report_task_type_invalid")
        elif field == "model_id":
            actual = _text(actual, "validated_p7_report_model_id_invalid")
        elif field == "factor_version":
            actual = _text(actual, "validated_p7_report_factor_version_invalid")
        elif field == "target_definition":
            actual = _text(actual, "validated_p7_report_target_definition_invalid")
        elif field == "security_scope":
            actual = _string_list(actual, "validated_p7_report_security_scope_invalid")
        elif field == "horizons":
            actual = _horizons(actual, "validated_p7_report_horizons_invalid")
        if _canonical_json(actual) != _canonical_json(expected):
            _fail(f"validated_p7_report_{field}_mismatch")
    if report.get("effect_status") != "confirmed":
        _fail("validated_p7_effect_not_confirmed")
    if report.get("synthetic") is not False or report.get("evidence_origin") != "matured_real_out_of_sample":
        _fail("validated_p7_synthetic_evidence_rejected")
    if report.get("dataset_kind") != "confirmation":
        _fail("validated_p7_confirmation_dataset_required")
    requested = report.get("requested_slots")
    mature = report.get("mature_labels")
    unmatured = report.get("unmatured_labels")
    counts = (requested, mature, unmatured)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts):
        _fail("validated_p7_label_maturity_invalid")
    if requested <= 0 or mature <= 0 or mature + unmatured != requested:
        _fail("validated_p7_label_maturity_incomplete")


def _lab_registry_path(value: str | Path) -> Path:
    """Keep lifecycle writes inside the isolated research scratch tree."""
    path = Path(value).expanduser().resolve()
    project_root = Path(__file__).resolve().parents[1]
    try:
        relative = path.relative_to(project_root)
    except ValueError:
        _fail("registry_path_outside_project")
    if not relative.parts or relative.parts[0] != "lab_tmp":
        _fail("registry_path_outside_lab_tmp")
    return path


def initialize_registry(registry_path: str | Path) -> Path:
    """Create an empty registry at an explicit path; never overwrite."""
    path = _lab_registry_path(registry_path)
    if path.exists():
        _fail("registry_already_exists")
    registry = {"schema_version": SCHEMA_VERSION, "models": {}}
    _atomic_write(path, registry)
    return path


def register_model(registry_path: str | Path, specification: Mapping[str, Any]) -> dict[str, Any]:
    """Register one artifact as experimental. No other initial state is allowed."""
    if not isinstance(specification, Mapping):
        _fail("model_spec_invalid")
    path = _lab_registry_path(registry_path)
    registry = _load_registry(path)
    model_id = _text(specification.get("model_id"), "model_id_missing")
    if model_id in registry["models"]:
        _fail("model_id_already_registered")
    if specification.get("status", "experimental") != "experimental":
        _fail("initial_status_must_be_experimental")
    horizons = _horizons(specification.get("horizons"), "horizons_invalid")
    scope = _string_list(specification.get("security_scope"), "security_scope_invalid")
    data_conditions = specification.get("data_conditions")
    dependency_versions = specification.get("dependency_versions")
    if not isinstance(data_conditions, dict) or not data_conditions:
        _fail("data_conditions_invalid")
    if not isinstance(dependency_versions, dict) or not dependency_versions:
        _fail("dependency_versions_invalid")
    candidate_manifest_path = Path(
        _text(specification.get("candidate_manifest_path"), "candidate_manifest_path_missing")
    ).expanduser().resolve()
    candidate_manifest_sha256 = _sha256(
        specification.get("candidate_manifest_sha256"), "candidate_manifest_sha256_invalid"
    )
    if not candidate_manifest_path.is_file():
        _fail("candidate_manifest_not_found")
    if _sha256_file(candidate_manifest_path, "candidate_manifest_read_failed") != candidate_manifest_sha256:
        _fail("candidate_manifest_hash_mismatch")
    try:
        candidate_manifest = json.loads(candidate_manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LifecycleError("candidate_manifest_read_invalid") from exc
    if not isinstance(candidate_manifest, dict):
        _fail("candidate_manifest_not_object")
    if candidate_manifest.get("model_id") != model_id:
        _fail("candidate_manifest_model_id_mismatch")
    manifest_fields = (
        "model_id", "task_type", "security_scope", "horizons", "data_conditions",
        "training_cutoff", "model_sha256", "code_sha256", "feature_schema_sha256",
        "target_sha256", "factor_version", "factor_sha256", "target_definition",
        "dependency_versions", "artifact_files", "dependency_lock_files",
    )
    for field in manifest_fields:
        if _canonical_json(candidate_manifest.get(field)) != _canonical_json(specification.get(field)):
            _fail("candidate_manifest_binding_mismatch")
    hash_fields = {
        field: _sha256(specification.get(field), f"{field}_invalid")
        for field in _ARTIFACT_HASH_FIELDS.values()
    }
    artifact_files = _normalize_artifact_files(
        specification.get("artifact_files"), hash_fields, candidate_manifest_path.parent,
        "candidate_artifact_file_missing_or_hash_mismatch",
    )
    dependency_lock_files = _normalize_dependency_locks(
        specification.get("dependency_lock_files"), candidate_manifest_path.parent,
        "candidate_dependency_lock_missing_or_hash_mismatch",
    )
    model = {
        "model_id": model_id,
        "status": "experimental",
        "task_type": _text(specification.get("task_type"), "task_type_missing"),
        "security_scope": scope,
        "horizons": horizons,
        "data_conditions": data_conditions,
        "training_cutoff": _text(specification.get("training_cutoff"), "training_cutoff_missing"),
        "model_sha256": _sha256(specification.get("model_sha256"), "model_sha256_invalid"),
        "code_sha256": _sha256(specification.get("code_sha256"), "code_sha256_invalid"),
        "feature_schema_sha256": _sha256(
            specification.get("feature_schema_sha256"), "feature_schema_sha256_invalid"
        ),
        "target_sha256": _sha256(specification.get("target_sha256"), "target_sha256_invalid"),
        "factor_version": _text(specification.get("factor_version"), "factor_version_missing"),
        "factor_sha256": _sha256(specification.get("factor_sha256"), "factor_sha256_invalid"),
        "target_definition": _text(specification.get("target_definition"), "target_definition_missing"),
        "dependency_versions": dependency_versions,
        "dependency_lock_files": dependency_lock_files,
        "artifact_files": artifact_files,
        "candidate_manifest_path": str(candidate_manifest_path),
        "candidate_manifest_sha256": candidate_manifest_sha256,
        "created_at_utc": _utc_now(),
        "transitions": [],
    }
    _canonical_json(model)
    registry["models"][model_id] = model
    _atomic_write(path, registry)
    return model


def _read_evidence(evidence: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(evidence, Mapping):
        _fail("transition_evidence_required")
    report_path = Path(_text(evidence.get("report_path"), "evidence_report_path_missing")).expanduser().resolve()
    if not report_path.is_file():
        _fail("evidence_report_not_found")
    expected_hash = _sha256(evidence.get("report_sha256"), "evidence_report_sha256_invalid")
    digest = hashlib.sha256()
    try:
        with report_path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LifecycleError("evidence_report_read_invalid") from exc
    if digest.hexdigest() != expected_hash:
        _fail("evidence_report_hash_mismatch")
    if not isinstance(report, dict):
        _fail("evidence_report_not_object")
    return dict(evidence), report


def _validate_validated_evidence(model: dict[str, Any], evidence: dict[str, Any], report: dict[str, Any]) -> None:
    required_text = ("task_id", "task_type", "dataset_kind", "command")
    for key in required_text:
        _text(evidence.get(key), f"validated_evidence_{key}_missing")
    if evidence["task_type"] != model["task_type"]:
        _fail("validated_task_type_mismatch")
    if evidence["dataset_kind"] != "confirmation":
        _fail("validated_confirmation_dataset_required")
    if _string_list(evidence.get("security_scope"), "validated_scope_invalid") != model["security_scope"]:
        _fail("validated_scope_mismatch")
    if _horizons(evidence.get("horizons"), "validated_horizons_invalid") != model["horizons"]:
        _fail("validated_horizons_mismatch")
    conditions = evidence.get("data_conditions")
    if not isinstance(conditions, dict) or _canonical_json(conditions) != _canonical_json(model["data_conditions"]):
        _fail("validated_data_conditions_mismatch")
    if _sha256(evidence.get("model_sha256"), "validated_model_sha256_invalid") != model["model_sha256"]:
        _fail("validated_model_sha256_mismatch")
    if _sha256(evidence.get("factor_sha256"), "validated_factor_sha256_invalid") != model["factor_sha256"]:
        _fail("validated_factor_sha256_mismatch")
    for field in ("code_sha256", "feature_schema_sha256", "target_sha256"):
        if _sha256(evidence.get(field), f"validated_{field}_invalid") != model[field]:
            _fail(f"validated_{field}_mismatch")
    if _sha256(evidence.get("candidate_manifest_sha256"), "validated_candidate_manifest_sha256_invalid") != model[
        "candidate_manifest_sha256"
    ]:
        _fail("validated_candidate_manifest_mismatch")
    manifest_path = Path(model["candidate_manifest_path"])
    if not manifest_path.is_file() or _sha256_file(manifest_path, "candidate_manifest_read_failed") != model[
        "candidate_manifest_sha256"
    ]:
        _fail("candidate_manifest_changed_or_missing")
    if _canonical_json(evidence.get("artifact_files")) != _canonical_json(model["artifact_files"]):
        _fail("validated_artifact_file_binding_mismatch")
    for artifact, reference in model["artifact_files"].items():
        observed_hash = _sha256_file(Path(reference["path"]), "validated_artifact_file_unreadable")
        if observed_hash != reference["sha256"] or observed_hash != model[_ARTIFACT_HASH_FIELDS[artifact]]:
            _fail("validated_artifact_file_hash_mismatch")
    if _canonical_json(evidence.get("dependency_versions")) != _canonical_json(model["dependency_versions"]):
        _fail("validated_dependency_versions_mismatch")
    if _canonical_json(evidence.get("dependency_lock_files")) != _canonical_json(model["dependency_lock_files"]):
        _fail("validated_dependency_lock_binding_mismatch")
    for reference in model["dependency_lock_files"]:
        if _sha256_file(Path(reference["path"]), "validated_dependency_lock_unreadable") != reference["sha256"]:
            _fail("validated_dependency_lock_hash_mismatch")
    requested = evidence.get("requested_slots")
    mature = evidence.get("mature_labels")
    unmatured = evidence.get("unmatured_labels")
    counts = (requested, mature, unmatured)
    if any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in counts):
        _fail("validated_label_maturity_invalid")
    if requested <= 0 or mature <= 0 or mature + unmatured != requested:
        _fail("validated_label_maturity_incomplete")
    if evidence.get("report_reproducible") is not True:
        _fail("validated_report_not_reproducible")
    if evidence.get("acceptance_status") != "PASS" or evidence.get("effect_status") != "confirmed":
        _fail("validated_acceptance_not_confirmed")
    if evidence.get("evidence_origin") != "matured_real_out_of_sample" or evidence.get("synthetic") is not False:
        _fail("validated_real_mature_evidence_required")
    if evidence.get("model_execution_status") != "implemented":
        _fail("validated_model_execution_blocked")
    preregistered = evidence.get("preregistered_effect")
    if not isinstance(preregistered, dict):
        _fail("validated_preregistered_effect_missing")
    required_preregistered = (
        "primary_metric", "direction", "improvement_threshold", "tail_metric",
        "tail_direction", "tail_tolerance",
    )
    if any(key not in preregistered or preregistered[key] in (None, "") for key in required_preregistered):
        _fail("validated_preregistered_effect_incomplete")
    _text(preregistered.get("primary_metric"), "validated_primary_metric_missing")
    if preregistered.get("direction") not in {"higher_is_better", "lower_is_better"}:
        _fail("validated_primary_metric_direction_invalid")
    _text(preregistered.get("tail_metric"), "validated_tail_metric_missing")
    threshold = _finite_number(preregistered.get("improvement_threshold"), "validated_threshold_invalid")
    if preregistered.get("tail_direction") not in {"higher_is_better", "lower_is_better"}:
        _fail("validated_tail_metric_direction_invalid")
    tolerance = _finite_number(preregistered.get("tail_tolerance"), "validated_tail_tolerance_invalid")
    if threshold < 0 or tolerance < 0:
        _fail("validated_preregistered_threshold_invalid")
    prereg_record = evidence.get("preregistration_record")
    if not isinstance(prereg_record, dict):
        _fail("validated_preregistration_record_missing")
    prereg_path = Path(_text(prereg_record.get("path"), "validated_preregistration_path_missing")).expanduser().resolve()
    prereg_hash = _sha256(prereg_record.get("sha256"), "validated_preregistration_sha256_invalid")
    if not prereg_path.is_file() or _sha256_file(prereg_path, "validated_preregistration_read_failed") != prereg_hash:
        _fail("validated_preregistration_hash_mismatch")
    try:
        prereg_document = json.loads(prereg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LifecycleError("validated_preregistration_invalid") from exc
    if not isinstance(prereg_document, dict) or _canonical_json(prereg_document) != _canonical_json(preregistered):
        _fail("validated_preregistration_binding_mismatch")
    effect_result = evidence.get("effect_result")
    if not isinstance(effect_result, dict):
        _fail("validated_effect_result_missing")
    observed = _finite_number(effect_result.get("observed_improvement"), "validated_observed_improvement_invalid")
    interval = effect_result.get("confidence_interval")
    if not isinstance(interval, dict):
        _fail("validated_confidence_interval_invalid")
    lower = _finite_number(interval.get("lower"), "validated_confidence_interval_invalid")
    upper = _finite_number(interval.get("upper"), "validated_confidence_interval_invalid")
    if threshold < 0 or lower > upper or lower < threshold or observed < threshold:
        _fail("validated_primary_metric_threshold_not_met")
    tail = effect_result.get("tail_nonworsening")
    if not isinstance(tail, dict) or tail.get("passed") is not True:
        _fail("validated_tail_nonworsening_not_met")
    if tail.get("metric") != preregistered["tail_metric"] or tail.get("direction") != preregistered[
        "tail_direction"
    ]:
        _fail("validated_tail_metric_binding_mismatch")
    baseline = _finite_number(tail.get("baseline"), "validated_tail_baseline_invalid")
    candidate = _finite_number(tail.get("candidate"), "validated_tail_candidate_invalid")
    if _finite_number(tail.get("tolerance"), "validated_tail_tolerance_invalid") != tolerance or (
        preregistered["tail_direction"] == "higher_is_better" and candidate < baseline - tolerance
    ) or (
        preregistered["tail_direction"] == "lower_is_better" and candidate > baseline + tolerance
    ):
        _fail("validated_tail_nonworsening_not_met")
    approval = evidence.get("independent_approval")
    if not isinstance(approval, dict) or approval.get("independent") is not True:
        _fail("validated_independent_approval_missing")
    for field in ("approver_id", "approval_id", "approved_at"):
        _text(approval.get(field), f"validated_approval_{field}_missing")
    if not isinstance(approval.get("scope"), dict):
        _fail("validated_approval_scope_invalid")
    approval_path = Path(
        _text(approval.get("record_path"), "validated_approval_record_path_missing")
    ).expanduser().resolve()
    approval_hash = _sha256(approval.get("record_sha256"), "validated_approval_record_sha256_invalid")
    if not approval_path.is_file() or _sha256_file(approval_path, "validated_approval_record_read_failed") != approval_hash:
        _fail("validated_approval_record_hash_mismatch")
    try:
        approval_record = json.loads(approval_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise LifecycleError("validated_approval_record_invalid") from exc
    approval_payload = {key: value for key, value in approval.items() if key not in {"record_path", "record_sha256"}}
    if not isinstance(approval_record, dict) or _canonical_json(approval_record) != _canonical_json(approval_payload):
        _fail("validated_approval_record_binding_mismatch")
    if _canonical_json(approval["scope"]) != _canonical_json({
        "model_id": model["model_id"],
        "security_scope": model["security_scope"],
        "horizons": model["horizons"],
    }):
        _fail("validated_approval_scope_mismatch")
    report_refs = evidence.get("runner_reports")
    if not isinstance(report_refs, list) or not report_refs:
        _fail("validated_runner_reports_missing")
    report_components: set[str] = set()
    for reference in report_refs:
        if not isinstance(reference, dict):
            _fail("validated_runner_report_reference_invalid")
        component = _text(reference.get("component"), "validated_runner_report_component_missing").lower()
        if component not in {"p5", "p6", "p7"}:
            _fail("validated_runner_report_component_invalid")
        report_components.add(component)
        ref_path = Path(_text(reference.get("path"), "validated_runner_report_path_missing")).expanduser().resolve()
        ref_hash = _sha256(reference.get("sha256"), "validated_runner_report_sha256_invalid")
        if not ref_path.is_file() or _sha256_file(ref_path, "validated_runner_report_read_failed") != ref_hash:
            _fail("validated_runner_report_hash_mismatch")
        try:
            runner_report = json.loads(ref_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise LifecycleError("validated_runner_report_invalid") from exc
        if not isinstance(runner_report, dict):
            _fail("validated_runner_report_not_object")
        if component == "p6":
            if runner_report.get("model_execution_status") != "implemented" or _contains_execution_blocker(runner_report):
                _fail("validated_p6_model_execution_blocked")
        if component == "p7":
            _validate_mature_effect_report(runner_report, model)
    if not {"p5", "p6", "p7"}.issubset(report_components):
        _fail("validated_p5_p6_p7_reports_required")
    # The hashed JSON report itself must carry the same lifecycle binding. A
    # caller-supplied score or detached claim cannot establish validation.
    bound = report.get("model_lifecycle_evidence")
    if not isinstance(bound, dict):
        _fail("validated_report_binding_missing")
    fields = (
        "task_id", "task_type", "dataset_kind", "command", "security_scope", "horizons",
        "data_conditions", "requested_slots", "mature_labels", "unmatured_labels",
        "model_sha256", "factor_sha256", "code_sha256", "feature_schema_sha256", "target_sha256",
        "candidate_manifest_sha256", "artifact_files", "dependency_versions", "dependency_lock_files",
        "report_reproducible", "acceptance_status", "effect_status",
        "evidence_origin", "synthetic", "model_execution_status", "preregistered_effect",
        "independent_approval", "runner_reports", "preregistration_record", "effect_result",
    )
    for field in fields:
        left = evidence.get(field)
        right = bound.get(field)
        if field == "security_scope":
            left = _string_list(left, "validated_scope_invalid")
            right = _string_list(right, "validated_report_scope_invalid")
        elif field == "horizons":
            left = _horizons(left, "validated_horizons_invalid")
            right = _horizons(right, "validated_report_horizons_invalid")
        if _canonical_json(left) != _canonical_json(right):
            _fail("validated_report_binding_mismatch")


def transition_model(
    registry_path: str | Path,
    model_id: str,
    to_status: str,
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply one explicit evidence-backed transition; never auto-promote."""
    model_id = _text(model_id, "model_id_missing")
    to_status = _text(to_status, "target_status_invalid")
    if to_status not in STATUSES:
        _fail("target_status_invalid")
    path = _lab_registry_path(registry_path)
    registry = _load_registry(path)
    model = registry["models"].get(model_id)
    if not isinstance(model, dict):
        _fail("model_not_found")
    from_status = model.get("status")
    if to_status not in _TRANSITIONS.get(from_status, set()):
        _fail("transition_not_allowed")
    evidence_value, report = _read_evidence(evidence)
    _text(evidence_value.get("task_id"), "evidence_task_id_missing")
    _text(evidence_value.get("command"), "evidence_command_missing")
    _text(evidence_value.get("evidence_type"), "evidence_type_missing")
    if to_status == "validated":
        _validate_validated_evidence(model, evidence_value, report)
    event = {
        "from_status": from_status,
        "to_status": to_status,
        "transitioned_at_utc": _utc_now(),
        "report_path": str(Path(evidence_value["report_path"]).expanduser().resolve()),
        "report_sha256": evidence_value["report_sha256"].lower(),
        "task_id": evidence_value["task_id"],
        "command": evidence_value["command"],
        "evidence_type": evidence_value["evidence_type"],
        "evidence": evidence_value,
    }
    _canonical_json(event)
    model["status"] = to_status
    model["transitions"].append(event)
    _atomic_write(path, registry)
    return model


__all__ = [
    "LifecycleError", "SCHEMA_VERSION", "STATUSES", "initialize_registry",
    "register_model", "transition_model",
]
