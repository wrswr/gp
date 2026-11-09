"""W4 orchestration for immutable multi-day decision snapshots and labels."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from data_store.decision_snapshot_repo import DecisionSnapshotRepository, canonical_json


SERVICE_VERSION = "w4-multiday-decision-snapshot-v1"
TARGET_RULE_VERSION = "unfrozen-explicit-target-required-v1"
MIN_CONFIRMATORY_TRADING_DAYS = 60


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return result if result.tzinfo is not None and result.utcoffset() is not None else None


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _add_reason(row: dict[str, Any], field: str, code: str) -> None:
    values = row.get(field)
    if not isinstance(values, list):
        values = []
        row[field] = values
    if code not in values:
        values.append(code)


class DecisionSnapshotService:
    """Persist complete supplied rosters; incomplete PIT inputs remain non-evaluable."""

    def __init__(self, repository: DecisionSnapshotRepository, now_fn=None):
        self.repository = repository
        self.now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    def create_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(snapshot, dict):
            raise ValueError("decision_snapshot must be a mapping")
        run_id = str(snapshot.get("decision_run_id") or snapshot.get("run_id") or "").strip()
        roster = snapshot.get("roster")
        if not run_id or not isinstance(roster, list) or not roster:
            raise ValueError("run_id and complete roster are required")
        decision_at = snapshot.get("decision_at") or snapshot.get("as_of")
        cutoff_at = snapshot.get("feature_cutoff_at") or snapshot.get("cutoff_at")
        reasons = []
        decision_dt, cutoff_dt = _aware(decision_at), _aware(cutoff_at)
        if decision_dt is None or cutoff_dt is None:
            reasons.append("decision_or_feature_cutoff_missing_timezone")
        elif cutoff_dt > decision_dt:
            reasons.append("feature_cutoff_after_decision_at")
        if snapshot.get("universe_coverage") != "full":
            reasons.append("universe_coverage_not_proven_full")
        if not snapshot.get("universe_definition_id") or not snapshot.get("universe_rule_version"):
            reasons.append("universe_definition_or_rule_version_missing")
        input_refs = snapshot.get("input_refs")
        if not isinstance(input_refs, list) or not input_refs:
            reasons.append("input_refs_missing")
            input_refs = []
        for ref in input_refs:
            if not isinstance(ref, dict):
                reasons.append("input_ref_invalid")
                continue
            first_at = _aware(ref.get("first_available_at") or ref.get("source_first_available_at"))
            received_at = _aware(ref.get("received_at"))
            source_id = ref.get("source_id") or ref.get("endpoint_id")
            content_hash = ref.get("content_sha256") or ref.get("input_sha256")
            required = (source_id, ref.get("source_contract_version"), content_hash)
            if (any(not value for value in required)
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", str(content_hash or ""))
                    or first_at is None or received_at is None
                    or str(ref.get("received_at_origin") or "unknown").lower() == "unknown"):
                reasons.append("input_provenance_incomplete")
            elif cutoff_dt is not None and first_at > cutoff_dt:
                reasons.append("input_available_after_feature_cutoff")
            elif cutoff_dt is not None and received_at > cutoff_dt:
                reasons.append("input_received_after_feature_cutoff")
            elif decision_dt is not None and received_at > decision_dt:
                reasons.append("input_received_after_decision_at")
        # W3 references are pointers to each security's own immutable intraday
        # run. Keep them separate from W4's daily target horizon and PIT inputs.
        w3_runs_by_instrument: dict[str, list[dict[str, Any]]] = {}
        for w3 in snapshot.get("w3_runs") or []:
            if not isinstance(w3, dict):
                reasons.append("w3_run_ref_invalid")
                continue
            instrument = str(w3.get("instrument_id") or "").strip()
            if not instrument:
                reasons.append("w3_run_instrument_missing")
                continue
            w3_ref = {
                "source": "w3_prediction_input_ref.get_run",
                "w3_run_id": w3.get("run_id"),
                "input_ref_id": w3.get("input_ref_id"),
                "instrument_id": instrument,
                "dataset": w3.get("dataset"),
                "frequency": w3.get("frequency"),
                "slot_end": w3.get("slot_end"),
                "cutoff_at": w3.get("cutoff_at"),
                "cutoff_policy_version": w3.get("cutoff_policy_version"),
                "input_batch_id": w3.get("input_batch_id"),
                "input_batch_sha256": w3.get("input_batch_sha256"),
                "input_sha256": w3.get("input_sha256"),
                "as_of": w3.get("as_of"),
                "received_at": w3.get("received_at"),
                "received_at_origin": w3.get("received_at_origin"),
                "source_contract_version": w3.get("source_contract_version"),
                "endpoint_id": w3.get("endpoint_id"),
                "feature_version": w3.get("feature_version"),
                "model_artifact_id": w3.get("model_artifact_id"),
                "model_sha256": w3.get("model_sha256"),
                "horizon_plan": w3.get("horizon_plan"),
            }
            w3_runs_by_instrument.setdefault(instrument, []).append(w3_ref)
        framework = snapshot.get("framework_version")
        rule_version = snapshot.get("rule_version") or framework
        if not rule_version:
            reasons.append("rule_version_missing")
        created_at = snapshot.get("created_at") or self.now_fn().isoformat()
        if _aware(created_at) is None:
            reasons.append("created_at_missing_timezone")
        # Do not treat current-day rows as a historical PIT roster unless the
        # caller can identify its as-of source and complete coverage.
        roster_rows = []
        for raw in roster:
            if not isinstance(raw, dict):
                raise ValueError("each roster member must be a mapping")
            row = dict(raw)
            if not isinstance(row.get("scope_membership"), str) or row.get("scope_membership") not in {"in", "out", "unknown"}:
                row["scope_membership"] = "unknown"
                _add_reason(row, "reason_codes", "membership_unknown")
                reasons.append("roster_membership_unknown")
            if not isinstance(row.get("eligibility"), str) or row.get("eligibility") not in {"eligible", "ineligible", "unknown"}:
                row["eligibility"] = "unknown"
            if row.get("eligibility") == "unknown":
                _add_reason(row, "reason_codes", "eligibility_unknown")
            row.setdefault("rule_version", rule_version or "unknown")
            row.setdefault("input_batch_id", snapshot.get("input_batch_id"))
            row.setdefault("input_sha256", snapshot.get("input_sha256"))
            row.setdefault("input_hash_scope", snapshot.get("input_hash_scope") or "unknown")
            row.setdefault("as_of", snapshot.get("as_of"))
            row.setdefault("received_at", snapshot.get("received_at"))
            row.setdefault("received_at_origin", snapshot.get("received_at_origin") or "unknown")
            row["code"] = str(row.get("code") or row.get("instrument_id") or "").strip()
            row["security_id"] = row.get("security_id") or row.get("instrument_id") or row.get("code")
            row.setdefault("record_created_at", created_at)
            row.setdefault("record_source", SERVICE_VERSION)
            instrument = str(row.get("instrument_id") or row.get("security_id") or row.get("code") or "").strip()
            row_input_ref = row.get("input_ref") if isinstance(row.get("input_ref"), dict) else {}
            supplied_w3_refs = row.get("w3_run_refs")
            w3_refs = ([dict(ref) for ref in supplied_w3_refs if isinstance(ref, dict)]
                       if isinstance(supplied_w3_refs, list)
                       else [dict(supplied_w3_refs)] if isinstance(supplied_w3_refs, dict) else [])
            for ref in w3_runs_by_instrument.get(instrument, []):
                if ref not in w3_refs:
                    w3_refs.append(ref)
            if not w3_refs and (row.get("w3_run_id") or row.get("run_id") or row_input_ref):
                # The member's original run_id is W3-owned; repo.run_id is W4's
                # decision_run_id and will be added separately during persistence.
                w3_refs.append({
                    "source": "w3_input_ref_pointer",
                    "w3_run_id": row.get("w3_run_id") or row.get("run_id"),
                    "input_ref_id": row.get("input_ref_id") or row_input_ref.get("input_ref_id"),
                    "instrument_id": instrument,
                    "input_batch_id": row.get("input_batch_id") or row_input_ref.get("input_batch_id"),
                    "input_batch_sha256": row_input_ref.get("input_batch_sha256"),
                    "input_sha256": row.get("input_sha256") or row_input_ref.get("input_sha256"),
                    "as_of": row_input_ref.get("as_of") or row.get("as_of"),
                    "received_at": row_input_ref.get("received_at") or row.get("received_at"),
                    "received_at_origin": row_input_ref.get("received_at_origin") or row.get("received_at_origin"),
                    "source_contract_version": row_input_ref.get("source_contract_version"),
                    "endpoint_id": row_input_ref.get("endpoint_id"),
                })
            # Preserve, never overwrite, a member's W3 run identity.
            if row.get("run_id") and not row.get("w3_run_id"):
                row["w3_run_id"] = row.get("run_id")
            row.pop("run_id", None)
            row["w3_run_refs"] = w3_refs
            row.pop("universe_snapshot_hash", None)
            roster_rows.append(row)
        if any(row.get("eligibility") == "unknown" for row in roster_rows):
            reasons.append("roster_has_unknown_eligibility")
        normalized_roster = sorted(roster_rows, key=lambda row: (
            str(row.get("exchange") or ""), str(row.get("code") or row.get("instrument_id") or "")
        ))
        universe_snapshot_hash = _sha([
            {key: value for key, value in row.items()
             if key not in {"decision_id", "universe_snapshot_hash"}}
            for row in normalized_roster
        ])
        input_refs_fingerprint = _sha(input_refs)
        # A stable join identity is generated per security/run. It is an ID hash,
        # not a claim that the source payload itself has been hashed.
        for row in normalized_roster:
            security_id = str(row.get("security_id") or row.get("instrument_id")
                              or row.get("code") or "unknown")
            row.setdefault("decision_id", _sha({
                "contract_version": snapshot.get("contract_version") or SERVICE_VERSION,
                "security_id": security_id,
                "decision_at": decision_at,
                "feature_cutoff_at": cutoff_at,
                "universe_snapshot_hash": universe_snapshot_hash,
                "input_refs_fingerprint": input_refs_fingerprint,
                "w3_input_ref_fingerprint": _sha(row.get("w3_run_refs") or []),
            }))
            if row.get("decision_run_id") and str(row.get("decision_run_id")) != run_id:
                raise ValueError("roster decision_run_id 与 snapshot 不一致")
            row["decision_run_id"] = run_id
            row.setdefault("universe_snapshot_hash", universe_snapshot_hash)
        run_status = "non_evaluable" if reasons else "prepared"
        manifest = {
            "service_version": SERVICE_VERSION,
            "run_id": run_id,
            "decision_run_id": run_id,
            "protocol_id": snapshot.get("protocol_id"),
            "protocol_hash": snapshot.get("protocol_hash"),
            "run_status": run_status,
            "non_evaluable_reasons": sorted(set(reasons)),
            "created_at": created_at,
            "decision_at": decision_at,
            "feature_cutoff_at": cutoff_at,
            "market_timezone": snapshot.get("market_timezone"),
            "as_of": snapshot.get("as_of"),
            "received_at": snapshot.get("received_at"),
            "received_at_origin": snapshot.get("received_at_origin") or "unknown",
            "calendar_id": snapshot.get("calendar_id"),
            "universe_definition_id": snapshot.get("universe_definition_id"),
            "universe_rule_version": snapshot.get("universe_rule_version"),
            "universe_coverage": snapshot.get("universe_coverage", "unknown"),
            "universe_snapshot_hash": universe_snapshot_hash,
            "input_batch_id": snapshot.get("input_batch_id"),
            "input_sha256": snapshot.get("input_sha256"),
            "input_hash_scope": snapshot.get("input_hash_scope") or "unknown",
            "input_refs_fingerprint": input_refs_fingerprint,
            "input_refs": input_refs,
            "feature_version": snapshot.get("feature_version"),
            "model_version": snapshot.get("model_version"),
            "model_artifact_id": snapshot.get("model_artifact_id"),
            "model_artifact_sha256": snapshot.get("model_artifact_sha256"),
            "model_artifact_hash": snapshot.get("model_artifact_hash") or snapshot.get("model_artifact_sha256"),
            "source_commit": snapshot.get("source_commit"),
            "environment_hash": snapshot.get("environment_hash"),
            "framework_version": framework,
            "rule_version": rule_version or "unknown",
            "feature_set_hash": snapshot.get("feature_set_hash"),
            "evidence_set_hash": snapshot.get("evidence_set_hash"),
            "baseline_id": snapshot.get("baseline_id"),
            "baseline_version": snapshot.get("baseline_version"),
            "cost_model_version": snapshot.get("cost_model_version"),
            "target_rule_version": snapshot.get("target_rule_version") or TARGET_RULE_VERSION,
            "target_definition_version": snapshot.get("target_definition_version"),
            "status": snapshot.get("status", "research_only"),
        }
        result = self.repository.create_run(manifest, normalized_roster)
        return {**result, "status": run_status,
                "decision_run_id": run_id,
                "non_evaluable_reasons": manifest["non_evaluable_reasons"],
                "recommendation_status": "unchanged_research_only"}

    def record_result(self, run_id: str, result: dict[str, Any]) -> dict[str, Any]:
        """Append one candidate/baseline horizon label; never invent maturity."""
        row = dict(result)
        if row.get("evaluation_role") not in {"candidate", "baseline"}:
            raise ValueError("evaluation_role must be candidate or baseline")
        if row.get("decision_run_id") and str(row.get("decision_run_id")) != str(run_id):
            raise ValueError("outcome decision_run_id 与写入 run 不一致")
        if row.get("run_id") and not row.get("w3_run_id"):
            row["w3_run_id"] = row.get("run_id")
        row.pop("run_id", None)
        row["decision_run_id"] = run_id
        row.setdefault("horizon_days", row.get("horizon_trading_days"))
        row.setdefault("target_at", row.get("target_end_at"))
        row.setdefault("label_definition_version", row.get("outcome_definition_version"))
        row.setdefault("source_complete_through", row.get("source_watermark_at"))
        row.setdefault("code", row.get("instrument_id"))
        target_dt = _aware(row.get("target_at"))
        watermark_dt = _aware(row.get("source_complete_through") or row.get("source_watermark_at"))
        if target_dt is None:
            row["label_state"] = "source_incomplete"
            _add_reason(row, "missing_reason_codes", "target_at_missing_or_timezone_unknown")
        elif row.get("label_state") == "mature":
            if not row.get("target_start_at") or not row.get("target_end_at"):
                row["label_state"] = "source_incomplete"
                _add_reason(row, "missing_reason_codes", "target_interval_missing")
            elif watermark_dt is None or watermark_dt < target_dt:
                row["label_state"] = "source_incomplete"
                _add_reason(row, "missing_reason_codes", "source_watermark_before_target")
            elif row.get("net_return") is None:
                row["label_state"] = "actual_missing"
                _add_reason(row, "missing_reason_codes", "mature_label_value_missing")
            elif not row.get("target_definition_version"):
                row["label_state"] = "source_incomplete"
                _add_reason(row, "missing_reason_codes", "target_definition_version_missing")
        for key in ("gross_return", "net_return", "cost", "entry_price", "exit_price"):
            value = row.get(key)
            if isinstance(value, float) and (value != value or abs(value) == float("inf")):
                row[key] = None
                _add_reason(row, "missing_reason_codes", f"{key}_non_finite")
        return self.repository.append_outcome(run_id, row)

    def paired_comparison(self, run_id: str, *, horizon_days: int, baseline_id: str) -> dict[str, Any]:
        rows = self.repository.records(run_id, "outcomes.jsonl")
        candidates, baselines = {}, {}
        for row in rows:
            if str(row.get("horizon_days")) != str(horizon_days) or row.get("baseline_id") != baseline_id:
                continue
            key = (row.get("decision_id"), row.get("code"), row.get("target_at"))
            if row.get("label_state") == "mature":
                (candidates if row.get("evaluation_role") == "candidate" else baselines).setdefault(key, row)
        paired = []
        for key in sorted(set(candidates) & set(baselines), key=lambda x: tuple(str(v) for v in x)):
            left, right = candidates[key], baselines[key]
            # Exact target, label definition and cost convention are required.
            if (left.get("target_at") != right.get("target_at")
                    or left.get("target_start_at") != right.get("target_start_at")
                    or left.get("target_end_at") != right.get("target_end_at")
                    or (left.get("trading_day_id") and right.get("trading_day_id")
                        and left.get("trading_day_id") != right.get("trading_day_id"))
                    or left.get("target_definition_version") != right.get("target_definition_version")
                    or left.get("label_definition_version") != right.get("label_definition_version")
                    or left.get("cost_model_version") != right.get("cost_model_version")
                    or not left.get("target_definition_version")
                    or not left.get("label_definition_version")
                    or not left.get("cost_model_version")):
                continue
            a, b = left.get("net_return"), right.get("net_return")
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                paired.append({"decision_id": key[0], "code": key[1], "target_at": key[2],
                               "trading_day_id": left.get("trading_day_id"),
                               "candidate_net_return": a, "baseline_net_return": b,
                               "excess_net_return": a - b})
        deltas = [item["excess_net_return"] for item in paired]
        trading_day_ids = {row.get("trading_day_id") for row in paired if row.get("trading_day_id")}
        trading_days = len(trading_day_ids)
        trading_day_ids_complete = all(row.get("trading_day_id") for row in paired)
        downside_pairs = [
            left.get("downside_loss") - right.get("downside_loss")
            for key in set(candidates) & set(baselines)
            for left, right in [(candidates[key], baselines[key])]
            if (left.get("target_at") == right.get("target_at")
                and left.get("target_start_at") == right.get("target_start_at")
                and left.get("target_end_at") == right.get("target_end_at")
                and (not left.get("trading_day_id") or not right.get("trading_day_id")
                     or left.get("trading_day_id") == right.get("trading_day_id"))
                and left.get("target_definition_version") == right.get("target_definition_version")
                and left.get("label_definition_version") == right.get("label_definition_version")
                and left.get("cost_model_version") == right.get("cost_model_version")
                and left.get("target_definition_version")
                and left.get("label_definition_version") and left.get("cost_model_version")
                and isinstance(left.get("downside_loss"), (int, float))
                and isinstance(right.get("downside_loss"), (int, float)))
        ]
        return {"run_id": run_id, "decision_run_id": run_id,
                "horizon_days": horizon_days, "baseline_id": baseline_id,
                "paired_n": len(paired), "mean_excess_net_return": sum(deltas) / len(deltas) if deltas else None,
                "mean_downside_loss_difference": (sum(downside_pairs) / len(downside_pairs)
                                                   if downside_pairs else None),
                "downside_paired_n": len(downside_pairs),
                "paired": paired,
                "status": ("non_evaluable" if not paired else "descriptive_only"),
                "independent_trading_day_count": trading_days,
                "independent_trading_day_count_complete": trading_day_ids_complete,
                "mature_day_threshold_reached": (trading_day_ids_complete
                                                  and trading_days >= MIN_CONFIRMATORY_TRADING_DAYS),
                "confirmatory_eligible": False,
                "validation_gate_open": False,
                "confirmatory_reason": "diagnostic_pairs_only; independent confirmation required; validation gate is fixed closed",
                "recommendation_status": "unchanged_research_only"}
