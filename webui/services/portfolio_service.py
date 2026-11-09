"""Explicitly injected portfolio composition service for isolated C5 research."""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime
import hashlib
import math
import marshal
from pathlib import Path
from typing import Any, Callable

from analysis.portfolio.contracts import canonical_hash
from webui.services.portfolio_snapshot_service import PortfolioSnapshotService


_ALLOCATION_CONSTRAINT_REASONS = frozenset({
    "locked_or_minimum_single_cap_conflict",
    "locked_or_minimum_stock_budget_conflict",
    "locked_industry_cap_conflict",
    "locked_risk_group_cap_conflict",
    "subset_exceeds_position_limit",
    "locked_holding_missing_from_subset",
    "subset_position_count_conflict",
    "policy_entry_not_allowed",
    "allocation_constraint_residual",
})


class PortfolioService:
    """Compose frozen portfolio stages without implicit providers or execution.

    C3/C4 adapters are explicit injections because those packages expose separate
    research contracts and must not be guessed or silently substituted here.
    """

    def __init__(
        self,
        *,
        snapshot_service: PortfolioSnapshotService,
        repository: Any | None = None,
        risk_builder: Callable[..., dict[str, Any]] | None = None,
        selection_builder: Callable[..., dict[str, Any]] | None = None,
        allocation_builder: Callable[..., dict[str, Any]] | None = None,
        forecast_builder: Callable[..., dict[str, Any]] | None = None,
        scenario_aggregator: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        if not isinstance(snapshot_service, PortfolioSnapshotService):
            raise ValueError("explicit_c1_snapshot_service_required")
        self._snapshots = snapshot_service
        self._repository = repository
        self._risk_builder = risk_builder
        self._selection_builder = selection_builder
        self._allocation_builder = allocation_builder
        self._forecast_builder = forecast_builder
        self._scenario_aggregator = scenario_aggregator

    @staticmethod
    def _error(stage: str, reason: str, exc: Exception | None = None) -> dict[str, str]:
        item = {"stage": stage, "reason_code": reason}
        if exc is not None:
            item["error_class"] = type(exc).__name__
            item["diagnostic"] = str(exc)
        return item

    @staticmethod
    def _counts(snapshot: Any) -> dict[str, Any]:
        if not isinstance(snapshot, dict):
            return {}
        counts = snapshot.get("counts")
        return deepcopy(counts) if isinstance(counts, dict) else {}

    @staticmethod
    def _forecast_counts(snapshot: Any) -> dict[str, Any]:
        if not isinstance(snapshot, dict):
            return {"requested_members": 0, "compatible_members": 0,
                    "missing_or_incompatible_members": 0, "invalid_forecasts": 0, "groups": []}
        keys = ("requested_members", "compatible_members", "missing_or_incompatible_members",
                "invalid_forecasts", "groups")
        return {key: deepcopy(snapshot.get(key)) for key in keys}

    @staticmethod
    def _scenario_coverage(snapshot: Any) -> dict[str, Any]:
        source = snapshot
        if isinstance(snapshot, dict) and isinstance(snapshot.get("c4_result"), dict):
            source = snapshot["c4_result"]
        groups = source.get("groups") if isinstance(source, dict) else None
        if not isinstance(groups, list):
            return {"groups": [], "group_member_rows_requested_sum": 0,
                    "group_member_rows_accepted_sum": 0, "group_member_rows_rejected_sum": 0,
                    "full_portfolio_groups": 0, "excluded_subset_groups": 0}
        groups = [g for g in groups if isinstance(g, dict)]
        requested = sum(g.get("requested_members", 0) for g in groups
                        if isinstance(g.get("requested_members"), int))
        compatible = sum(g.get("compatible_members", 0) for g in groups
                         if isinstance(g.get("compatible_members"), int))
        missing = sum(g.get("missing_members", 0) for g in groups
                      if isinstance(g.get("missing_members"), int))
        group_rows = [{"group_key": g.get("group_key"), "status": g.get("status"),
                       "requested_members": g.get("requested_members"),
                       "accepted_members": g.get("compatible_members"),
                       "rejected_members": g.get("missing_members"),
                       "scenarios": deepcopy(g.get("scenarios", []))} for g in groups]
        return {"groups": group_rows, "group_member_rows_requested_sum": requested,
                "group_member_rows_accepted_sum": compatible,
                "group_member_rows_rejected_sum": missing,
                "full_portfolio_groups": sum(g.get("status") == "full_portfolio" for g in groups
                                              if isinstance(g, dict)),
                "excluded_subset_groups": sum(g.get("status") == "subset_excluded" for g in groups
                                               if isinstance(g, dict))}

    @staticmethod
    def _blocked(stage: str, reason: str, as_of: str, denominator: dict[str, Any]) -> dict[str, Any]:
        return {"schema_version": "portfolio-stage-block-v1", "stage": stage,
                "status": "data_incomplete", "reason_codes": [reason], "as_of": as_of,
                "counts": deepcopy(denominator), "effect_status": "not_confirmed"}

    @staticmethod
    def _offline_builder(stage: str) -> Callable[..., dict[str, Any]] | None:
        """Resolve only the repository's pure C2/C4 functions; never fetch data."""
        if stage == "risk":
            from analysis.portfolio.risk_model import build_risk_model
            return build_risk_model
        if stage == "selection":
            from analysis.portfolio.selection import select_candidates
            return select_candidates
        if stage == "allocation":
            from analysis.portfolio.allocation import allocate_portfolio
            return allocate_portfolio
        if stage == "forecast":
            from analysis.portfolio.forecast import align_member_forecasts
            return align_member_forecasts
        if stage == "scenario":
            from analysis.portfolio.forecast import aggregate_scenarios
            return aggregate_scenarios
        return None

    @classmethod
    def _trusted_c4_builder(cls, stage: str, configured: Callable[..., Any] | None
                            ) -> tuple[Callable[..., Any] | None, str | None]:
        """Use only the exact in-repository C4 function until adapters have provenance.

        A supplied wrapper or custom callback is not trusted merely because its
        output is self-hashed. No adapter registry or signer exists in this
        contract, so unknown callable origins stay fail-closed.
        """
        try:
            builtin = cls._offline_builder(stage)
        except Exception:
            return None, None
        if builtin is None or (configured is not None and configured is not builtin):
            return None, None
        module = getattr(builtin, "__module__", None)
        qualname = getattr(builtin, "__qualname__", None)
        expected_qualname = {
            "forecast": "align_member_forecasts",
            "scenario": "aggregate_scenarios",
        }.get(stage)
        if module != "analysis.portfolio.forecast" or qualname != expected_qualname:
            return None, None
        return builtin, f"{module}.{qualname}"

    @staticmethod
    def _c4_builder_evidence(callback: Callable[..., Any], identity: str) -> dict[str, str] | None:
        code = getattr(callback, "__code__", None)
        namespace = getattr(callback, "__globals__", None)
        version = namespace.get("SCHEMA") if isinstance(namespace, dict) else None
        module_file = namespace.get("__file__") if isinstance(namespace, dict) else None
        if code is None or not isinstance(version, str) or not version or not isinstance(module_file, str):
            return None
        try:
            code_hash = hashlib.sha256(marshal.dumps(code)).hexdigest()
            module_hash = hashlib.sha256(Path(module_file).resolve(strict=True).read_bytes()).hexdigest()
        except Exception:
            return None
        return {"identity": identity, "contract_version": version,
                "function_code_object_sha256": code_hash,
                "module_source_sha256": module_hash}

    @staticmethod
    def _valid_c4_builder_evidence(value: Any) -> bool:
        if not isinstance(value, dict) or set(value) != {"forecast", "scenario", "origin"}:
            return False
        if value.get("origin") != "repository_builtin_identity":
            return False
        expected = {
            "forecast": ("analysis.portfolio.forecast.align_member_forecasts",
                         "portfolio-c4-forecast-reference-v1"),
            "scenario": ("analysis.portfolio.forecast.aggregate_scenarios",
                         "portfolio-c4-forecast-reference-v1"),
        }
        for stage, (identity, version) in expected.items():
            item = value.get(stage)
            if not isinstance(item, dict) or set(item) != {
                    "identity", "contract_version", "function_code_object_sha256",
                    "module_source_sha256"}:
                return False
            if item.get("identity") != identity or item.get("contract_version") != version:
                return False
            for key in ("function_code_object_sha256", "module_source_sha256"):
                digest = item.get(key)
                if (not isinstance(digest, str) or len(digest) != 64
                        or any(character not in "0123456789abcdef" for character in digest)):
                    return False
        return True

    @staticmethod
    def _seal(material: dict[str, Any]) -> dict[str, Any]:
        digest = canonical_hash(material)
        compact_digest = base64.b32encode(bytes.fromhex(digest)).decode("ascii").rstrip("=").lower()
        return deepcopy({**material, "snapshot_id": "c5v1_" + compact_digest,
                         "input_hash": digest})

    @staticmethod
    def _sealed(value: Any, schema: str, prefix: str, as_of: str) -> bool:
        if not isinstance(value, dict) or value.get("schema_version") != schema or value.get("as_of") != as_of:
            return False
        digest = value.get("input_hash")
        if not isinstance(digest, str) or len(digest) != 64:
            return False
        body = {key: item for key, item in value.items() if key not in {"snapshot_id", "input_hash"}}
        try:
            return canonical_hash(body) == digest and value.get("snapshot_id") == prefix + digest
        except Exception:
            return False

    @staticmethod
    def _hash_valid(value: Any) -> bool:
        if not isinstance(value, dict):
            return False
        digest = value.get("input_hash")
        if not isinstance(digest, str) or len(digest) != 64:
            return False
        try:
            return canonical_hash({key: item for key, item in value.items()
                                   if key not in {"input_hash", "snapshot_id"}}) == digest
        except (TypeError, ValueError, OverflowError):
            return False

    @staticmethod
    def _sha256_hex(value: Any) -> bool:
        return (isinstance(value, str) and len(value) == 64
                and all(character in "0123456789abcdef" for character in value))

    @classmethod
    def _candidate_snapshot_identity_valid(cls, value: Any, as_of: str) -> bool:
        if (not isinstance(value, dict)
                or value.get("schema_version") != "portfolio-candidate-snapshot-v1"
                or value.get("as_of") != as_of
                or not cls._sha256_hex(value.get("input_hash"))
                or value.get("snapshot_id") != f"candidate-v1:{value.get('input_hash')}"):
            return False
        return cls._hash_valid(value)

    @classmethod
    def _c5_envelope_valid(cls, value: Any, as_of: str, aligned: dict[str, Any],
                           builder_evidence: dict[str, Any]) -> bool:
        aligned_input_hash = aligned.get("input_hash") if isinstance(aligned, dict) else None
        aligned_snapshot_id = aligned.get("snapshot_id") if isinstance(aligned, dict) else None
        if not isinstance(aligned_input_hash, str) or len(aligned_input_hash) != 64:
            return False
        if aligned.get("as_of") != as_of or not cls._valid_c4_builder_evidence(builder_evidence):
            return False
        if (not isinstance(value, dict)
                or value.get("schema_version") != "portfolio-c5-scenario-envelope-v1"
                or value.get("as_of") != as_of
                or value.get("c5_invoked_with_aligned_input_hash") != aligned_input_hash
                or value.get("c5_invoked_with_aligned_snapshot_id") != aligned_snapshot_id
                or value.get("c5_invoked_with_aligned_schema_version") != aligned.get("schema_version")
                or value.get("binding_semantics") != "c5_invocation_record_raw_c4_output_parent_not_asserted_by_c4"
                or value.get("c4_builder_provenance") != builder_evidence
                or not cls._hash_valid(value)):
            return False
        c4 = value.get("c4_result")
        c4_claim = value.get("c4_evidence")
        if not isinstance(c4, dict) or not isinstance(c4_claim, dict):
            return False
        try:
            c4_canonical_hash = canonical_hash(c4)
        except (TypeError, ValueError, OverflowError):
            return False
        invocation = value.get("c5_invocation_record")
        frozen_inputs = invocation.get("frozen_inputs") if isinstance(invocation, dict) else None
        required_input_keys = {"aligned", "scenarios", "cash_returns", "cost_schedule"}
        if (not isinstance(invocation, dict) or not isinstance(frozen_inputs, dict)
                or set(frozen_inputs) != required_input_keys
                or not isinstance(frozen_inputs.get("scenarios"), list)
                or not isinstance(frozen_inputs.get("cash_returns"), dict)
                or not isinstance(frozen_inputs.get("cost_schedule"), dict)):
            return False
        try:
            frozen_input_hash = canonical_hash(frozen_inputs)
            component_hashes = {key: canonical_hash({"component": key, "value": frozen_inputs[key]})
                                for key in sorted(required_input_keys)}
            aligned_object_hash = canonical_hash(frozen_inputs["aligned"])
        except (TypeError, ValueError, OverflowError):
            return False
        if (frozen_inputs.get("aligned") != aligned
                or invocation.get("frozen_input_hash") != frozen_input_hash
                or invocation.get("component_hashes") != component_hashes
                or invocation.get("call_argument_hash_before") != frozen_input_hash
                or invocation.get("call_argument_hash_after") != frozen_input_hash
                or invocation.get("arguments_unchanged") is not True
                or invocation.get("as_of") != as_of
                or invocation.get("builder_evidence") != builder_evidence
                or invocation.get("aligned_object_canonical_hash") != aligned_object_hash
                or invocation.get("parent_reference_verification") !=
                   "verified_by_exact_builtin_c4_deterministic_replay_of_frozen_inputs"):
            return False
        replay = invocation.get("c4_replay_evidence")
        if (not isinstance(replay, dict)
                or set(replay) != {"input_hash_before", "input_hash_after", "arguments_unchanged",
                                   "result_input_hash", "result_canonical_hash", "matches_original"}
                or replay.get("input_hash_before") != frozen_input_hash
                or replay.get("input_hash_after") != frozen_input_hash
                or replay.get("arguments_unchanged") is not True
                or replay.get("result_input_hash") != c4.get("input_hash")
                or replay.get("result_canonical_hash") != c4_canonical_hash
                or replay.get("matches_original") is not True):
            return False
        expected_invocation = {
            "schema_version": "portfolio-c5-c4-invocation-v3",
            "as_of": as_of,
            "aligned_input_snapshot_id": aligned_snapshot_id,
            "aligned_input_hash": aligned_input_hash,
            "aligned_input_schema_version": aligned.get("schema_version"),
            "aligned_object_canonical_hash": aligned_object_hash,
            "frozen_inputs": frozen_inputs,
            "frozen_input_hash": frozen_input_hash,
            "component_hashes": component_hashes,
            "call_argument_hash_before": frozen_input_hash,
            "call_argument_hash_after": frozen_input_hash,
            "arguments_unchanged": True,
            "builder_evidence": builder_evidence,
            "parent_reference_verification":
                "verified_by_exact_builtin_c4_deterministic_replay_of_frozen_inputs",
            "c4_replay_evidence": replay,
            "scenario_c4_result_hash": value.get("c4_result_hash"),
            "scenario_c4_result_schema_version": "portfolio-c4-forecast-reference-v1",
            "scenario_c4_result_status": "scenario_reference",
            "scenario_c4_result_as_of": value.get("c4_result", {}).get("as_of"),
            "scenario_c4_result_aligned_input_hash": value.get("c4_result", {}).get("aligned_input_hash"),
            "c4_parent_reference_semantics": "raw_c4_fields_recorded_absence_not_filled",
            "hash_semantics": "c4_result_self_hash_integrity_not_external_source_authentication",
        }
        if invocation != expected_invocation:
            return False
        if (c4.get("schema_version") != "portfolio-c4-forecast-reference-v1"
                or c4.get("status") != "scenario_reference"
                or not cls._hash_valid(c4)
                or value.get("c4_result_hash") != c4.get("input_hash")
                or c4_claim.get("schema_version") != c4.get("schema_version")
                or c4_claim.get("status") != c4.get("status")
                or c4_claim.get("input_hash") != c4.get("input_hash")
                or c4_claim.get("as_of") != c4.get("as_of")
                or c4_claim.get("aligned_input_hash") != c4.get("aligned_input_hash")):
            return False
        digest = value.get("input_hash")
        if not isinstance(digest, str):
            return False
        compact = base64.b32encode(bytes.fromhex(digest)).decode("ascii").rstrip("=").lower()
        return value.get("snapshot_id") == "c5v1_" + compact

    @classmethod
    def _scenario_envelope(cls, c4_result: dict[str, Any], *, as_of: str,
                           aligned: dict[str, Any], requested_scenarios: Any,
                           builder_evidence: dict[str, Any], frozen_inputs: dict[str, Any],
                           call_argument_hash_before: str,
                           call_argument_hash_after: str,
                           replay_evidence: dict[str, Any]) -> dict[str, Any]:
        groups = c4_result.get("groups") if isinstance(c4_result.get("groups"), list) else []
        returned_rows = sum(len(group.get("scenarios", [])) for group in groups
                            if isinstance(group, dict) and isinstance(group.get("scenarios"), list))
        requested_rows = len(requested_scenarios) if isinstance(requested_scenarios, list) else 0
        material = {
            "schema_version": "portfolio-c5-scenario-envelope-v1",
            "status": "scenario_reference",
            "as_of": as_of,
            "c5_invoked_with_aligned_snapshot_id": aligned.get("snapshot_id"),
            "c5_invoked_with_aligned_input_hash": aligned.get("input_hash"),
            "c5_invoked_with_aligned_schema_version": aligned.get("schema_version"),
            "binding_semantics": "c5_invocation_record_raw_c4_output_parent_not_asserted_by_c4",
            "c4_builder_provenance": deepcopy(builder_evidence),
            "c5_invocation_record": {
                "schema_version": "portfolio-c5-c4-invocation-v3",
                "as_of": as_of,
                "aligned_input_snapshot_id": aligned.get("snapshot_id"),
                "aligned_input_hash": aligned.get("input_hash"),
                "aligned_input_schema_version": aligned.get("schema_version"),
                "aligned_object_canonical_hash": canonical_hash(aligned),
                "frozen_inputs": deepcopy(frozen_inputs),
                "frozen_input_hash": canonical_hash(frozen_inputs),
                "component_hashes": {key: canonical_hash({"component": key, "value": frozen_inputs[key]})
                                     for key in sorted(frozen_inputs)},
                "call_argument_hash_before": call_argument_hash_before,
                "call_argument_hash_after": call_argument_hash_after,
                "arguments_unchanged": call_argument_hash_before == call_argument_hash_after,
                "builder_evidence": deepcopy(builder_evidence),
                "parent_reference_verification":
                    "verified_by_exact_builtin_c4_deterministic_replay_of_frozen_inputs",
                "c4_replay_evidence": deepcopy(replay_evidence),
                "scenario_c4_result_hash": c4_result.get("input_hash"),
                "scenario_c4_result_schema_version": c4_result.get("schema_version"),
                "scenario_c4_result_status": c4_result.get("status"),
                "scenario_c4_result_as_of": c4_result.get("as_of"),
                "scenario_c4_result_aligned_input_hash": c4_result.get("aligned_input_hash"),
                "c4_parent_reference_semantics": "raw_c4_fields_recorded_absence_not_filled",
                "hash_semantics": "c4_result_self_hash_integrity_not_external_source_authentication",
            },
            "c4_evidence": {
                "schema_version": c4_result.get("schema_version"),
                "status": c4_result.get("status"),
                "input_hash": c4_result.get("input_hash"),
                "as_of": c4_result.get("as_of"),
                "aligned_input_hash": c4_result.get("aligned_input_hash"),
            },
            "c4_result_hash": c4_result["input_hash"],
            "c4_result": deepcopy(c4_result),
            "counts": {"requested_scenario_rows": requested_rows,
                       "returned_scenario_rows": returned_rows},
            "effect_status": "not_confirmed",
            "external_gate": "pending",
        }
        return cls._seal(material)

    @staticmethod
    def _refs_match(value: Any, expected: dict[str, Any]) -> bool:
        refs = value.get("input_refs") if isinstance(value, dict) else None
        return isinstance(refs, dict) and all(refs.get(key) == item for key, item in expected.items())

    @staticmethod
    def _call(stage: str, callback: Callable[..., Any] | None, kwargs: dict[str, Any],
              as_of: str, errors: list[dict[str, str]], denominator: dict[str, Any]) -> dict[str, Any]:
        if callback is None:
            try:
                callback = PortfolioService._offline_builder(stage)
            except Exception as exc:
                errors.append(PortfolioService._error(stage, f"{stage}_native_builder_unavailable", exc))
                return PortfolioService._blocked(stage, f"{stage}_native_builder_unavailable", as_of, denominator)
            if callback is None:
                errors.append(PortfolioService._error(stage, f"{stage}_adapter_not_provided"))
                return PortfolioService._blocked(stage, f"{stage}_adapter_not_provided", as_of, denominator)
        try:
            result = deepcopy(callback(**kwargs))
            if not isinstance(result, dict):
                raise ValueError(f"{stage}_adapter_must_return_object")
            return result
        except Exception as exc:
            errors.append(PortfolioService._error(stage, f"{stage}_adapter_error", exc))
            return PortfolioService._blocked(stage, f"{stage}_adapter_error", as_of, denominator)

    def build(
        self,
        *,
        source_id: str,
        source_kind: str,
        as_of: str,
        candidate_snapshot_id: str | None = None,
        candidate_input_hash: str | None = None,
        returns: dict[str, Any] | None = None,
        risk_config: dict[str, Any] | None = None,
        constraints: dict[str, Any] | None = None,
        search: dict[str, Any] | None = None,
        allocation_method: str | None = None,
        forecast_inputs: dict[str, Any] | None = None,
        scenario_inputs: dict[str, Any] | None = None,
        max_age_seconds: int = 86400,
        persist: bool = False,
    ) -> dict[str, Any]:
        """Build a research snapshot from explicit inputs; never places orders."""
        if not isinstance(as_of, str) or not as_of:
            raise ValueError("as_of_required")
        if isinstance(forecast_inputs, dict) and "allocation" in forecast_inputs:
            raise ValueError("forecast_inputs_cannot_override_allocation")
        if isinstance(scenario_inputs, dict) and "aligned" in scenario_inputs:
            raise ValueError("scenario_inputs_cannot_override_aligned_reference")
        if any(value is None for value in (returns, risk_config, constraints, search,
                                           forecast_inputs, scenario_inputs)):
            # Missing contracts stay visible and block downstream stages.
            returns = returns if isinstance(returns, dict) else {}
            risk_config = risk_config if isinstance(risk_config, dict) else {}
            constraints = constraints if isinstance(constraints, dict) else {}
            search = search if isinstance(search, dict) else {}
            forecast_inputs = forecast_inputs if isinstance(forecast_inputs, dict) else {}
            scenario_inputs = scenario_inputs if isinstance(scenario_inputs, dict) else {}
        forecast_inputs = forecast_inputs if isinstance(forecast_inputs, dict) else {}
        scenario_inputs = scenario_inputs if isinstance(scenario_inputs, dict) else {}

        errors: list[dict[str, str]] = []
        captured = self._snapshots.capture(source_id=source_id, source_kind=source_kind,
                                           as_of=as_of, max_age_seconds=max_age_seconds)
        canonical_as_of = captured.get("as_of", as_of)
        requested = self._counts(captured.get("candidate_snapshot"))
        stages: dict[str, dict[str, Any]] = {"capture": captured}
        binding_requested = candidate_snapshot_id is not None or candidate_input_hash is not None
        binding_errors: list[str] = []
        candidate = captured.get("candidate_snapshot")
        if (candidate_snapshot_id is None) != (candidate_input_hash is None):
            binding_errors.append("candidate_binding_pair_incomplete")
        elif binding_requested:
            if (not isinstance(candidate_snapshot_id, str)
                    or not candidate_snapshot_id.startswith("candidate-v1:")
                    or not self._sha256_hex(candidate_snapshot_id[len("candidate-v1:"):])):
                binding_errors.append("candidate_snapshot_id_format_invalid")
            if not self._sha256_hex(candidate_input_hash):
                binding_errors.append("candidate_input_hash_format_invalid")
            if (isinstance(candidate_snapshot_id, str) and self._sha256_hex(candidate_input_hash)
                    and candidate_snapshot_id != f"candidate-v1:{candidate_input_hash}"):
                binding_errors.append("candidate_binding_id_hash_disagree")
            if candidate is None:
                binding_errors.append("candidate_snapshot_identity_missing")
            elif not self._candidate_snapshot_identity_valid(candidate, canonical_as_of):
                binding_errors.append("candidate_snapshot_identity_invalid")
            elif self._sha256_hex(candidate_input_hash) and candidate.get("input_hash") != candidate_input_hash:
                binding_errors.append("candidate_input_hash_mismatch")
            elif isinstance(candidate_snapshot_id, str) and candidate.get("snapshot_id") != candidate_snapshot_id:
                binding_errors.append("candidate_snapshot_id_mismatch")
        candidate_binding_valid = not binding_errors
        for reason in binding_errors:
            errors.append(self._error("capture", reason))
        binding_record = {
            "schema_version": "portfolio-c5-candidate-binding-v1",
            "status": ("verified" if binding_requested and candidate_binding_valid else
                       "not_requested_compatibility" if not binding_requested else "blocked"),
            "requested_snapshot_id": candidate_snapshot_id if isinstance(candidate_snapshot_id, str) else None,
            "requested_input_hash": candidate_input_hash if isinstance(candidate_input_hash, str) else None,
            "actual_snapshot_id": candidate.get("snapshot_id") if isinstance(candidate, dict) else None,
            "actual_input_hash": candidate.get("input_hash") if isinstance(candidate, dict) else None,
            "reason_codes": list(binding_errors),
        }
        stages["candidate_binding"] = binding_record
        try:
            normalized_constraint_ref = deepcopy(constraints)
            normalized_constraint_ref["as_of"] = canonical_as_of
            expected_constraints_hash = canonical_hash(normalized_constraint_ref)
        except (TypeError, ValueError, OverflowError):
            expected_constraints_hash = None
            errors.append(self._error("selection", "constraints_parent_reference_unverifiable"))
        capture_ok = self._sealed(captured, "portfolio-snapshot-c1-v1", "portfolio:", canonical_as_of)
        prices = captured.get("price_snapshot")
        account = captured.get("account_snapshot")
        capture_errors = captured.get("stage_errors")
        account_not_provided_snapshot = (isinstance(account, dict)
                                         and account.get("account_status") == "not_provided"
                                         and account.get("source_id") == "account_not_provided"
                                         and account.get("positions") == [])
        reader_absent_only = (isinstance(capture_errors, list) and len(capture_errors) == 1
                              and isinstance(capture_errors[0], dict)
                              and capture_errors[0].get("stage") == "account"
                              and capture_errors[0].get("reason_code") == "account_reader_not_provided")
        reader_returned_none_only = isinstance(capture_errors, list) and not capture_errors
        explicit_no_account_evidence = (isinstance(capture_errors, list)
                                        and (reader_absent_only or reader_returned_none_only)
                                        and account_not_provided_snapshot)
        research_no_account = (isinstance(constraints, dict)
                               and constraints.get("account_mode") == "research_no_account"
                               and explicit_no_account_evidence)
        if (isinstance(constraints, dict)
                and constraints.get("account_mode") == "research_no_account"
                and isinstance(account, dict)
                and account.get("account_status") == "not_provided"
                and not explicit_no_account_evidence):
            errors.append(self._error("capture", "account_not_provided_unverified_or_capture_error"))
        capture_ready = (candidate_binding_valid and capture_ok
                         and isinstance(candidate, dict) and candidate.get("status") == "ready"
                         and isinstance(prices, dict) and prices.get("status") == "ready"
                         and ((captured.get("status") == "ready") or research_no_account))

        if capture_ready:
            risk = self._call("risk", self._risk_builder,
                {"candidate_snapshot": captured["candidate_snapshot"], "returns": returns,
                 "as_of": canonical_as_of, "config": risk_config}, canonical_as_of, errors, requested)
        else:
            risk = self._blocked("risk", "capture_not_ready", canonical_as_of, requested)
        stages["risk"] = risk

        risk_ready = (risk.get("status") == "ready"
                      and self._sealed(risk, "portfolio-c2-risk-v1", "portfolio-c2-risk-v1:", canonical_as_of)
                      and isinstance(candidate, dict)
                      and self._refs_match(risk, {"candidate_snapshot_id": candidate.get("snapshot_id"),
                                                  "candidate_input_hash": candidate.get("input_hash")}))
        if capture_ready and risk_ready:
            selection = self._call("selection", self._selection_builder,
                {"candidate_snapshot": captured["candidate_snapshot"], "risk_model": risk,
                 "account_snapshot": captured.get("account_snapshot"),
                 "constraints": constraints, "search": search}, canonical_as_of, errors, requested)
        else:
            selection = self._blocked("selection", "risk_or_capture_not_ready", canonical_as_of, requested)
        stages["selection"] = selection

        ordered_subsets = selection.get("ordered_subsets")
        selection_evaluations = selection.get("evaluations")
        selection_budget = selection.get("max_evaluations")
        selection_ready = (selection.get("status") in ("completed", "search_exhausted")
                           and self._sealed(selection, "portfolio-c2-selection-v1",
                                            "selection-v1:", canonical_as_of)
                           and self._refs_match(selection, {"candidate_snapshot": candidate.get("snapshot_id"),
                               "candidate_input_hash": candidate.get("input_hash"), "risk_model": risk.get("snapshot_id"),
                               "risk_input_hash": risk.get("input_hash"),
                               "account_snapshot": (account.get("snapshot_id") if isinstance(account, dict) else None),
                               "account_input_hash": (account.get("input_hash") if isinstance(account, dict) else None),
                               "constraints_hash": expected_constraints_hash})
                           and isinstance(selection.get("input_refs"), dict)
                           and isinstance(expected_constraints_hash, str)
                           and len(expected_constraints_hash) == 64
                           and isinstance(ordered_subsets, list) and bool(ordered_subsets)
                           and isinstance(selection_evaluations, int) and not isinstance(selection_evaluations, bool)
                           and selection_evaluations > 0
                           and isinstance(selection_budget, int) and not isinstance(selection_budget, bool)
                           and selection_budget > 0)
        returned_subsets = len(ordered_subsets) if isinstance(ordered_subsets, list) else 0
        allocation_attempt_budget = (min(returned_subsets, selection_evaluations, selection_budget)
                                     if selection_ready else 0)
        allocation_attempts: list[dict[str, Any]] = []
        allocation_search = {
            "schema_version": "portfolio-c5-allocation-search-v1",
            "status": "selection_not_ready",
            "selection_status": selection.get("status"),
            "selection_stop_reason": selection.get("stop_reason"),
            "selection_optimality": selection.get("optimality", "unknown"),
            "selection_evaluations": selection_evaluations,
            "selection_max_evaluations": selection_budget,
            "ordered_subsets_returned": returned_subsets,
            "candidate_denominator": deepcopy(requested),
            "allocation_attempt_budget": allocation_attempt_budget,
            "attempted_subsets": 0,
            "remaining_returned_subsets": returned_subsets,
            "selected_rank": None,
            "choice_policy": "first_feasible_in_c2_order",
            "global_optimality": "not_claimed",
            "attempts": allocation_attempts,
        }
        allocation_failure_class: str | None = None
        if selection_ready and risk_ready:
            allocation = self._blocked("allocation", "no_feasible_subset_within_selection_budget",
                                       canonical_as_of, requested)
            allocation_search["status"] = "no_feasible_subset_within_selection_budget"
            for position, subset in enumerate(ordered_subsets[:allocation_attempt_budget], start=1):
                attempt_errors: list[dict[str, str]] = []
                candidate_allocation = self._call("allocation", self._allocation_builder,
                    {"subset": subset, "risk_model": risk,
                     "account_snapshot": captured.get("account_snapshot"),
                     "constraints": constraints, "method": allocation_method},
                    canonical_as_of, attempt_errors, requested)
                subset_codes_raw = subset.get("codes") if isinstance(subset, dict) else None
                selected_codes_raw = candidate_allocation.get("selected_codes")
                subset_codes_valid = (isinstance(subset_codes_raw, list)
                                      and all(isinstance(code, str) and len(code) == 6 and code.isdigit()
                                              for code in subset_codes_raw)
                                      and len(subset_codes_raw) == len(set(subset_codes_raw)))
                selected_codes_valid = (isinstance(selected_codes_raw, list)
                                        and all(isinstance(code, str) and len(code) == 6 and code.isdigit()
                                                for code in selected_codes_raw)
                                        and len(selected_codes_raw) == len(set(selected_codes_raw)))
                subset_members_match = (subset_codes_valid and selected_codes_valid
                                        and sorted(selected_codes_raw) == sorted(subset_codes_raw))
                refs_valid = (isinstance(selection.get("input_refs"), dict)
                              and candidate_allocation.get("input_refs") == selection.get("input_refs")
                              and isinstance(subset, dict)
                              and subset.get("as_of") == canonical_as_of
                              and subset.get("input_refs") == selection.get("input_refs")
                              and self._refs_match(candidate_allocation, {
                                  "candidate_snapshot": candidate.get("snapshot_id"),
                                  "candidate_input_hash": candidate.get("input_hash"),
                                  "risk_model": risk.get("snapshot_id"),
                                  "risk_input_hash": risk.get("input_hash"),
                                  "account_snapshot": (account.get("snapshot_id") if isinstance(account, dict) else None),
                                  "account_input_hash": (account.get("input_hash") if isinstance(account, dict) else None),
                                  "constraints_hash": selection["input_refs"].get("constraints_hash")}))
                raw_reasons = candidate_allocation.get("reason_codes")
                reason_codes_well_formed = (isinstance(raw_reasons, list)
                                            and all(isinstance(reason, str) and reason.strip()
                                                    for reason in raw_reasons))
                reasons = ([reason for reason in raw_reasons
                            if isinstance(reason, str) and reason.strip()]
                           if isinstance(raw_reasons, list) else [])
                if isinstance(raw_reasons, list) and not reason_codes_well_formed:
                    reasons.append("allocation_reason_codes_invalid")
                allocation_sealed = self._sealed(
                    candidate_allocation, "portfolio-c2-allocation-v1",
                    "portfolio-c2-allocation-v1:", canonical_as_of)
                allocation_valid = False
                attempt_class = "evidence_invalid"
                validation: dict[str, Any] | None = None
                if attempt_errors:
                    attempt_class = "builder_error"
                    reasons.extend(error.get("reason_code", "allocation_attempt_error")
                                   for error in attempt_errors)
                elif not allocation_sealed or not refs_valid:
                    reasons.append("allocation_identity_or_hash_invalid")
                elif candidate_allocation.get("status") in {"feasible_research", "research_preview"}:
                    if not subset_members_match:
                        reasons.append("allocation_selected_members_mismatch")
                    else:
                        try:
                            from analysis.portfolio.allocation import validate_allocation

                            validation = validate_allocation(
                                allocation=candidate_allocation,
                                account_snapshot=captured.get("account_snapshot"),
                                constraints=constraints)
                        except Exception as exc:
                            validation = {"valid": False, "status": "validator_error",
                                          "violations": [type(exc).__name__]}
                        if validation.get("valid") is True and validation.get("status") == "valid":
                            if candidate_allocation.get("status") == "feasible_research":
                                allocation_valid = True
                                attempt_class = "feasible"
                            else:
                                attempt_class = "account_preview_not_supported"
                                reasons.append("account_preview_requires_contract_revision_before_c4")
                        else:
                            violations = validation.get("violations", [])
                            if isinstance(violations, list):
                                reasons.extend(violations)
                            reasons.append("allocation_constraint_validation_failed")
                elif (candidate_allocation.get("status") == "blocked" and reasons
                      and reason_codes_well_formed
                      and set(reasons).issubset(_ALLOCATION_CONSTRAINT_REASONS)):
                    attempt_class = "constraint_infeasible"
                else:
                    reasons.append("allocation_not_a_c2_constraint_block")
                attempt = {
                    "attempt": position,
                    "rank": subset.get("rank") if isinstance(subset, dict) else None,
                    "codes": deepcopy(subset.get("codes", [])) if isinstance(subset, dict) else [],
                    "status": candidate_allocation.get("status"),
                    "reason_codes": sorted(set(reasons)),
                    "stage_errors": attempt_errors,
                    "counts": self._counts(candidate_allocation),
                    "input_hash": candidate_allocation.get("input_hash"),
                    "failure_class": None if allocation_valid else attempt_class,
                    "validation": validation,
                    "feasible_research": allocation_valid,
                }
                allocation_attempts.append(attempt)
                if allocation_valid:
                    allocation = candidate_allocation
                    allocation_search["status"] = "first_feasible_found"
                    allocation_search["selected_rank"] = attempt["rank"]
                    break
                if attempt_class != "constraint_infeasible":
                    allocation_failure_class = (
                        attempt_class if attempt_class in {"builder_error", "account_preview_not_supported"}
                        else "allocation_evidence_invalid")
                    allocation_search["status"] = allocation_failure_class
                    errors.extend(attempt_errors)
                    if not attempt_errors:
                        reason = ("account_preview_requires_contract_revision_before_c4"
                                  if attempt_class == "account_preview_not_supported" else
                                  "allocation_result_or_constraint_validation_invalid")
                        errors.append(self._error("allocation", reason))
                    break
            allocation_search["attempted_subsets"] = len(allocation_attempts)
            allocation_search["remaining_returned_subsets"] = max(
                0, returned_subsets - len(allocation_attempts))
            if allocation_search["status"] == "no_feasible_subset_within_selection_budget":
                allocation_failure_class = "constraint_infeasible_within_budget"
                allocation = self._blocked(
                    "allocation", "no_feasible_subset_within_selection_budget", canonical_as_of,
                    {"candidate": deepcopy(requested),
                     "ordered_subsets_returned": returned_subsets,
                     "selection_evaluations": selection_evaluations,
                     "selection_max_evaluations": selection_budget,
                     "allocation_attempt_budget": allocation_attempt_budget,
                     "attempted_subsets": len(allocation_attempts)})
                allocation["status"] = "blocked"
                errors.append(self._error("allocation", "no_feasible_subset_within_selection_budget"))
            elif allocation_failure_class is not None:
                allocation = self._blocked("allocation", allocation_failure_class,
                                           canonical_as_of,
                                           {"candidate": deepcopy(requested),
                                            "ordered_subsets_returned": returned_subsets,
                                            "allocation_attempt_budget": allocation_attempt_budget,
                                            "attempted_subsets": len(allocation_attempts),
                                            "attempts": deepcopy(allocation_attempts)})
        else:
            allocation = self._blocked("allocation", "selection_not_ready", canonical_as_of, requested)
        stages["allocation"] = allocation
        stages["allocation_search"] = allocation_search

        scenario_builder_evidence_for_ready = None
        allocation_ready = (allocation.get("status") == "feasible_research"
                            and self._sealed(allocation, "portfolio-c2-allocation-v1",
                                             "portfolio-c2-allocation-v1:", canonical_as_of)
                            and isinstance(selection.get("input_refs"), dict)
                            and allocation.get("input_refs") == selection.get("input_refs")
                            and self._refs_match(allocation, {"candidate_snapshot": candidate.get("snapshot_id"),
                                "candidate_input_hash": candidate.get("input_hash"), "risk_model": risk.get("snapshot_id"),
                                "risk_input_hash": risk.get("input_hash"),
                                "account_snapshot": (account.get("snapshot_id") if isinstance(account, dict) else None),
                                "account_input_hash": (account.get("input_hash") if isinstance(account, dict) else None),
                                "constraints_hash": selection["input_refs"].get("constraints_hash")}))
        if allocation.get("status") == "feasible_research" and not allocation_ready:
            errors.append(self._error("allocation", "allocation_account_or_constraints_parent_reference_unverifiable"))
            rejected_hash = allocation.get("input_hash")
            allocation = self._blocked("allocation", "allocation_account_or_constraints_parent_reference_unverifiable",
                                       canonical_as_of, self._counts(allocation))
            if isinstance(rejected_hash, str):
                allocation["rejected_adapter_input_hash"] = rejected_hash
            stages["allocation"] = allocation
            allocation_ready = False
        if allocation_ready:
            forecast_callback, forecast_builder_id = self._trusted_c4_builder(
                "forecast", self._forecast_builder)
            if forecast_callback is None:
                errors.append(self._error("forecast", "custom_forecast_builder_origin_untrusted"))
                forecast = self._blocked("forecast", "custom_forecast_builder_origin_untrusted",
                                         canonical_as_of, requested)
            else:
                forecast = self._call("forecast", forecast_callback,
                    {"allocation": allocation, **forecast_inputs}, canonical_as_of, errors, requested)
            forecast_valid = (forecast.get("status") == "aligned_reference"
                              and forecast.get("schema_version") == "portfolio-c4-forecast-reference-v1"
                              and forecast.get("as_of") == canonical_as_of
                              and self._hash_valid(forecast)
                              and forecast.get("allocation_id") == allocation.get("snapshot_id")
                              and forecast.get("allocation_hash") == allocation.get("input_hash"))
            if forecast_valid:
                requested_scenarios = scenario_inputs.get("scenarios")
                c4_call_binding = None
                if not isinstance(requested_scenarios, list) or not requested_scenarios:
                    errors.append(self._error("scenario", "scenario_inputs_missing_or_empty"))
                    c4_scenario_result = self._blocked("scenario", "scenario_inputs_missing_or_empty",
                                                       canonical_as_of, requested)
                else:
                    scenario_callback, scenario_builder_id = self._trusted_c4_builder(
                        "scenario", self._scenario_aggregator)
                    forecast_callback, forecast_builder_id = self._trusted_c4_builder(
                        "forecast", self._forecast_builder)
                    forecast_evidence = (self._c4_builder_evidence(forecast_callback, forecast_builder_id)
                                         if forecast_callback is not None and forecast_builder_id else None)
                    scenario_evidence = (self._c4_builder_evidence(scenario_callback, scenario_builder_id)
                                         if scenario_callback is not None and scenario_builder_id else None)
                    builder_evidence = {
                        "forecast": forecast_evidence,
                        "scenario": scenario_evidence,
                        "origin": "repository_builtin_identity",
                    }
                    scenario_builder_evidence_for_ready = builder_evidence
                    if scenario_callback is None or forecast_callback is None:
                        errors.append(self._error("scenario", "custom_scenario_builder_origin_untrusted"))
                        c4_scenario_result = self._blocked(
                            "scenario", "custom_scenario_builder_origin_untrusted",
                            canonical_as_of, requested)
                    elif forecast_evidence is None or scenario_evidence is None:
                        errors.append(self._error("scenario", "c4_builder_version_or_implementation_hash_unavailable"))
                        c4_scenario_result = self._blocked(
                            "scenario", "c4_builder_version_or_implementation_hash_unavailable",
                            canonical_as_of, requested)
                    else:
                        expected_scenario_keys = {"scenarios", "cash_returns", "cost_schedule"}
                        if (set(scenario_inputs) != expected_scenario_keys
                                or not isinstance(scenario_inputs.get("cash_returns"), dict)
                                or not isinstance(scenario_inputs.get("cost_schedule"), dict)):
                            errors.append(self._error("scenario", "scenario_input_contract_incomplete_or_unexpected"))
                            c4_scenario_result = self._blocked(
                                "scenario", "scenario_input_contract_incomplete_or_unexpected",
                                canonical_as_of, requested)
                        else:
                            try:
                                frozen_inputs = deepcopy({
                                    "aligned": forecast,
                                    "scenarios": scenario_inputs["scenarios"],
                                    "cash_returns": scenario_inputs["cash_returns"],
                                    "cost_schedule": scenario_inputs["cost_schedule"],
                                })
                                frozen_input_hash = canonical_hash(frozen_inputs)
                                component_hashes = {key: canonical_hash({"component": key, "value": frozen_inputs[key]})
                                                    for key in sorted(frozen_inputs)}
                                scenario_call_kwargs = deepcopy(frozen_inputs)
                                call_argument_hash_before = canonical_hash(scenario_call_kwargs)
                            except Exception as exc:
                                errors.append(self._error("scenario", "scenario_inputs_not_freezable", exc))
                                c4_scenario_result = self._blocked(
                                    "scenario", "scenario_inputs_not_freezable", canonical_as_of, requested)
                            else:
                                c4_scenario_result = self._call("scenario", scenario_callback,
                                    scenario_call_kwargs, canonical_as_of, errors, requested)
                                try:
                                    call_argument_hash_after = canonical_hash(scenario_call_kwargs)
                                except Exception:
                                    call_argument_hash_after = None
                                if (call_argument_hash_after != call_argument_hash_before
                                        or call_argument_hash_before != frozen_input_hash
                                        or scenario_call_kwargs != frozen_inputs):
                                    errors.append(self._error("scenario", "c4_scenario_input_mutated_during_call"))
                                    c4_scenario_result = self._blocked(
                                        "scenario", "c4_scenario_input_mutated_during_call",
                                        canonical_as_of, requested)
                                elif c4_scenario_result.get("status") == "scenario_reference":
                                    c4_call_binding = {
                                        "frozen_inputs": frozen_inputs,
                                        "frozen_input_hash": frozen_input_hash,
                                        "component_hashes": component_hashes,
                                        "call_argument_hash_before": call_argument_hash_before,
                                        "call_argument_hash_after": call_argument_hash_after,
                                        "builder_evidence": builder_evidence,
                                    }
                                    replay_kwargs = deepcopy(frozen_inputs)
                                    try:
                                        replay_input_hash_before = canonical_hash(replay_kwargs)
                                        replay_result = scenario_callback(**replay_kwargs)
                                        replay_input_hash_after = canonical_hash(replay_kwargs)
                                        if not isinstance(replay_result, dict):
                                            raise ValueError("c4_scenario_replay_must_return_object")
                                        replay_result = deepcopy(replay_result)
                                        c4_call_binding["replay_evidence"] = {
                                            "input_hash_before": replay_input_hash_before,
                                            "input_hash_after": replay_input_hash_after,
                                            "arguments_unchanged": (replay_input_hash_before == replay_input_hash_after
                                                                    and replay_kwargs == frozen_inputs),
                                            "result_input_hash": replay_result.get("input_hash"),
                                            "result_canonical_hash": canonical_hash(replay_result),
                                            "matches_original": (self._hash_valid(replay_result)
                                                and replay_result.get("input_hash") == c4_scenario_result.get("input_hash")
                                                and canonical_hash(replay_result) == canonical_hash(c4_scenario_result)),
                                        }
                                    except Exception as exc:
                                        errors.append(self._error("scenario", "c4_scenario_replay_failed", exc))
                                        c4_call_binding = None
                                    if (isinstance(c4_call_binding, dict)
                                            and (c4_call_binding["replay_evidence"].get("arguments_unchanged") is not True
                                                 or c4_call_binding["replay_evidence"].get("matches_original") is not True)):
                                        errors.append(self._error("scenario", "c4_scenario_replay_mismatch"))
                                        c4_call_binding = None
                c4_scenario_valid = (isinstance(c4_call_binding, dict)
                                      and c4_scenario_result.get("status") == "scenario_reference"
                                     and c4_scenario_result.get("schema_version") == "portfolio-c4-forecast-reference-v1"
                                     and c4_scenario_result.get("as_of") in (None, canonical_as_of)
                                     and c4_scenario_result.get("aligned_input_hash") in
                                     (None, forecast.get("input_hash"))
                                     and self._hash_valid(c4_scenario_result))
                if c4_scenario_valid:
                    scenarios = self._scenario_envelope(c4_scenario_result, as_of=canonical_as_of,
                                                        aligned=forecast,
                                                        requested_scenarios=c4_call_binding["frozen_inputs"]["scenarios"],
                                                        builder_evidence=c4_call_binding["builder_evidence"],
                                                        frozen_inputs=c4_call_binding["frozen_inputs"],
                                                        call_argument_hash_before=c4_call_binding["call_argument_hash_before"],
                                                        call_argument_hash_after=c4_call_binding["call_argument_hash_after"],
                                                        replay_evidence=c4_call_binding["replay_evidence"])
                    scenario_valid = self._c5_envelope_valid(
                        scenarios, canonical_as_of, forecast,
                        c4_call_binding["builder_evidence"])
                else:
                    scenario_valid = False
                if not scenario_valid:
                    errors.append(self._error("scenario", "c4_scenario_parent_reference_missing_or_mismatch"))
                    scenarios = self._blocked("scenario", "scenario_parent_reference_missing_or_mismatch",
                                               canonical_as_of, requested)
            else:
                errors.append(self._error("forecast", "forecast_schema_hash_as_of_or_parent_mismatch"))
                forecast = self._blocked("forecast", "forecast_schema_hash_as_of_or_parent_mismatch", canonical_as_of, requested)
                scenarios = self._blocked("scenario", "forecast_not_ready", canonical_as_of, requested)
        else:
            target_weights = allocation.get("target_weights") if isinstance(allocation, dict) else None
            forecast_denominator = {"requested_members": len(target_weights) if isinstance(target_weights, dict) else 0,
                                    "compatible_members": 0,
                                    "missing_or_incompatible_members": len(target_weights) if isinstance(target_weights, dict) else 0,
                                    "invalid_forecasts": 0, "groups": []}
            forecast = self._blocked("forecast", "allocation_not_feasible", canonical_as_of, forecast_denominator)
            if allocation.get("status") == "research_preview":
                forecast["reason_codes"] = ["account_preview_requires_contract_revision_before_c4"]
            scenarios = self._blocked("scenario", "allocation_not_feasible", canonical_as_of,
                                      self._scenario_coverage({"groups": []}))
        stages["forecast"] = forecast
        stages["scenario"] = scenarios

        ready = (capture_ready and risk_ready and selection_ready and allocation_ready
                 and forecast.get("status") == "aligned_reference"
                 and scenarios.get("status") == "scenario_reference"
                 and self._c5_envelope_valid(scenarios, canonical_as_of, forecast,
                                              scenario_builder_evidence_for_ready or {})
                 and scenarios.get("c4_evidence", {}).get("status") == "scenario_reference"
                 and scenarios.get("c4_evidence", {}).get("input_hash") == scenarios.get("c4_result_hash")
                 and not errors)
        material = {"schema_version": "portfolio-composition-c5-v1", "as_of": canonical_as_of,
                    "source_id": source_id, "source_kind": source_kind,
                    "stages": stages,
                    "status": ("ready" if ready else
                               "blocked" if allocation_failure_class == "constraint_infeasible_within_budget" else
                               "data_incomplete"),
                    "failure_class": allocation_failure_class,
                    "reason_codes": ([] if ready else
                                     ["no_feasible_subset_within_selection_budget"]
                                     if allocation_failure_class == "constraint_infeasible_within_budget" else
                                     ["allocation_builder_error"]
                                     if allocation_failure_class == "builder_error" else
                                     ["account_preview_requires_contract_revision_before_c4"]
                                     if allocation_failure_class == "account_preview_not_supported" else
                                     ["allocation_evidence_invalid"]
                                     if allocation_failure_class == "allocation_evidence_invalid" else
                                     ["portfolio_stage_incomplete"]),
                    "stage_errors": sorted(errors, key=lambda e: (e["stage"], e["reason_code"])),
                    "counts": {"candidate": requested,
                               "allocation": self._counts(allocation),
                               "forecast": self._forecast_counts(forecast),
                               "scenario": self._scenario_coverage(scenarios)},
                    "effect_status": "not_confirmed", "external_gate": "pending"}
        if binding_errors:
            material["reason_codes"] = sorted(set(material["reason_codes"] + binding_errors))
        if persist and not candidate_binding_valid:
            material["persistence_status"] = "not_attempted_candidate_binding_invalid"
        result = self._seal(material)
        if persist and candidate_binding_valid:
            if self._repository is None:
                material["status"] = "data_incomplete"
                material["reason_codes"] = ["repository_not_provided"]
                material["stage_errors"] = material["stage_errors"] + [
                    self._error("persistence", "repository_not_provided")]
                failed = deepcopy(material)
                failed["persistence_status"] = "not_confirmed"
                return failed
            try:
                stored = self._repository.create_snapshot(result)
                if not isinstance(stored, dict):
                    raise ValueError("repository_must_return_snapshot")
                result = deepcopy(stored)
            except Exception as exc:
                material["status"] = "data_incomplete"
                material["reason_codes"] = ["persistence_failed"]
                material["stage_errors"] = material["stage_errors"] + [
                    self._error("persistence", "repository_error", exc)]
                result = deepcopy(material)
                result.pop("snapshot_id", None)
                result.pop("input_hash", None)
                result["persistence_status"] = "not_confirmed"
        return result

    def get(self, portfolio_id: str) -> dict[str, Any]:
        """Read one immutable snapshot; repository absence is explicit."""
        if self._repository is None:
            return {"status": "unavailable", "reason_codes": ["repository_not_provided"],
                    "effect_status": "not_confirmed"}
        try:
            return deepcopy(self._repository.get_snapshot(portfolio_id))
        except Exception as exc:
            return {"status": "unavailable", "reason_codes": ["snapshot_read_failed"],
                    "error_class": type(exc).__name__, "diagnostic": str(exc),
                    "effect_status": "not_confirmed"}

    @staticmethod
    def _repository_safe_id(value: Any) -> bool:
        return (isinstance(value, str) and bool(value.strip()) and value not in {".", ".."}
                and not any(char in value for char in "/\\\0"))

    @staticmethod
    def _repository_json_value(value: Any) -> bool:
        if value is None or isinstance(value, (str, bool, int)):
            return True
        if isinstance(value, float):
            return math.isfinite(value)
        if isinstance(value, (list, tuple)):
            return all(PortfolioService._repository_json_value(item) for item in value)
        if isinstance(value, dict):
            return all(isinstance(key, str) and PortfolioService._repository_json_value(item)
                       for key, item in value.items())
        return False

    @classmethod
    def _validate_review_event(cls, event: Any, idempotency_key: Any) -> None:
        if not cls._repository_safe_id(idempotency_key):
            raise ValueError("review_idempotency_key_invalid")
        if not isinstance(event, dict):
            raise ValueError("review_event_must_be_object")
        if event.get("schema_version", "portfolio-c4-event-v1") != "portfolio-c4-event-v1":
            raise ValueError("review_event_schema_invalid")
        event_type = event.get("event_type", "portfolio_review")
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("review_event_type_required")
        for field in ("observed_at", "recorded_at"):
            value = event.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"review_{field}_required")
            try:
                timestamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"review_{field}_invalid") from exc
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError(f"review_{field}_timezone_required")
        for field in ("source_refs", "source_hashes"):
            value = event.get(field)
            if not isinstance(value, (dict, list)) or not value:
                raise ValueError(f"review_{field}_required")
            if not cls._repository_json_value(value):
                raise ValueError(f"review_{field}_not_json_compatible")
        if not cls._repository_json_value(event):
            raise ValueError("review_event_not_json_compatible")

    def append_review(self, portfolio_id: str, review: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """Append immutable review evidence without changing the source snapshot."""
        if self._repository is None:
            return {"status": "unavailable", "reason_codes": ["repository_not_provided"],
                    "effect_status": "not_confirmed"}
        try:
            if not self._repository_safe_id(portfolio_id):
                raise ValueError("portfolio_snapshot_id_invalid")
            self._validate_review_event(review, idempotency_key)
            snapshot = self._repository.get_snapshot(portfolio_id)
            if not isinstance(snapshot, dict) or snapshot.get("snapshot_id") != portfolio_id:
                raise ValueError("portfolio_snapshot_identity_mismatch")
            event = deepcopy(review)
            actual_hash = snapshot.get("content_hash", snapshot.get("input_hash"))
            supplied_id = event.get("portfolio_snapshot_id")
            supplied_hash = event.get("portfolio_snapshot_hash")
            if supplied_id is not None and supplied_id != portfolio_id:
                raise ValueError("review_snapshot_identity_conflict")
            if supplied_hash is not None and supplied_hash != actual_hash:
                raise ValueError("review_snapshot_hash_conflict")
            event["portfolio_snapshot_id"] = portfolio_id
            event["portfolio_snapshot_hash"] = actual_hash
            event.setdefault("event_type", "portfolio_review")
            result = self._repository.append_event(portfolio_id, event, idempotency_key)
            return {"status": "appended", "snapshot_id": portfolio_id,
                    "event": deepcopy(result), "effect_status": "not_confirmed"}
        except Exception as exc:
            reason = str(exc).strip() or "review_append_failed"
            return {"status": "rejected", "reason_codes": [reason],
                    "error_class": type(exc).__name__, "diagnostic": str(exc),
                    "effect_status": "not_confirmed"}

    @staticmethod
    def to_response(snapshot: dict[str, Any]) -> dict[str, Any]:
        """Build a UI-safe view by passing through observed values only."""
        if not isinstance(snapshot, dict):
            return {"status": "unavailable", "reason_codes": ["snapshot_invalid"],
                    "account": None, "positions": [], "effect_status": "not_confirmed"}
        capture = snapshot.get("stages", {}).get("capture", {}) if isinstance(snapshot.get("stages"), dict) else {}
        account = capture.get("account_snapshot") if isinstance(capture, dict) else None
        account = deepcopy(account) if isinstance(account, dict) else None
        positions = account.get("positions") if isinstance(account, dict) else None
        stages = snapshot.get("stages", {}) if isinstance(snapshot.get("stages"), dict) else {}
        allocation = stages.get("allocation") if isinstance(stages.get("allocation"), dict) else {}
        target_weights = allocation.get("target_weights")
        return {"schema_version": "portfolio-response-c5-v1",
                "snapshot_id": snapshot.get("snapshot_id"), "input_hash": snapshot.get("input_hash"),
                "portfolio_id": snapshot.get("snapshot_id"),
                "as_of": snapshot.get("as_of"), "status": snapshot.get("status"),
                "reason_codes": deepcopy(snapshot.get("reason_codes", [])),
                "stage_errors": deepcopy(snapshot.get("stage_errors", [])),
                "stages": deepcopy(snapshot.get("stages", {})),
                "account": account,
                "positions": deepcopy(positions) if isinstance(positions, list) else None,
                "target_weights": deepcopy(target_weights) if isinstance(target_weights, dict) else None,
                "cash": account.get("cash") if account is not None else None,
                "cash_weight": allocation.get("cash_weight"),
                "effect_status": snapshot.get("effect_status", "not_confirmed"),
                "external_gate": snapshot.get("external_gate", "pending")}
