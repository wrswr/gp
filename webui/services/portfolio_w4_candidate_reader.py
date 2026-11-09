"""Read W4 research candidates for C1 without performing writes or I/O elsewhere.

The caller must construct this object per request with the already validated
tenant root and the request's frozen identifiers. This adapter reads only the
tenant-local W4 JSONL ledger. W4 self-hashes establish ledger integrity, not
source authenticity; absent an independently verifiable source attestation,
rows are returned as blocked and can never become C1-ready.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any


_W4_SCHEMA = "w4-decision-ledger-v1"
_W4_SERVICE = "w4-multiday-decision-snapshot-v1"
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_LEDGER_FILES = {"manifest.jsonl", "candidates.jsonl"}


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=str).encode("utf-8")


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _json_safe(value: Any) -> Any:
    """Retain JSON request shapes while making malformed scalar values auditable."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else f"non_finite:{value}"
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return {"unsupported_type": type(value).__name__, "repr": repr(value)}


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_local_file(root: Path, path: Path) -> Path:
    """Resolve a regular file beneath root and reject symlink/reparse traversal."""
    lexical = path.absolute()
    if not _inside(root, lexical):
        raise ValueError("ledger_path_outside_trusted_tenant_root")
    current = root
    for component in lexical.relative_to(root).parts:
        current = current / component
        info = current.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if stat.S_ISLNK(info.st_mode) or (reparse and attributes & reparse):
            raise ValueError("ledger_reparse_path_rejected")
    resolved = path.resolve(strict=True)
    if not _inside(root, resolved):
        raise ValueError("ledger_path_outside_trusted_tenant_root")
    if not resolved.is_file():
        raise ValueError("ledger_file_missing_or_not_regular")
    return resolved


def _read_jsonl(root: Path, path: Path) -> list[dict[str, Any]]:
    safe_path = _resolve_local_file(root, path)
    # Open read-only and reject a file that changes while it is being read.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    descriptor = os.open(safe_path, flags)
    try:
        before = os.fstat(descriptor)
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            payload = stream.read()
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    signature_before = (before.st_size, before.st_mtime_ns, getattr(before, "st_ino", None))
    signature_after = (after.st_size, after.st_mtime_ns, getattr(after, "st_ino", None))
    if signature_before != signature_after:
        raise ValueError("ledger_file_changed_during_read")
    rows: list[dict[str, Any]] = []
    for raw in payload.splitlines():
        if not raw.strip():
            continue
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("ledger_jsonl_record_not_object")
        rows.append(value)
    return rows


def _blocked_record(code: Any, reason_codes: list[str], raw: dict[str, Any] | None = None) -> dict[str, Any]:
    """Represent a denominator member without inventing score, ref, or times."""
    record: dict[str, Any] = {
        "code": code,
        "status": "failed" if raw else "missing",
        "reason_codes": sorted(set(reason_codes)),
        "score_validation_status": "research_only",
        "score_type": "heuristic_ranking_not_forecast",
    }
    if raw is not None:
        record["record"] = raw
    return record


def _diagnostics(
    *,
    run_id: str,
    authenticated_user_id: str,
    tenant_owner_user_id: str,
    requested: list[Any],
    unique_requested: list[str],
    invalid_requested: list[Any],
    duplicate_requested: int,
    declared_total: int | None,
    blockers: list[str],
    complete: bool,
) -> dict[str, Any]:
    """Stable, caller-inspectable diagnostics; digest is not an attestation."""
    value = {
        "schema_version": "portfolio-w4-candidate-reader-diagnostics-v1",
        "run_id": run_id,
        "authenticated_user_id": authenticated_user_id or None,
        "tenant_owner_user_id": tenant_owner_user_id or None,
        "tenant_binding": ("caller_asserted_match" if authenticated_user_id
                           and authenticated_user_id == tenant_owner_user_id
                           else "blocked_missing_or_mismatched"),
        "requested_raw_count": len(requested),
        "requested_valid_unique_count": len(unique_requested),
        "requested_duplicate_occurrences": duplicate_requested,
        "requested_invalid_count": len(invalid_requested),
        "requested_invalid_values": _json_safe(invalid_requested),
        "manifest_roster_count": declared_total,
        "complete": complete,
        "reason_codes": sorted(set(blockers)),
        "ledger_hash_semantics": "integrity_only_not_source_authentication",
        "effect_status": "not_confirmed",
    }
    value["diagnostics_sha256"] = _sha256_json(value)
    return value


class PortfolioW4CandidateReader:
    """Callable C1 candidate reader bound to a trusted tenant and one W4 run.

    ``trusted_tenant_root`` must be selected by server code after authenticating
    the request; it is never accepted from request data. The matching owner IDs
    are the explicit server-side tenant binding passed at construction.
    ``expected_protocol_sha256`` is deployment-pinned, never inferred from W4.
    Local self-hashes establish integrity only, not source authenticity.
    """

    def __init__(
        self,
        *,
        trusted_tenant_root: str | Path,
        authenticated_user_id: str,
        tenant_owner_user_id: str,
        run_id: str,
        requested_codes: Any,
        as_of: str,
        source_id: str,
        source_kind: str = "screen",
        expected_protocol_id: str,
        expected_protocol_sha256: str,
    ) -> None:
        self._root_input = Path(trusted_tenant_root).expanduser()
        self._authenticated_user_id = str(authenticated_user_id or "").strip()
        self._tenant_owner_user_id = str(tenant_owner_user_id or "").strip()
        self._run_id = str(run_id or "").strip()
        self._requested_codes_input = requested_codes
        self._as_of_text = as_of
        self._source_id = source_id
        self._source_kind = source_kind
        self._protocol_id = expected_protocol_id
        self._protocol_sha256 = str(expected_protocol_sha256 or "").lower()

    def __call__(self, source_id: str, source_kind: str) -> dict[str, Any]:
        requested_is_list = isinstance(self._requested_codes_input, list)
        requested_raw = list(self._requested_codes_input) if requested_is_list else (
            [] if self._requested_codes_input is None else [self._requested_codes_input]
        )
        requested = _json_safe(requested_raw)
        unique_requested: list[str] = []
        seen_requested: set[str] = set()
        invalid_requested: list[Any] = []
        duplicate_requested = 0
        for value in requested_raw:
            if not isinstance(value, str) or not value.strip():
                invalid_requested.append(_json_safe(value))
                continue
            key = value.strip()
            if key in seen_requested:
                duplicate_requested += 1
                continue
            seen_requested.add(key)
            unique_requested.append(key)
        blockers: set[str] = set()
        if not requested_is_list:
            blockers.add("requested_codes_not_list")
        if invalid_requested:
            blockers.add("requested_code_not_string_or_blank")
        if source_id != self._source_id or source_kind != self._source_kind:
            blockers.add("request_source_binding_mismatch")
        if (not self._authenticated_user_id
                or self._authenticated_user_id != self._tenant_owner_user_id):
            blockers.add("trusted_server_tenant_binding_missing_or_mismatched")
        if not self._run_id or not _RUN_ID.fullmatch(self._run_id):
            blockers.add("run_id_invalid")
        as_of = _aware(self._as_of_text)
        if as_of is None:
            blockers.add("as_of_missing_or_timezone_unknown")
        if (not self._protocol_id or not _SHA256.fullmatch(self._protocol_sha256)):
            blockers.add("deployment_protocol_pin_missing_or_invalid")
        if not self._root_input.is_absolute():
            blockers.add("trusted_tenant_root_must_be_absolute")

        run_rows: list[dict[str, Any]] = []
        manifest: dict[str, Any] | None = None
        declared_total: int | None = None
        try:
            if blockers:
                raise ValueError("preflight_blocked")
            root = self._root_input.resolve(strict=True)
            if not root.is_dir():
                raise ValueError("trusted_tenant_root_not_directory")
            run_dir = root / "runtime" / "research_ledger" / _W4_SCHEMA / self._run_id
            manifest_path = run_dir / "manifest.jsonl"
            candidate_path = run_dir / "candidates.jsonl"
            if manifest_path.name not in _LEDGER_FILES or candidate_path.name not in _LEDGER_FILES:
                raise ValueError("ledger_filename_not_allowlisted")
            manifests = _read_jsonl(root, manifest_path)
            if len(manifests) != 1:
                raise ValueError("manifest_record_count_invalid")
            manifest = manifests[0]
            run_rows = _read_jsonl(root, candidate_path)
        except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            if not blockers:
                blockers.add(f"ledger_read_blocked:{type(exc).__name__}")

        if manifest is None:
            reasons = sorted(blockers or {"manifest_unavailable"})
            records = [_blocked_record(code, reasons) for code in unique_requested]
            diagnostic = _diagnostics(
                run_id=self._run_id, authenticated_user_id=self._authenticated_user_id,
                tenant_owner_user_id=self._tenant_owner_user_id, requested=requested,
                unique_requested=unique_requested, invalid_requested=invalid_requested,
                duplicate_requested=duplicate_requested, declared_total=None,
                blockers=reasons, complete=False,
            )
            for record in records:
                record["reader_diagnostics"] = diagnostic
            if not records:
                records.append(_blocked_record(None, reasons))
                records[-1]["reader_diagnostics"] = diagnostic
            return {"requested_codes": requested, "records": records, "source_total": None,
                    "complete": False, "blockers": reasons, "reader_diagnostics": diagnostic,
                    "effect_status": "not_confirmed"}

        declared = manifest.get("roster_count")
        if isinstance(declared, int) and not isinstance(declared, bool) and declared >= 0:
            declared_total = declared
        else:
            blockers.add("manifest_roster_count_invalid")

        manifest_digest = manifest.get("manifest_sha256")
        manifest_material = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
        if not isinstance(manifest_digest, str) or manifest_digest != _sha256_json(manifest_material):
            blockers.add("manifest_hash_mismatch")
        if manifest.get("schema_version") != _W4_SCHEMA or manifest.get("run_id") != self._run_id:
            blockers.add("manifest_identity_mismatch")
        if manifest.get("service_version") != _W4_SERVICE:
            blockers.add("w4_service_version_mismatch")
        if (manifest.get("protocol_id") != self._protocol_id
                or manifest.get("protocol_hash") != self._protocol_sha256):
            blockers.add("protocol_pin_mismatch")
        if manifest.get("run_status") != "prepared" or manifest.get("non_evaluable_reasons"):
            blockers.add("w4_run_non_evaluable")
        if manifest.get("universe_coverage") not in {"full", "candidate_pool"}:
            blockers.add("universe_coverage_unknown")
        if manifest.get("status") not in {"research_only", "prepared"}:
            blockers.add("w4_manifest_status_not_research_only")

        decision_at = _aware(manifest.get("decision_at"))
        cutoff_at = _aware(manifest.get("feature_cutoff_at"))
        if decision_at is None or cutoff_at is None:
            blockers.add("decision_or_feature_cutoff_missing_timezone")
        elif cutoff_at > decision_at or (as_of is not None and decision_at > as_of):
            blockers.add("decision_cutoff_after_capture_as_of")

        refs = manifest.get("input_refs")
        if not isinstance(refs, list) or not refs:
            blockers.add("input_refs_missing")
            refs = []
        if manifest.get("input_refs_fingerprint") != _sha256_json(refs):
            blockers.add("input_refs_fingerprint_mismatch")
        for ref in refs:
            if not isinstance(ref, dict):
                blockers.add("input_ref_invalid")
                continue
            source = ref.get("source_id") or ref.get("endpoint_id")
            version = ref.get("source_contract_version")
            digest = ref.get("content_sha256") or ref.get("input_sha256")
            first = _aware(ref.get("first_available_at") or ref.get("source_first_available_at"))
            received = _aware(ref.get("received_at"))
            origin = str(ref.get("received_at_origin") or "unknown").lower()
            if (not source or not version or not isinstance(digest, str)
                    or not _SHA256.fullmatch(digest.lower()) or first is None or received is None
                    or origin == "unknown"):
                blockers.add("input_ref_provenance_incomplete")
            elif cutoff_at is not None and first > cutoff_at:
                blockers.add("input_ref_first_available_after_feature_cutoff")
            elif cutoff_at is not None and received > cutoff_at:
                blockers.add("input_ref_received_after_feature_cutoff")
            elif decision_at is not None and received > decision_at:
                blockers.add("input_ref_received_after_decision_at")
            payload_path = ref.get("payload_path")
            if not isinstance(payload_path, str) or not payload_path.strip():
                blockers.add("input_ref_payload_bytes_unverifiable")
                continue
            try:
                relative = Path(payload_path)
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("input_payload_path_not_relative")
                payload_file = _resolve_local_file(root, root / relative)
                file_digest = hashlib.sha256(payload_file.read_bytes()).hexdigest()
                if file_digest != str(digest).lower():
                    blockers.add("input_ref_payload_hash_mismatch")
            except (OSError, ValueError) as exc:
                blockers.add(f"input_ref_payload_unverifiable:{type(exc).__name__}")

        # W4 has no pinned source signer/verifier. Even an added attestation
        # field would be an untrusted self-claim until a verifier is configured.
        blockers.add("source_origin_not_independently_authenticated")
        blockers.add("w4_candidate_assessment_timestamp_semantics_unverified")

        if len(run_rows) != declared_total:
            blockers.add("roster_count_mismatch")
        normalized_rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in run_rows:
            row_digest = raw.get("record_sha256")
            material = {key: value for key, value in raw.items()
                        if key != "record_sha256"}
            if (not isinstance(row_digest, str) or row_digest != _sha256_json(material)
                    or raw.get("run_id") != self._run_id):
                blockers.add("candidate_record_hash_or_run_mismatch")
            code = str(raw.get("code") or raw.get("instrument_id") or "").strip()
            if not code or code in seen:
                blockers.add("roster_code_missing_or_duplicate")
            seen.add(code)
            normalized_rows.append(raw)

        hash_rows = [{key: value for key, value in row.items()
                      if key not in {"decision_id", "universe_snapshot_hash", "run_id", "record_sha256"}}
                     for row in normalized_rows]
        hash_rows.sort(key=lambda row: (str(row.get("exchange") or ""),
                                        str(row.get("code") or "")))
        if manifest.get("universe_snapshot_hash") != _sha256_json(hash_rows):
            blockers.add("universe_snapshot_hash_mismatch")
        if (declared_total is not None and len(unique_requested) != declared_total):
            blockers.add("requested_denominator_mismatch")
        actual_codes = {str(row.get("code") or row.get("instrument_id") or "").strip()
                        for row in normalized_rows}
        requested_normalized = {str(code or "").strip() for code in unique_requested}
        if actual_codes != requested_normalized:
            blockers.add("requested_roster_identity_mismatch")

        records: list[dict[str, Any]] = []
        rows_by_code = {str(row.get("code") or row.get("instrument_id") or "").strip(): row
                        for row in normalized_rows}
        for requested_code in unique_requested:
            code = str(requested_code or "").strip()
            raw = rows_by_code.get(code)
            if raw is None:
                records.append(_blocked_record(requested_code, ["requested_member_missing"]))
                continue
            local_blockers = set(blockers)
            assessment_ref = raw.get("assessment_ref")
            if not isinstance(assessment_ref, str) or not assessment_ref.strip():
                local_blockers.add("assessment_ref_missing_from_w4_record")
            score = raw.get("score")
            if score is None:
                score = raw.get("decision_score")
            try:
                finite_score = (not isinstance(score, bool) and isinstance(score, (int, float))
                                and math.isfinite(float(score)))
            except (TypeError, ValueError, OverflowError):
                finite_score = False
            if not finite_score:
                local_blockers.add("decision_score_missing_or_invalid")
            if raw.get("score_validation_status") != "research_only":
                local_blockers.add("score_research_only_status_missing")
            received = _aware(raw.get("received_at"))
            first = _aware(raw.get("first_available_at"))
            if received is None:
                local_blockers.add("assessment_received_at_missing_or_timezone_unknown")
            elif as_of is not None and received > as_of:
                local_blockers.add("assessment_received_at_after_as_of")
            if first is None:
                local_blockers.add("assessment_first_available_at_missing_or_timezone_unknown")
            elif cutoff_at is not None and first > cutoff_at:
                local_blockers.add("assessment_first_available_after_feature_cutoff")
            # The current W4 contract validates input_refs against feature_cutoff
            # and decision_at, but does not define roster received_at as the
            # assessment receipt clock. Keep the semantic blocker above even
            # when extension fields happen to contain parseable timestamps.
            if raw.get("eligibility") != "eligible" or raw.get("scope_membership") != "in":
                local_blockers.add("w4_member_not_confirmed_in_scope")

            record: dict[str, Any] = {
                "code": code,
                "status": "ready" if not local_blockers else "failed",
                "assessment_ref": assessment_ref if isinstance(assessment_ref, str) else None,
                "score": score if finite_score else None,
                "received_at": raw.get("received_at"),
                "first_available_at": raw.get("first_available_at"),
                "score_validation_status": "research_only",
                "score_type": "heuristic_ranking_not_forecast",
                "w4_run_id": self._run_id,
                "decision_id": raw.get("decision_id"),
                "record_sha256": raw.get("record_sha256"),
                "reason_codes": sorted(local_blockers),
                "record": raw,
            }
            records.append(record)

        complete = (not blockers and not invalid_requested and requested_is_list
                    and declared_total is not None
                    and len(unique_requested) == declared_total
                    and all(row.get("status") == "ready" for row in records))
        diagnostics = _diagnostics(
            run_id=self._run_id, authenticated_user_id=self._authenticated_user_id,
            tenant_owner_user_id=self._tenant_owner_user_id, requested=requested,
            unique_requested=unique_requested, invalid_requested=invalid_requested,
            duplicate_requested=duplicate_requested, declared_total=declared_total,
            blockers=sorted(blockers), complete=complete,
        )
        if not records:
            # C1 discards unknown top-level callback fields. Preserve the
            # diagnostic in its raw invalid-record audit even for an empty or
            # wholly invalid request cohort; this row is never a candidate.
            records.append(_blocked_record(None, sorted(blockers or {"requested_denominator_empty"})))
        for record in records:
            record["reader_diagnostics"] = diagnostics
        return {
            "requested_codes": requested,
            "records": records,
            "source_total": declared_total,
            "complete": complete,
            "blockers": sorted(blockers),
            "reader_diagnostics": diagnostics,
            "effect_status": "not_confirmed",
            "score_semantics": "research_only_heuristic_ranking_not_probability",
        }
